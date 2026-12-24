"""Extensões declarativas (seção 59): manifesto + permissões explícitas.

SEGURANÇA — o que uma extensão PODE ser aqui:
- Apenas DECLARATIVA: modelos de prompt (``prompt_templates``) e
  ferramentas webhook (``tools`` com URL HTTPS). Nenhum código do
  usuário roda no servidor: campos de código/script/comando em qualquer
  nível do manifesto são recusados, e não existe eval/exec/subprocess.
- Permissões explícitas e mínimas, concedidas na instalação pelo
  usuário: ``prompts.use`` (renderizar modelos) e ``webhooks.call``
  (chamar as ferramentas). Sem concessão, a ação é recusada (403).
- Webhook com ALLOWLIST dupla: (1) cada host da ferramenta precisa ser
  aprovado explicitamente pelo usuário na instalação
  (``approved_webhook_hosts``); (2) se o ambiente definir
  ``PANDORA_EXTENSION_WEBHOOK_HOSTS`` (lista separada por vírgula), o
  host também precisa estar nela. HTTPS obrigatório, porta 443,
  sem credencial na URL, IP público apenas (privado/loopback/link-local
  recusados, inclusive após resolução DNS — anti-SSRF), sem redirect,
  timeout curto e resposta limitada.
- Compatibilidade de versão: ``min_app_version``/``max_app_version`` do
  manifesto são conferidos contra ``APP_VERSION`` na instalação.
- Ativar/desativar/remover a qualquer momento; desativada não renderiza
  prompt nem chama webhook. O registro de invocações guarda só
  metadados (ferramenta/status/data), nunca o payload.

Cotas por plano (backend-enforced): extensões instaladas e chamadas de
ferramenta por dia (kind ``extension_tool``, mesmo teto diário do plano,
com reembolso em falha de rede/HTTP).
"""
from __future__ import annotations

from .quotas import effective_plan_id

import ipaddress
import json
import os
import re
import socket
import time
from urllib.parse import urlparse

import httpx

from .. import db
from ..security import now_iso

APP_VERSION = "0.7.3"  # manter igual a app.main.VERSION na integração

PERMISSIONS = {
    "prompts.use": "Usar os modelos de prompt declarados pela extensão.",
    "webhooks.call": "Chamar as ferramentas webhook declaradas, só nos "
                     "hosts aprovados por você.",
}
PLAN_EXTENSION_LIMITS = {
    "free": 3, "starter": 10, "creator": 25,
    "pro": 50, "ultra": 100, "business": 200,
}
OWNER_EXTENSION_LIMIT = 200
MAX_MANIFEST_BYTES = 64 * 1024
MAX_TEMPLATES = 20
MAX_TOOLS = 20
MAX_TEMPLATE_CHARS = 8000
MAX_INPUT_BYTES = 32 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
WEBHOOK_TIMEOUT = 10.0

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
# Campos que indicariam código executável: recusados em qualquer nível.
_FORBIDDEN_KEYS = {
    "code", "script", "eval", "exec", "command", "shell", "executable",
    "entrypoint", "main", "handler", "function", "javascript", "python",
    "wasm", "binary", "install_script", "postinstall",
}
_TOP_LEVEL_KEYS = {
    "id", "name", "version", "description", "author", "homepage",
    "min_app_version", "max_app_version", "permissions", "contributes",
}

EXAMPLE_MANIFEST = {
    "id": "exemplo.resumo",
    "name": "Resumo rápido (exemplo)",
    "version": "1.0.0",
    "description": "Modelo de prompt declarativo de exemplo.",
    "min_app_version": "0.6.0",
    "permissions": ["prompts.use"],
    "contributes": {
        "prompt_templates": [{
            "id": "resumir",
            "title": "Resumir texto",
            "template": "Resuma em até 5 tópicos:\n\n{{texto}}",
            "variables": ["texto"],
        }],
        "tools": [],
    },
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_extensions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    ext_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest TEXT NOT NULL,
    granted_permissions TEXT NOT NULL DEFAULT '[]',
    approved_hosts TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    installed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, ext_id)
);
CREATE INDEX IF NOT EXISTS idx_user_extensions ON user_extensions(user_id, id);
CREATE TABLE IF NOT EXISTS extension_invocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    extension_id INTEGER NOT NULL REFERENCES user_extensions(id) ON DELETE CASCADE,
    tool_id TEXT NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ext_invocations
    ON extension_invocations(user_id, created_at);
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


