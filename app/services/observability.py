"""Observabilidade do Pandora Astra (plano, seção 74).

Três peças, sem dependência externa e sem persistência nova:

1. **Logs estruturados JSON** — uma linha JSON por evento
   (``ts``, ``level``, ``logger``, ``event``, ``request_id``, ``fields``),
   com sanitização obrigatória de segredos e PII antes de emitir.
2. **Métricas em memória** — contadores e latências (amostras limitadas,
   percentis p50/p95/p99) e os erros recentes sanitizados. Reiniciar o
   processo zera as métricas: é telemetria operacional, não auditoria
   (auditoria continua em ``admin_audit``/``usage_ledger`` no banco).
3. **Middleware ASGI** — gera/reaproveita ``request_id``, mede cada
   requisição HTTP, alimenta as métricas e emite o log ``http_request``.

Nada aqui grava corpo de requisição/resposta, cookie, e-mail ou qualquer
segredo. Rotas são normalizadas (``/api/v1/projects/42`` vira
``/api/v1/projects/{id}``) para não explodir a cardinalidade nem vazar
identificadores nos rótulos das métricas.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import math
import re
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Iterable

REDACTED = "[REDACTED]"

# ---------------------------------------------------------------------------
# Sanitização (segredos e PII nunca vão para log/métrica/erro)
# ---------------------------------------------------------------------------

_SENSITIVE_KEY_EXACT = {
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "access_token", "refresh_token", "id_token", "authorization", "cookie",
    "set_cookie", "session", "session_id", "credential", "credentials",
    "private_key", "client_secret", "webhook_secret", "email", "e_mail",
    "cpf", "cnpj", "phone", "telefone", "celular", "ip", "client_ip",
    "remote_addr", "address", "endereco", "birth_date", "data_nascimento",
}
_SENSITIVE_KEY_PARTS = (
    "password", "passwd", "secret", "api_key", "apikey", "private_key",
    "credential", "authorization",
)


def _is_sensitive_key(key: Any) -> bool:
    name = str(key).strip().lower().replace("-", "_")
    if name in _SENSITIVE_KEY_EXACT:
        return True
    if name.endswith("_token") and not name.endswith("_token_count"):
        return True
    return any(part in name for part in _SENSITIVE_KEY_PARTS)


_TEXT_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Chave privada PEM (cabeçalho basta para redigir a linha).
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*", re.S), REDACTED),
    # Bearer/Basic em texto livre.
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
     r"\1 " + REDACTED),
    # JWT.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"),
     REDACTED),
    # Chaves conhecidas: OpenAI/Stripe (sk-...), AWS, GitHub, Slack.
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    # chave=valor / chave: valor com nome sensível.
    (re.compile(
        r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|"
        r"refresh[_-]?token|token|authorization|cookie)\b(\s*[:=]\s*)"
        r"(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2" + REDACTED),
    # E-mail, CPF, telefone BR formatado e cartão agrupado.
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
     REDACTED),
    (re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"), REDACTED),
    (re.compile(r"\(\d{2}\)\s?9?\d{4}-\d{4}\b"), REDACTED),
    (re.compile(r"\b(?:\d{4}[ -]){3}\d{4}\b"), REDACTED),
]


def sanitize_text(text: Any, max_len: int = 500) -> str:
    """Redige segredos/PII de um texto livre e limita o tamanho."""
    value = "" if text is None else str(text)
    for pattern, replacement in _TEXT_PATTERNS:
        value = pattern.sub(replacement, value)
    value = value.replace("\r", " ").replace("\n", " ").strip()
    if len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def sanitize(value: Any, *, max_depth: int = 4, max_items: int = 50,
             max_str: int = 500) -> Any:
    """Cópia sanitizada e JSON-segura de ``value`` (dict/list/escalar)."""
    if max_depth < 0:
        return REDACTED
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:max_items]:
            name = str(key)
            out[name] = REDACTED if _is_sensitive_key(name) else sanitize(
                item, max_depth=max_depth - 1, max_items=max_items,
                max_str=max_str)
        return out
    if isinstance(value, (list, tuple, set)):
        return [sanitize(item, max_depth=max_depth - 1,
                          max_items=max_items, max_str=max_str)
                for item in list(value)[:max_items]]
    if isinstance(value, str):
        return sanitize_text(value, max_len=max_str)
    if isinstance(value, (int, float, bool)) or value is None:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    return sanitize_text(repr(value), max_len=max_str)


# ---------------------------------------------------------------------------
# Percentis / estatísticas de latência (compartilhado com o Quality Engine)
# ---------------------------------------------------------------------------

def percentile(values: Iterable[float], q: float) -> float | None:
    """Percentil ``q`` (0–100) por interpolação linear; ``None`` se vazio."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    rank = (min(max(q, 0.0), 100.0) / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def latency_stats(samples_ms: Iterable[float]) -> dict:
    """Resumo de amostras de latência em ms (contagem/média/percentis)."""
    values = [float(v) for v in samples_ms]
    if not values:
        return {"count": 0, "min_ms": None, "mean_ms": None, "p50_ms": None,
                "p90_ms": None, "p95_ms": None, "p99_ms": None,
                "max_ms": None}
    return {
        "count": len(values),
        "min_ms": round(min(values), 3),
        "mean_ms": round(sum(values) / len(values), 3),
        "p50_ms": round(percentile(values, 50), 3),
        "p90_ms": round(percentile(values, 90), 3),
        "p95_ms": round(percentile(values, 95), 3),
        "p99_ms": round(percentile(values, 99), 3),
        "max_ms": round(max(values), 3),
    }


