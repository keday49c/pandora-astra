"""IA local (seção 52): endpoint OpenAI-compatível do próprio usuário
(Ollama, LM Studio, llama.cpp server etc.), cadastrado por ele.

Política de privacidade LOCAL-ONLY, honesta:
- Só são aceitos endereços de rede local/privada (loopback, RFC1918,
  ``localhost``, ``*.local``/``*.lan``/``*.home``/``*.internal``).
  Endereço público é recusado: isto não é um proxy para APIs da nuvem.
- Endereços link-local/metadados de nuvem (169.254.0.0/16, fe80::/10),
  multicast e não especificados são sempre recusados (anti-SSRF), e
  nomes locais são resolvidos e conferidos antes de cada chamada.
- As requisições partem DO SERVIDOR Pandora para o endpoint cadastrado.
  ``127.0.0.1``/``localhost`` é o próprio servidor, não o computador do
  usuário: para usar o modelo da máquina dele, o endpoint precisa estar
  acessível a partir do servidor (mesma rede, VPN ou túnel que ele
  configure). O status diz isso, sem fingir conexão.
- Nenhuma chave de API é armazenada: se o servidor local exigir chave,
  ela é enviada por requisição (header ``X-Local-AI-Key``) e usada só
  em memória naquela chamada.
- Nenhum modelo é baixado: não existe rota de download/pull. Se o
  modelo pedido não estiver no endpoint, o erro do endpoint é
  devolvido como está; baixar modelo é decisão manual do usuário no
  servidor local dele.
- O conteúdo do chat vai só para o endpoint cadastrado pelo usuário;
  no ledger fica apenas a contagem de uso (cota do plano), sem o texto.

Cotas por plano (backend-enforced): endpoints cadastrados e mensagens
diárias (kind ``local_ai``, mesmo teto diário do plano, com reembolso
em falha — o compute é do usuário, mas a cota por plano vale para
todos os serviços).
"""
from __future__ import annotations

from .quotas import effective_plan_id

import ipaddress
import socket
import time
from urllib.parse import urlparse

import httpx

from .. import db
from ..security import now_iso

PLAN_ENDPOINT_LIMITS = {
    "free": 1, "starter": 2, "creator": 5,
    "pro": 10, "ultra": 25, "business": 50,
}
OWNER_ENDPOINT_LIMIT = 50
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal")
CONNECT_TIMEOUT = 5.0
CHAT_TIMEOUT = 120.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_MODELS = 200
MAX_MESSAGES = 50
MAX_MESSAGE_CHARS = 32_000