class ExtensionError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


def extension_limit(user) -> int:
    if user["role"] == "OWNER":
        return OWNER_EXTENSION_LIMIT
    return PLAN_EXTENSION_LIMITS.get(effective_plan_id(user), 3)


# ------------------------------------------------------------- manifesto

def _semver(value: str, field: str) -> tuple[int, int, int]:
    match = _SEMVER_RE.match(str(value or "").strip())
    if not match:
        raise ExtensionError(
            f"{field} inválida: use versão semântica X.Y.Z (ex.: 1.0.0).", 422)
    return tuple(int(p) for p in match.groups())


def _reject_code_fields(node, path: str = "manifest") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _FORBIDDEN_KEYS:
                raise ExtensionError(
                    f"Campo '{key}' recusado em {path}: extensões são "
                    "declarativas (prompt/webhook); código do usuário "
                    "não roda no servidor.", 422)
            _reject_code_fields(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _reject_code_fields(item, f"{path}[{i}]")


def validate_webhook_url(raw: str) -> tuple[str, str]:
    """Retorna (url, host) se a URL webhook é aceitável (sem rede)."""
    url = (raw or "").strip()
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ExtensionError(
            "Ferramenta webhook exige URL https:// (sem http).", 422)
    if parsed.username or parsed.password:
        raise ExtensionError("Webhook sem usuário/senha na URL.", 422)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "." not in host:
        raise ExtensionError("Host do webhook inválido.", 422)
    try:
        port = parsed.port
    except ValueError:
        raise ExtensionError("Porta do webhook inválida.", 422) from None
    if port not in (None, 443):
        raise ExtensionError("Webhook só na porta 443 (HTTPS padrão).", 422)
    if host == "localhost" or host.endswith(
            (".local", ".lan", ".home", ".internal")):
        raise ExtensionError(
            "Webhook para rede local é recusado (anti-SSRF).", 422)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise ExtensionError(
            "Webhook para IP não público é recusado (anti-SSRF).", 422)
    return url, host


def validate_manifest(manifest) -> dict:
    """Valida e normaliza o manifesto; levanta ExtensionError se inválido."""
    if not isinstance(manifest, dict):
        raise ExtensionError("Manifesto precisa ser um objeto JSON.", 422)
    if len(json.dumps(manifest)) > MAX_MANIFEST_BYTES:
        raise ExtensionError("Manifesto grande demais (máx. 64 KB).", 422)
    _reject_code_fields(manifest)
    unknown = set(manifest) - _TOP_LEVEL_KEYS
    if unknown:
        raise ExtensionError(
            f"Campos desconhecidos no manifesto: {', '.join(sorted(unknown))}.",
            422)
    ext_id = str(manifest.get("id") or "").strip().lower()
    if not _ID_RE.match(ext_id):
        raise ExtensionError(
            "id da extensão inválido: minúsculas, números, ponto, hífen "
            "ou sublinhado (2–64 caracteres).", 422)
    name = " ".join(str(manifest.get("name") or "").split())
    if not name or len(name) > 80:
        raise ExtensionError("Nome da extensão obrigatório (até 80).", 422)
    version = str(manifest.get("version") or "").strip()
    _semver(version, "version")
    app = _semver(APP_VERSION, "APP_VERSION")
    min_v = manifest.get("min_app_version")
    max_v = manifest.get("max_app_version")
    if min_v and app < _semver(min_v, "min_app_version"):
        raise ExtensionError(
            f"Extensão exige Pandora Astra >= {min_v}; esta é {APP_VERSION}.",
            409)
    if max_v and app > _semver(max_v, "max_app_version"):
        raise ExtensionError(
            f"Extensão compatível só até Pandora Astra {max_v}; "
            f"esta é {APP_VERSION}.", 409)
    permissions = manifest.get("permissions") or []
    if not isinstance(permissions, list) \
            or any(p not in PERMISSIONS for p in permissions):
        raise ExtensionError(
            "permissions inválidas. Permitidas: "
            + ", ".join(sorted(PERMISSIONS)) + ".", 422)
    contributes = manifest.get("contributes") or {}
    if not isinstance(contributes, dict) \
            or set(contributes) - {"prompt_templates", "tools"}:
        raise ExtensionError(
            "contributes só aceita prompt_templates e tools.", 422)
    templates = contributes.get("prompt_templates") or []
    tools = contributes.get("tools") or []
    if not isinstance(templates, list) or len(templates) > MAX_TEMPLATES:
        raise ExtensionError(
            f"prompt_templates: lista de até {MAX_TEMPLATES}.", 422)
    if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
        raise ExtensionError(f"tools: lista de até {MAX_TOOLS}.", 422)
    if not templates and not tools:
        raise ExtensionError(
            "A extensão precisa declarar ao menos um modelo de prompt "
            "ou uma ferramenta webhook.", 422)
    clean_templates, seen = [], set()
    for tpl in templates:
        if not isinstance(tpl, dict) \
                or set(tpl) - {"id", "title", "template", "variables"}:
            raise ExtensionError("Modelo de prompt com campos inválidos.", 422)
        tid = str(tpl.get("id") or "").strip().lower()
        template = tpl.get("template")
        if not _ID_RE.match(tid) or tid in seen:
            raise ExtensionError(f"id de modelo inválido/duplicado: {tid!r}.", 422)
        if not isinstance(template, str) or not template.strip() \
                or len(template) > MAX_TEMPLATE_CHARS:
            raise ExtensionError(
                f"Modelo '{tid}': template obrigatório (até "
                f"{MAX_TEMPLATE_CHARS} caracteres).", 422)
        variables = tpl.get("variables") or sorted(set(_VAR_RE.findall(template)))
        if not isinstance(variables, list) \
                or any(not isinstance(v, str) for v in variables):
            raise ExtensionError(f"Modelo '{tid}': variables inválidas.", 422)
        seen.add(tid)
        clean_templates.append({
            "id": tid,
            "title": " ".join(str(tpl.get("title") or tid).split())[:80],
            "template": template,
            "variables": list(dict.fromkeys(variables)),
        })
    clean_tools, seen_tools = [], set()
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) - {
                "id", "name", "description", "webhook_url"}:
            raise ExtensionError("Ferramenta com campos inválidos.", 422)
        tid = str(tool.get("id") or "").strip().lower()
        if not _ID_RE.match(tid) or tid in seen_tools:
            raise ExtensionError(
                f"id de ferramenta inválido/duplicado: {tid!r}.", 422)
        url, host = validate_webhook_url(str(tool.get("webhook_url") or ""))
        seen_tools.add(tid)
        clean_tools.append({
            "id": tid,
            "name": " ".join(str(tool.get("name") or tid).split())[:80],
            "description": str(tool.get("description") or "")[:300],
            "webhook_url": url, "host": host,
        })
    if clean_templates and "prompts.use" not in permissions:
        raise ExtensionError(
            "Extensão com modelos de prompt precisa declarar a "
            "permissão prompts.use.", 422)
    if clean_tools and "webhooks.call" not in permissions:
        raise ExtensionError(
            "Extensão com ferramentas webhook precisa declarar a "
            "permissão webhooks.call.", 422)
    return {
        "id": ext_id, "name": name, "version": version,
        "description": str(manifest.get("description") or "")[:500],
        "author": str(manifest.get("author") or "")[:80],
        "min_app_version": min_v, "max_app_version": max_v,
        "permissions": list(dict.fromkeys(permissions)),
        "contributes": {"prompt_templates": clean_templates,
                        "tools": clean_tools},
        "app_version": APP_VERSION, "compatible": True,
    }