# ---------------------------------------------------------------------------
# request_id (contextvar para logs fora do handler enxergarem o mesmo id)
# ---------------------------------------------------------------------------

_request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pandora_request_id", default=None)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def new_request_id() -> str:
    """Mesmo formato já usado em ``app/main.py`` (12 hex)."""
    return uuid.uuid4().hex[:12]


def valid_request_id(value: Any) -> str | None:
    if isinstance(value, str) and _REQUEST_ID_RE.match(value.strip()):
        return value.strip()
    return None


def set_request_id(value: str | None) -> contextvars.Token:
    return _request_id_ctx.set(value)


def get_request_id() -> str | None:
    return _request_id_ctx.get()


def reset_request_id(token: contextvars.Token) -> None:
    _request_id_ctx.reset(token)


# ---------------------------------------------------------------------------
# Logs estruturados JSON
# ---------------------------------------------------------------------------

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_exception(exc: BaseException) -> dict:
    """Tipo + mensagem sanitizada + quadros (arquivo:linha:função).

    Sem variáveis locais e sem linhas de código-fonte: traceback completo
    pode carregar segredo/PII embutido em mensagens e argumentos.
    """
    frames = []
    tb = exc.__traceback__
    while tb is not None and len(frames) < 20:
        code = tb.tb_frame.f_code
        frames.append(f"{code.co_filename.rsplit('/', 1)[-1]}:"
                      f"{tb.tb_lineno}:{code.co_name}")
        tb = tb.tb_next
    return {
        "error_type": type(exc).__name__,
        "message": sanitize_text(str(exc), max_len=500),
        "frames": frames,
    }