PRIVACY_POLICY = {
    "local_only": True,
    "summary": (
        "O chat local é enviado apenas ao endpoint que você cadastrou, "
        "em rede local/privada. Endereços públicos são recusados e "
        "nenhum modelo é baixado pelo Pandora Astra."),
    "honest_note": (
        "As requisições partem do servidor Pandora Astra: "
        "127.0.0.1/localhost é o servidor, não o seu computador. Para "
        "usar o modelo da sua máquina, o endpoint precisa estar "
        "acessível a partir do servidor (mesma rede, VPN ou túnel "
        "configurado por você)."),
    "api_key_storage": (
        "Nenhuma chave é salva. Se o seu servidor local exigir chave, "
        "ela é enviada por requisição e usada só em memória."),
    "model_downloads": (
        "Nunca baixamos modelo sem você fazer isso manualmente no seu "
        "servidor local; aqui só listamos e usamos o que já existe lá."),
    "ledger": "Registramos só a contagem de uso para a cota do plano, sem o texto das mensagens.",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS local_ai_endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    default_model TEXT NOT NULL DEFAULT '',
    is_default INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT 'never_tested',
    last_error TEXT NOT NULL DEFAULT '',
    last_checked_at TEXT,
    last_latency_ms INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, base_url)
);
CREATE INDEX IF NOT EXISTS idx_local_ai_user ON local_ai_endpoints(user_id, id);
"""

_schema_conn_id: int | None = None


def ensure_schema() -> None:
    global _schema_conn_id
    conn = db.get_conn()
    if _schema_conn_id == id(conn):
        return
    with db._lock:
        conn.executescript(_SCHEMA)
        conn.commit()
    _schema_conn_id = id(conn)


class LocalAIError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


def endpoint_limit(user) -> int:
    if user["role"] == "OWNER":
        return OWNER_ENDPOINT_LIMIT
    return PLAN_ENDPOINT_LIMITS.get(effective_plan_id(user), 1)


# ---------------------------------------------------------------- validação

def _ip_is_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified \
            or ip.is_reserved and not ip.is_loopback:
        return False
    return bool(ip.is_loopback or ip.is_private)


def validate_base_url(raw: str) -> str:
    """Normaliza e valida a URL base (local-only). Retorna ``.../v1``."""
    url = (raw or "").strip()
    if not url:
        raise LocalAIError("Informe o endereço do servidor local.", 422)
    if "://" not in url:
        url = "http://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise LocalAIError("Use http:// ou https:// no endereço local.", 422)
    if parsed.username or parsed.password:
        raise LocalAIError(
            "Não coloque usuário/senha na URL. Chave, se houver, vai no "
            "campo próprio e não é salva.", 422)
    if parsed.query or parsed.fragment:
        raise LocalAIError("A URL base não pode ter ?query nem #fragmento.", 422)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise LocalAIError("Endereço sem host válido.", 422)
    try:
        port = parsed.port
    except ValueError:
        raise LocalAIError("Porta inválida no endereço.", 422) from None
    path = parsed.path.rstrip("/")
    if path not in ("", "/v1"):
        raise LocalAIError(
            "Use só o endereço base (ex.: http://192.168.0.10:11434 ou "
            "http://localhost:1234/v1).", 422)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not _ip_is_allowed(ip):
            raise LocalAIError(
                "Endereço recusado pela política local-only: só rede "
                "local/privada (ex.: 192.168.x.x, 10.x.x.x, 127.0.0.1). "
                "Endereço público ou de metadados de nuvem não é aceito.",
                422)
        host_part = f"[{host}]" if isinstance(ip, ipaddress.IPv6Address) else host
    elif host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        host_part = host
    else:
        raise LocalAIError(
            "Host recusado pela política local-only: use IP de rede "
            "local (192.168.x.x, 10.x.x.x, 172.16–31.x.x, 127.0.0.1), "
            "localhost ou nome .local/.lan/.home/.internal.", 422)
    port_part = f":{port}" if port else ""
    return f"{parsed.scheme}://{host_part}{port_part}/v1"


def _resolve_and_check(base_url: str) -> None:
    """Anti-SSRF/rebinding: nome local precisa resolver só para IP local."""
    host = urlparse(base_url).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None or host == "localhost":
        return
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise LocalAIError(
            f"Não consegui resolver '{host}' a partir do servidor. "
            "Confira se o nome existe na rede do servidor.", 502) from exc
    if not infos:
        raise LocalAIError(f"'{host}' não resolveu para nenhum endereço.", 502)
    for info in infos:
        addr = info[4][0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            raise LocalAIError(
                f"'{host}' resolveu para endereço inválido; recusado.", 502
            ) from None
        if not _ip_is_allowed(resolved):
            raise LocalAIError(
                f"'{host}' resolve para endereço não local ({addr}); "
                "recusado pela política local-only.", 502)


# ------------------------------------------------------------------- CRUD

def _dict(row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "base_url": row["base_url"],
        "default_model": row["default_model"],
        "is_default": bool(row["is_default"]),
        "last_status": row["last_status"], "last_error": row["last_error"],
        "last_checked_at": row["last_checked_at"],
        "last_latency_ms": row["last_latency_ms"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "api_key_stored": False,
    }


def _own(user_id: int, endpoint_id: int):
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM local_ai_endpoints WHERE id = ? AND user_id = ?",
        (endpoint_id, user_id),
    )
    if row is None:
        raise LocalAIError("Endpoint local não encontrado.", 404)
    return row


def list_endpoints(user) -> dict:
    ensure_schema()
    rows = db.query_all(
        "SELECT * FROM local_ai_endpoints WHERE user_id = ? ORDER BY id",
        (user["id"],),
    )
    limit = endpoint_limit(user)
    return {
        "endpoints": [_dict(r) for r in rows],
        "quota": {"used": len(rows), "limit": limit,
                  "remaining": max(0, limit - len(rows)),
                  "plan_id": effective_plan_id(user)},
        "privacy": PRIVACY_POLICY,
    }


def create_endpoint(user, name: str, base_url: str,
                    default_model: str = "", make_default: bool = False) -> dict:
    ensure_schema()
    clean_name = " ".join((name or "").split())
    if not clean_name:
        raise LocalAIError("Dê um nome ao endpoint (ex.: Ollama do PC).", 422)
    normalized = validate_base_url(base_url)
    limit = endpoint_limit(user)
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM local_ai_endpoints WHERE user_id = ?",
        (user["id"],),
    )["c"]
    if int(total) >= limit:
        raise LocalAIError(
            f"Limite de endpoints locais do seu plano atingido ({limit}).",
            429)
    duplicate = db.query_one(
        "SELECT id FROM local_ai_endpoints WHERE user_id = ? AND base_url = ?",
        (user["id"], normalized),
    )
    if duplicate is not None:
        raise LocalAIError("Esse endereço já está cadastrado.", 409)
    now = now_iso()
    is_default = 1 if (make_default or int(total) == 0) else 0
    if is_default:
        db.execute(
            "UPDATE local_ai_endpoints SET is_default = 0 WHERE user_id = ?",
            (user["id"],))
    eid = db.execute(
        "INSERT INTO local_ai_endpoints"
        " (user_id, name, base_url, default_model, is_default,"
        "  created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user["id"], clean_name[:80], normalized,
         (default_model or "").strip()[:200], is_default, now, now),
    )
    return _dict(_own(user["id"], int(eid)))


def update_endpoint(user, endpoint_id: int, name: str | None = None,
                    base_url: str | None = None,
                    default_model: str | None = None,
                    make_default: bool = False) -> dict:
    row = _own(user["id"], endpoint_id)
    sets, params = [], []
    if name is not None:
        clean = " ".join(name.split())
        if not clean:
            raise LocalAIError("Dê um nome ao endpoint.", 422)
        sets.append("name = ?")
        params.append(clean[:80])
    if base_url is not None:
        normalized = validate_base_url(base_url)
        duplicate = db.query_one(
            "SELECT id FROM local_ai_endpoints WHERE user_id = ?"
            " AND base_url = ? AND id != ?",
            (user["id"], normalized, endpoint_id),
        )
        if duplicate is not None:
            raise LocalAIError("Esse endereço já está cadastrado.", 409)
        sets.append("base_url = ?")
        params.append(normalized)
        sets.append("last_status = 'never_tested'")
        sets.append("last_error = ''")
    if default_model is not None:
        sets.append("default_model = ?")
        params.append(default_model.strip()[:200])
    if make_default:
        db.execute(
            "UPDATE local_ai_endpoints SET is_default = 0 WHERE user_id = ?",
            (user["id"],))
        sets.append("is_default = 1")
    if not sets:
        raise LocalAIError("Nada para atualizar.", 422)
    sets.append("updated_at = ?")
    params.extend([now_iso(), endpoint_id])
    db.execute(
        f"UPDATE local_ai_endpoints SET {', '.join(sets)} WHERE id = ?",
        tuple(params))
    return _dict(_own(user["id"], endpoint_id))


def delete_endpoint(user, endpoint_id: int) -> dict:
    row = _own(user["id"], endpoint_id)
    db.execute("DELETE FROM local_ai_endpoints WHERE id = ?", (endpoint_id,))
    if row["is_default"]:
        nxt = db.query_one(
            "SELECT id FROM local_ai_endpoints WHERE user_id = ?"
            " ORDER BY id LIMIT 1", (user["id"],))
        if nxt is not None:
            db.execute(
                "UPDATE local_ai_endpoints SET is_default = 1 WHERE id = ?",
                (nxt["id"],))
    return {"deleted": endpoint_id}


# ------------------------------------------------------------- adaptador HTTP
# Transporte substituível em testes (httpx.MockTransport); em produção,
# cliente real sem seguir redirect (redirect poderia sair da rede local).

_transport: httpx.BaseTransport | None = None


def set_transport_for_tests(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


def _client(timeout: float) -> httpx.Client:
    # trust_env=False: proxy do ambiente quebraria a política local-only
    # (e um proxy malformado derrubava a chamada com InvalidURL).
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT),
                        follow_redirects=False, transport=_transport,
                        trust_env=False)


def _headers(api_key: str | None) -> dict:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _record_status(endpoint_id: int, status: str, error: str,
                   latency_ms: int | None) -> None:
    db.execute(
        "UPDATE local_ai_endpoints SET last_status = ?, last_error = ?,"
        " last_checked_at = ?, last_latency_ms = ?, updated_at = ?"
        " WHERE id = ?",
        (status, error[:500], now_iso(), latency_ms, now_iso(), endpoint_id),
    )


def _fetch_models(row, api_key: str | None) -> dict:
    """GET /models OpenAI-compatível. Nunca baixa modelo."""
    _resolve_and_check(row["base_url"])
    started = time.monotonic()
    try:
        with _client(CONNECT_TIMEOUT + 10) as client:
            resp = client.get(f"{row['base_url']}/models",
                              headers=_headers(api_key))
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        latency = int((time.monotonic() - started) * 1000)
        message = (
            "Não consegui conectar no endpoint a partir do servidor "
            f"({type(exc).__name__}). Confira se o servidor local está "
            "ligado e acessível da rede do Pandora Astra (127.0.0.1 é o "
            "servidor, não o seu computador).")
        _record_status(row["id"], "unreachable", message, latency)
        return {"status": "unreachable", "reachable": False,
                "models": [], "latency_ms": latency, "error": message}
    latency = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        message = (f"O endpoint respondeu HTTP {resp.status_code} em "
                   "/models. Confira se é um servidor OpenAI-compatível "
                   "(Ollama/LM Studio/llama.cpp) e a chave, se houver.")
        _record_status(row["id"], "http_error", message, latency)
        return {"status": "http_error", "reachable": True,
                "http_status": resp.status_code, "models": [],
                "latency_ms": latency, "error": message}
    if len(resp.content) > MAX_RESPONSE_BYTES:
        message = "Resposta do endpoint grande demais; recusada."
        _record_status(row["id"], "invalid_response", message, latency)
        return {"status": "invalid_response", "reachable": True,
                "models": [], "latency_ms": latency, "error": message}
    try:
        data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("sem lista data")
        models = [str(m["id"]) for m in items
                  if isinstance(m, dict) and m.get("id")][:MAX_MODELS]
    except (ValueError, TypeError):
        message = ("O endpoint respondeu, mas não no formato "
                   "OpenAI-compatível esperado ({\"data\":[{\"id\":...}]}).")
        _record_status(row["id"], "invalid_response", message, latency)
        return {"status": "invalid_response", "reachable": True,
                "models": [], "latency_ms": latency, "error": message}
    _record_status(row["id"], "ok", "", latency)
    return {"status": "ok", "reachable": True, "models": models,
            "model_count": len(models), "latency_ms": latency, "error": ""}


def test_connection(user, endpoint_id: int, api_key: str | None = None) -> dict:
    row = _own(user["id"], endpoint_id)
    result = _fetch_models(row, api_key)
    result["endpoint"] = _dict(_own(user["id"], endpoint_id))
    result["note"] = ("Teste real a partir do servidor; nenhum modelo "
                      "foi baixado.")
    return result


def list_models(user, endpoint_id: int, api_key: str | None = None) -> dict:
    row = _own(user["id"], endpoint_id)
    result = _fetch_models(row, api_key)
    if result["status"] != "ok":
        raise LocalAIError(result["error"], 502)
    return {"endpoint_id": endpoint_id, "models": result["models"],
            "model_count": result["model_count"],
            "latency_ms": result["latency_ms"],
            "note": "Modelos que já existem no seu servidor local; "
                    "nada é baixado automaticamente."}


def chat(user, endpoint_id: int, model: str | None, messages: list[dict],
         api_key: str | None = None, temperature: float | None = None) -> dict:
    """Chat via adaptador OpenAI-compatível, com status honesto.

    A cota (kind ``local_ai``) é reservada/reembolsada pelo router.
    """
    row = _own(user["id"], endpoint_id)
    chosen_model = (model or row["default_model"] or "").strip()
    if not chosen_model:
        raise LocalAIError(
            "Informe o modelo ou defina um modelo padrão no endpoint. "
            "Liste os modelos existentes em /models do endpoint.", 422)
    if not messages or len(messages) > MAX_MESSAGES:
        raise LocalAIError(
            f"Envie de 1 a {MAX_MESSAGES} mensagens.", 422)
    clean_messages = []
    for msg in messages:
        role = str(msg.get("role", "")).strip()
        content = msg.get("content")
        if role not in ("system", "user", "assistant") \
                or not isinstance(content, str) or not content.strip():
            raise LocalAIError(
                "Mensagem inválida: role system/user/assistant e "
                "content de texto não vazio.", 422)
        if len(content) > MAX_MESSAGE_CHARS:
            raise LocalAIError("Mensagem muito longa.", 422)
        clean_messages.append({"role": role, "content": content})
    _resolve_and_check(row["base_url"])
    payload: dict = {"model": chosen_model, "messages": clean_messages,
                     "stream": False}
    if temperature is not None:
        payload["temperature"] = max(0.0, min(float(temperature), 2.0))
    started = time.monotonic()
    try:
        with _client(CHAT_TIMEOUT) as client:
            resp = client.post(f"{row['base_url']}/chat/completions",
                               json=payload, headers=_headers(api_key))
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        latency = int((time.monotonic() - started) * 1000)
        message = (f"Sem conexão com o endpoint local ({type(exc).__name__}). "
                   "Confira se ele está ligado e acessível do servidor.")
        _record_status(row["id"], "unreachable", message, latency)
        raise LocalAIError(message, 502) from exc
    latency = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or "")[:300]
            elif isinstance(err, str):
                detail = err[:300]
        except ValueError:
            detail = resp.text[:300]
        message = (f"O endpoint local respondeu HTTP {resp.status_code}"
                   + (f": {detail}" if detail else "")
                   + ". Se o modelo não existe lá, baixe-o manualmente "
                     "no seu servidor local — o Pandora não baixa modelos.")
        _record_status(row["id"], "http_error", message, latency)
        raise LocalAIError(message, 502)
    if len(resp.content) > MAX_RESPONSE_BYTES:
        raise LocalAIError("Resposta do endpoint grande demais; recusada.", 502)
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("content não é texto")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        message = ("O endpoint respondeu fora do formato "
                   "OpenAI-compatível esperado (choices[0].message.content).")
        _record_status(row["id"], "invalid_response", message, latency)
        raise LocalAIError(message, 502) from exc
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    _record_status(row["id"], "ok", "", latency)
    return {
        "endpoint_id": endpoint_id, "model": data.get("model") or chosen_model,
        "content": content, "usage": usage, "latency_ms": latency,
        "source": "local_endpoint",
        "note": "Resposta do seu servidor local; o texto não foi gravado "
                "no ledger, só a contagem de uso.",
    }