def env_allowlist() -> set[str] | None:
    raw = os.environ.get("PANDORA_EXTENSION_WEBHOOK_HOSTS", "").strip()
    if not raw:
        return None
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


# ------------------------------------------------------------------- CRUD

def _dict(row) -> dict:
    manifest = json.loads(row["manifest"])
    return {
        "id": row["id"], "ext_id": row["ext_id"], "name": row["name"],
        "version": row["version"], "enabled": bool(row["enabled"]),
        "description": manifest.get("description", ""),
        "permissions_declared": manifest.get("permissions", []),
        "granted_permissions": json.loads(row["granted_permissions"]),
        "approved_webhook_hosts": json.loads(row["approved_hosts"]),
        "prompt_templates": [
            {k: t[k] for k in ("id", "title", "variables")}
            for t in manifest["contributes"]["prompt_templates"]],
        "tools": [
            {k: t[k] for k in ("id", "name", "description", "host")}
            for t in manifest["contributes"]["tools"]],
        "manifest": manifest,
        "installed_at": row["installed_at"], "updated_at": row["updated_at"],
    }


def _own(user_id: int, extension_id: int):
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM user_extensions WHERE id = ? AND user_id = ?",
        (extension_id, user_id),
    )
    if row is None:
        raise ExtensionError("Extensão não encontrada.", 404)
    return row