class JsonFormatter(logging.Formatter):
    """Uma linha JSON por registro; campos sempre sanitizados."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(
                record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", record.getMessage()),
            "request_id": getattr(record, "request_id", None)
            or get_request_id(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload["fields"] = sanitize(fields)
        if record.exc_info and record.exc_info[1] is not None:
            payload["error"] = _safe_exception(record.exc_info[1])
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: int | str = logging.INFO, stream=None) -> logging.Logger:
    """Instala (uma única vez) o handler JSON no logger ``pandora``."""
    logger = logging.getLogger("pandora")
    logger.setLevel(level)
    logger.propagate = False
    for handler in logger.handlers:
        if getattr(handler, "_pandora_json", False):
            handler.setLevel(level)
            return logger
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(level)
    handler._pandora_json = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    return logger


def get_logger(name: str = "pandora") -> logging.Logger:
    if not name.startswith("pandora"):
        name = f"pandora.{name}"
    return logging.getLogger(name)


def log_event(event: str, *, level: int = logging.INFO,
              request_id: str | None = None,
              logger: logging.Logger | None = None,
              exc: BaseException | None = None, **fields: Any) -> None:
    """Emite um evento estruturado; ``fields`` são sanitizados no formato."""
    log = logger or get_logger()
    extra = {
        "event": sanitize_text(event, max_len=120),
        "fields": sanitize(fields),
        "request_id": valid_request_id(request_id) or get_request_id(),
    }
    if exc is not None:
        log.log(level, event, extra=extra,
                exc_info=(type(exc), exc, exc.__traceback__))
    else:
        log.log(level, event, extra=extra)


# ---------------------------------------------------------------------------
# Métricas em memória (contadores, latências, erros recentes)
# ---------------------------------------------------------------------------

_ID_SEGMENT_RE = re.compile(
    r"^(?:\d+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}|[0-9a-fA-F]{16,})$")


def normalize_path(path: str) -> str:
    """Rota sem query e com ids substituídos por ``{id}``."""
    clean = (path or "/").split("?", 1)[0].split("#", 1)[0]
    parts = []
    for segment in clean.split("/"):
        if segment and _ID_SEGMENT_RE.match(segment):
            parts.append("{id}")
        elif segment:
            # Segmento livre pode carregar e-mail/token: sanitiza e corta.
            parts.append(sanitize_text(segment, max_len=60))
        else:
            parts.append(segment)
    normalized = "/".join(parts) or "/"
    return normalized[:200]


def _label_key(name: str, labels: dict[str, Any]) -> str:
    if not labels:
        return name
    inner = ",".join(
        f"{key}={sanitize_text(labels[key], max_len=80)}"
        for key in sorted(labels))
    return f"{name}{{{inner}}}"


class MetricsRegistry:
    """Contadores/latências/erros em memória, seguros entre threads."""

    def __init__(self, *, max_latency_samples: int = 1000,
                 max_errors: int = 100) -> None:
        self.max_latency_samples = max_latency_samples
        self.max_errors = max_errors
        self._lock = threading.Lock()
        self._started_at = _utc_now_iso()
        self._started_mono = time.monotonic()
        self._counters: dict[str, int] = {}
        self._latencies: dict[str, deque] = {}
        self._errors: deque = deque(maxlen=max_errors)

    # -- escrita ---------------------------------------------------------
    def incr(self, name: str, amount: int = 1, **labels: Any) -> int:
        key = _label_key(name, labels)
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + int(amount)
            return self._counters[key]

    def observe(self, name: str, duration_ms: float, **labels: Any) -> None:
        key = _label_key(name, labels)
        with self._lock:
            samples = self._latencies.get(key)
            if samples is None:
                samples = self._latencies[key] = deque(
                    maxlen=self.max_latency_samples)
            samples.append(max(0.0, float(duration_ms)))

    def record_error(self, *, error_type: str, message: str,
                     request_id: str | None = None, route: str | None = None,
                     method: str | None = None,
                     status: int | None = None) -> dict:
        entry = {
            "ts": _utc_now_iso(),
            "request_id": valid_request_id(request_id),
            "method": sanitize_text(method, max_len=10) if method else None,
            "route": normalize_path(route) if route else None,
            "status": int(status) if status is not None else None,
            "error_type": sanitize_text(error_type, max_len=80),
            "message": sanitize_text(message, max_len=500),
        }
        with self._lock:
            self._errors.append(entry)
            self._counters["errors_total"] = \
                self._counters.get("errors_total", 0) + 1
        return entry

    def record_request(self, *, method: str, path: str, status: int,
                       duration_ms: float,
                       request_id: str | None = None) -> None:
        route = normalize_path(path)
        status_class = f"{int(status) // 100}xx"
        self.incr("http_requests_total", method=method.upper(),
                  route=route, status_class=status_class)
        self.observe("http_request_duration_ms", duration_ms,
                     method=method.upper(), route=route)
        if status >= 500:
            self.record_error(
                error_type="http_5xx",
                message=f"{method.upper()} {route} respondeu {status}.",
                request_id=request_id, route=route, method=method,
                status=status)

    # -- leitura ---------------------------------------------------------
    def snapshot(self, *, error_limit: int = 20) -> dict:
        with self._lock:
            counters = dict(sorted(self._counters.items()))
            latencies = {key: latency_stats(list(samples))
                         for key, samples in sorted(self._latencies.items())}
            errors = list(self._errors)[-max(0, error_limit):]
            errors.reverse()  # mais recente primeiro
            started_at = self._started_at
            uptime = time.monotonic() - self._started_mono
        return {
            "started_at": started_at,
            "uptime_seconds": round(uptime, 3),
            "counters": counters,
            "latencies": latencies,
            "recent_errors": errors,
            "limits": {
                "max_latency_samples_per_series": self.max_latency_samples,
                "max_recent_errors": self.max_errors,
            },
            "note": ("Métricas em memória desde o início do processo; "
                     "reiniciar zera. Sem corpo, cookie, e-mail ou segredo."),
        }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._latencies.clear()
            self._errors.clear()
            self._started_at = _utc_now_iso()
            self._started_mono = time.monotonic()


#: Registro global do processo (o middleware e os routers usam este).
metrics = MetricsRegistry()


def reset_metrics() -> None:
    metrics.reset()


def observability_snapshot(error_limit: int = 20) -> dict:
    return metrics.snapshot(error_limit=error_limit)


# ---------------------------------------------------------------------------
# Middleware ASGI
# ---------------------------------------------------------------------------

class ObservabilityMiddleware:
    """Mede e registra cada requisição HTTP (métricas + log JSON).

    ``request_id``: reaproveita, nesta ordem, o já presente em
    ``scope["state"]`` (middleware de segurança atual), o header
    ``X-Request-Id`` válido do cliente, ou gera um novo. Se a resposta já
    trouxer ``X-Request-Id`` (middleware interno), esse é o id canônico
    gravado nas métricas/log — log e resposta nunca divergem.

    Exceção não tratada é registrada (sanitizada) e **relançada**: quem
    responde o 500 é o handler externo da aplicação, que deve incluir o
    ``request_id`` de ``scope["state"]`` no corpo/header.
    """

    def __init__(self, app, *, registry: MetricsRegistry | None = None,
                 log_requests: bool = True,
                 quiet_paths: Iterable[str] = ("/health/live",)) -> None:
        self.app = app
        self.registry = registry or metrics
        self.log_requests = log_requests
        self.quiet_paths = tuple(quiet_paths)
        self.logger = get_logger("http")

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        state = scope.setdefault("state", {})
        request_id = (valid_request_id(state.get("request_id"))
                      or valid_request_id(headers.get("x-request-id"))
                      or new_request_id())
        state["request_id"] = request_id
        token = set_request_id(request_id)

        method = scope.get("method", "GET")
        path = scope.get("path", "/")
        started = time.perf_counter()
        status_holder: dict[str, int | None] = {"status": None}
        canonical_id: dict[str, str] = {"id": request_id}

        async def send_wrapper(message) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 500))
                response_headers = message.setdefault("headers", [])
                for key, value in response_headers:
                    if key.decode("latin-1").lower() == "x-request-id":
                        found = valid_request_id(value.decode("latin-1"))
                        if found:
                            canonical_id["id"] = found
                        break
                else:
                    response_headers.append(
                        (b"x-request-id", request_id.encode("latin-1")))
            await send(message)

        failure: BaseException | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except asyncio.CancelledError:
            status_holder["status"] = status_holder["status"] or 499
            raise
        except BaseException as exc:  # registra e relança (handler externo)
            failure = exc
            status_holder["status"] = status_holder["status"] or 500
            self.registry.record_error(
                error_type=type(exc).__name__, message=str(exc),
                request_id=canonical_id["id"], route=path, method=method,
                status=status_holder["status"])
            raise
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            status = status_holder["status"] or 500
            # 5xx já vira erro recente em record_request; exceção não
            # tratada já foi registrada acima (evita duplicar a entrada).
            if failure is None:
                self.registry.record_request(
                    method=method, path=path, status=status,
                    duration_ms=duration_ms, request_id=canonical_id["id"])
            else:
                self.registry.incr(
                    "http_requests_total", method=method.upper(),
                    route=normalize_path(path),
                    status_class=f"{status // 100}xx")
                self.registry.observe(
                    "http_request_duration_ms", duration_ms,
                    method=method.upper(), route=normalize_path(path))
            if self.log_requests:
                quiet = path.startswith(self.quiet_paths)
                log_event(
                    "http_request",
                    level=logging.DEBUG if quiet else logging.INFO,
                    request_id=canonical_id["id"], logger=self.logger,
                    method=method.upper(), route=normalize_path(path),
                    status=status, duration_ms=round(duration_ms, 3))
            reset_request_id(token)


# ---------------------------------------------------------------------------
# Alertas (observabilidade): avaliação determinística do snapshot
# ---------------------------------------------------------------------------

#: Limiares padrão da avaliação de observabilidade. A avaliação é pura;
#: quem registra e notifica por e-mail (usaesuporte@gmail.com, com
#: deduplicação) é ``services/alerts.py``.
ALERT_THRESHOLDS = {
    "error_rate_5xx_percent": 5.0,
    "min_requests_for_rate": 20,
    "p95_ms": 3000.0,
    "recent_errors": 10,
}


def evaluate_alerts(snapshot: dict | None = None) -> dict:
    """Avalia o snapshot e devolve alertas ativos (vazio = saudável).

    Regras: taxa 5xx acima do limiar (com volume mínimo), p95 de
    qualquer rota acima do limiar, e muitos erros recentes."""
    snap = snapshot if snapshot is not None else observability_snapshot()
    counters = snap.get("counters") or {}
    total = sum(v for k, v in counters.items()
                if k.startswith("http_requests_total"))
    errors_5xx = sum(v for k, v in counters.items()
                     if k.startswith("http_requests_total")
                     and "status_class=5xx" in k)
    alerts: list[dict] = []
    if total >= ALERT_THRESHOLDS["min_requests_for_rate"] and total:
        rate = 100.0 * errors_5xx / total
        if rate > ALERT_THRESHOLDS["error_rate_5xx_percent"]:
            alerts.append({
                "id": "error_rate_5xx", "severity": "alta",
                "message": f"Taxa de erros 5xx em {rate:.1f}% "
                           f"({errors_5xx}/{total} requisições).",
                "value": round(rate, 2),
                "threshold": ALERT_THRESHOLDS["error_rate_5xx_percent"],
            })
    for series, stats in (snap.get("latencies") or {}).items():
        p95 = (stats or {}).get("p95_ms")
        if p95 is not None and p95 > ALERT_THRESHOLDS["p95_ms"]:
            alerts.append({
                "id": "latency_p95", "severity": "média",
                "message": f"p95 alto em {series}: {p95:.0f} ms.",
                "value": p95, "threshold": ALERT_THRESHOLDS["p95_ms"],
            })
    recent = len(snap.get("recent_errors") or [])
    if recent >= ALERT_THRESHOLDS["recent_errors"]:
        alerts.append({
            "id": "recent_errors", "severity": "média",
            "message": f"{recent} erros recentes registrados.",
            "value": recent,
            "threshold": ALERT_THRESHOLDS["recent_errors"],
        })
    return {
        "healthy": not alerts,
        "alerts": alerts,
        "requests_total": total,
        "errors_5xx": errors_5xx,
        "thresholds": dict(ALERT_THRESHOLDS),
        "note": ("Avaliação em memória; o registro persistido e o e-mail "
                 "para usaesuporte@gmail.com (alta/crítica, deduplicado) "
                 "ficam em services/alerts.py e no Painel Admin."),
    }