def list_extensions(user) -> dict:
    ensure_schema()
    rows = db.query_all(
        "SELECT * FROM user_extensions WHERE user_id = ? ORDER BY id",
        (user["id"],),
    )
    limit = extension_limit(user)
    return {
        "extensions": [_dict(r) for r in rows],
        "quota": {"used": len(rows), "limit": limit,
                  "remaining": max(0, limit - len(rows)),
                  "plan_id": effective_plan_id(user)},
        "app_version": APP_VERSION,
        "permissions_catalog": [
            {"id": pid, "description": desc}
            for pid, desc in PERMISSIONS.items()],
        "declarative_only": True,
        "note": "Extensões são declarativas (prompt/webhook); nenhum "
                "código de extensão roda no servidor.",
    }


def install(user, manifest, granted_permissions: list[str],
            approved_webhook_hosts: list[str]) -> dict:
    ensure_schema()
    clean = validate_manifest(manifest)
    granted = list(dict.fromkeys(granted_permissions or []))
    if any(p not in PERMISSIONS for p in granted):
        raise ExtensionError("Permissão concedida desconhecida.", 422)
    not_declared = [p for p in granted if p not in clean["permissions"]]
    if not_declared:
        raise ExtensionError(
            "Permissão concedida não declarada no manifesto: "
            + ", ".join(not_declared) + ".", 422)
    hosts = sorted({str(h).strip().lower()
                    for h in (approved_webhook_hosts or []) if str(h).strip()})
    tool_hosts = sorted({t["host"] for t in clean["contributes"]["tools"]})
    if tool_hosts:
        missing = [h for h in tool_hosts if h not in hosts]
        if missing:
            raise ExtensionError(
                "Aprove explicitamente cada host de webhook para "
                "instalar: " + ", ".join(missing) + ".", 422)
        allow = env_allowlist()
        if allow is not None:
            blocked = [h for h in tool_hosts if h not in allow]
            if blocked:
                raise ExtensionError(
                    "Host fora da allowlist do servidor: "
                    + ", ".join(blocked) + ".", 403)
    limit = extension_limit(user)
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM user_extensions WHERE user_id = ?",
        (user["id"],),
    )["c"]
    existing = db.query_one(
        "SELECT id FROM user_extensions WHERE user_id = ? AND ext_id = ?",
        (user["id"], clean["id"]),
    )
    if existing is None and int(total) >= limit:
        raise ExtensionError(
            f"Limite de extensões do seu plano atingido ({limit}).", 429)
    now = now_iso()
    if existing is not None:  # reinstalar/atualizar a mesma extensão
        db.execute(
            "UPDATE user_extensions SET name = ?, version = ?, manifest = ?,"
            " granted_permissions = ?, approved_hosts = ?, updated_at = ?"
            " WHERE id = ?",
            (clean["name"], clean["version"], json.dumps(clean),
             json.dumps(granted), json.dumps(hosts), now, existing["id"]),
        )
        return _dict(_own(user["id"], int(existing["id"])))
    eid = db.execute(
        "INSERT INTO user_extensions"
        " (user_id, ext_id, name, version, manifest, granted_permissions,"
        "  approved_hosts, enabled, installed_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (user["id"], clean["id"], clean["name"], clean["version"],
         json.dumps(clean), json.dumps(granted), json.dumps(hosts), now, now),
    )
    return _dict(_own(user["id"], int(eid)))


def set_enabled(user, extension_id: int, enabled: bool) -> dict:
    _own(user["id"], extension_id)
    db.execute(
        "UPDATE user_extensions SET enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, now_iso(), extension_id),
    )
    return _dict(_own(user["id"], extension_id))


def update_grants(user, extension_id: int, granted_permissions: list[str],
                  approved_webhook_hosts: list[str]) -> dict:
    row = _own(user["id"], extension_id)
    manifest = json.loads(row["manifest"])
    granted = list(dict.fromkeys(granted_permissions or []))
    if any(p not in manifest["permissions"] for p in granted):
        raise ExtensionError(
            "Só dá para conceder permissões declaradas no manifesto.", 422)
    hosts = sorted({str(h).strip().lower()
                    for h in (approved_webhook_hosts or []) if str(h).strip()})
    tool_hosts = {t["host"] for t in manifest["contributes"]["tools"]}
    extra = [h for h in hosts if h not in tool_hosts]
    if extra:
        raise ExtensionError(
            "Host aprovado que a extensão não declara: "
            + ", ".join(extra) + ".", 422)
    db.execute(
        "UPDATE user_extensions SET granted_permissions = ?,"
        " approved_hosts = ?, updated_at = ? WHERE id = ?",
        (json.dumps(granted), json.dumps(hosts), now_iso(), extension_id),
    )
    return _dict(_own(user["id"], extension_id))


def remove(user, extension_id: int) -> dict:
    _own(user["id"], extension_id)
    db.execute("DELETE FROM user_extensions WHERE id = ?", (extension_id,))
    return {"removed": extension_id}


# ------------------------------------------------------------------- uso

def _require(row, permission: str) -> dict:
    if not row["enabled"]:
        raise ExtensionError(
            "Extensão desativada. Ative para usar.", 409)
    if permission not in json.loads(row["granted_permissions"]):
        raise ExtensionError(
            f"Permissão '{permission}' não concedida a esta extensão. "
            "Conceda explicitamente para usar.", 403)
    return json.loads(row["manifest"])


def render_prompt(user, extension_id: int, template_id: str,
                  variables: dict) -> dict:
    """Substitui {{variavel}} — substituição textual, sem eval."""
    row = _own(user["id"], extension_id)
    manifest = _require(row, "prompts.use")
    tpl = next((t for t in manifest["contributes"]["prompt_templates"]
                if t["id"] == template_id), None)
    if tpl is None:
        raise ExtensionError("Modelo de prompt não encontrado.", 404)
    values = variables or {}
    if not isinstance(values, dict):
        raise ExtensionError("variables precisa ser um objeto.", 422)
    needed = sorted(set(_VAR_RE.findall(tpl["template"])))
    missing = [v for v in needed if v not in values
               or str(values[v]).strip() == ""]
    if missing:
        raise ExtensionError(
            "Variáveis faltando: " + ", ".join(missing) + ".", 422)
    rendered = _VAR_RE.sub(lambda m: str(values[m.group(1)]), tpl["template"])
    return {"extension_id": extension_id, "template_id": template_id,
            "title": tpl["title"], "rendered": rendered,
            "variables_used": needed}


_transport: httpx.BaseTransport | None = None


def set_transport_for_tests(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


def _check_host_public(host: str) -> None:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ExtensionError(
                "Host do webhook não é público; recusado (anti-SSRF).", 403)
        return
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ExtensionError(
            f"Não consegui resolver o host do webhook '{host}'.", 502) from exc
    if not infos:
        raise ExtensionError(f"Host '{host}' não resolveu.", 502)
    for info in infos:
        addr = info[4][0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            raise ExtensionError(
                "Host do webhook resolveu para endereço inválido.", 403
            ) from None
        if not resolved.is_global:
            raise ExtensionError(
                f"Host '{host}' resolve para endereço não público "
                f"({addr}); recusado (anti-SSRF).", 403)


def call_tool(user, extension_id: int, tool_id: str, payload) -> dict:
    """Chama a ferramenta webhook (allowlist + permissão + HTTPS).

    A cota diária (kind ``extension_tool``) é reservada/reembolsada
    pelo router. O payload não é gravado; só metadados da invocação.
    """
    row = _own(user["id"], extension_id)
    manifest = _require(row, "webhooks.call")
    tool = next((t for t in manifest["contributes"]["tools"]
                 if t["id"] == tool_id), None)
    if tool is None:
        raise ExtensionError("Ferramenta não encontrada nesta extensão.", 404)
    url, host = validate_webhook_url(tool["webhook_url"])
    if host not in json.loads(row["approved_hosts"]):
        raise ExtensionError(
            f"Host '{host}' não está aprovado por você para esta "
            "extensão.", 403)
    allow = env_allowlist()
    if allow is not None and host not in allow:
        raise ExtensionError(
            f"Host '{host}' fora da allowlist do servidor.", 403)
    body = {"extension": row["ext_id"], "tool": tool_id,
            "input": payload if payload is not None else {}}
    if len(json.dumps(body)) > MAX_INPUT_BYTES:
        raise ExtensionError("Payload da ferramenta grande demais.", 422)
    _check_host_public(host)
    started = time.monotonic()
    status, http_status = "error", None
    try:
        with httpx.Client(timeout=httpx.Timeout(WEBHOOK_TIMEOUT, connect=5.0),
                          follow_redirects=False,
                          transport=_transport) as client:
            resp = client.post(url, json=body,
                               headers={"Accept": "application/json",
                                        "User-Agent": "PandoraAstra-Extensions/0.6"})
        http_status = resp.status_code
        latency = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            status = "http_error"
            raise ExtensionError(
                f"A ferramenta respondeu HTTP {resp.status_code}.", 502)
        content = resp.content[:MAX_RESPONSE_BYTES]
        truncated = len(resp.content) > MAX_RESPONSE_BYTES
        try:
            result = json.loads(content)
            result_kind = "json"
        except ValueError:
            result = content.decode("utf-8", "replace")
            result_kind = "text"
        status = "ok"
        return {"extension_id": extension_id, "tool_id": tool_id,
                "host": host, "http_status": http_status,
                "latency_ms": latency, "result_kind": result_kind,
                "result": result, "truncated": truncated}
    except httpx.HTTPError as exc:
        status = "unreachable"
        raise ExtensionError(
            f"Sem conexão com a ferramenta ({type(exc).__name__}).", 502
        ) from exc
    finally:
        db.execute(
            "INSERT INTO extension_invocations"
            " (user_id, extension_id, tool_id, status, http_status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (user["id"], extension_id, tool_id, status, http_status, now_iso()),
        )
