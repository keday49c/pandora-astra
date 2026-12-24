"""Alertas externos do Pandora Astra (registro + e-mail ao proprietário).

Eventos críticos viram registro persistido em ``system_alerts`` e, quando
a severidade é alta/crítica, notificação por e-mail para
``usaesuporte@gmail.com`` pela rota Azure Email já existente
(``services/email.py``, identidade gerenciada da VM — nenhuma chave nova
e nenhum segredo no corpo do e-mail: título/mensagem/contexto passam
pela sanitização de ``services/observability.py``).

Deduplicação: a mesma causa (``dedup_key``) gera UMA linha; repetições
incrementam ``occurrences``/``last_seen_at`` e não reenviam e-mail
dentro do cooldown (1h). Depois do cooldown, uma recorrência renotifica.
Status do e-mail é sempre honesto: ``pending`` (registrado, aguardando
o despachante), ``sent``, ``failed``, ``not_configured`` ou
``not_required`` (severidade média, só painel). Nada é simulado: sem
endpoint/remetente configurados o status fica ``not_configured``.

Quem dispara: ``jobs.finish_job`` registra falha de job (sem e-mail
síncrono no caminho do job); o agendador do lifespan e o botão/rota do
Admin chamam ``evaluate_and_notify`` (erro repetido, jobs falhando,
disco/GPU/RAM) + ``dispatch_pending``.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import Settings
from . import governor, observability
from .email import EmailNotConfigured, send_email

ALERT_RECIPIENT = "usaesuporte@gmail.com"
COOLDOWN_SECONDS = 3600
REPEATED_ERROR_MIN = 3
FAILED_JOBS_WINDOW_SECONDS = 3600
FAILED_JOBS_MIN = 3
DISK_FREE_RATIO_MIN = 0.10
DISK_FREE_BYTES_MIN = 5 * 1024**3
GPU_VRAM_RATIO_MAX = 0.95
RAM_FREE_RATIO_MIN = 0.10

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS system_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dedup_key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'alta',
        title TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        context TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'active',
        occurrences INTEGER NOT NULL DEFAULT 1,
        notify INTEGER NOT NULL DEFAULT 1,
        email_status TEXT NOT NULL DEFAULT 'pending',
        email_attempts INTEGER NOT NULL DEFAULT 0,
        email_last_attempt_at TEXT,
        email_sent_at TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        resolved_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_system_alerts_status "
    "ON system_alerts(status, last_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_system_alerts_email "
    "ON system_alerts(email_status, notify)",
)
_schema_ready_for: int | None = None


def ensure_schema() -> None:
    global _schema_ready_for
    conn_id = id(db.get_conn())
    if _schema_ready_for == conn_id:
        return
    for statement in _SCHEMA:
        db.execute(statement)
    _schema_ready_for = conn_id


def _now(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _normalize_key(text: str) -> str:
    """Chave de causa: sem números/ids, para a mesma falha deduplicar."""
    clean = observability.sanitize_text(text, max_len=300).lower()
    clean = re.sub(r"[0-9a-f]{8,}", "#", clean)
    clean = re.sub(r"\d+", "#", clean)
    return re.sub(r"\s+", " ", clean).strip()[:200]


def _fingerprint(dedup_key: str) -> str:
    return hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()[:32]


def _row_dict(row) -> dict:
    data = dict(row)
    try:
        data["context"] = json.loads(data.get("context") or "{}")
    except ValueError:
        data["context"] = {}
    data["notify"] = bool(data.get("notify"))
    return data


def record_alert(kind: str, title: str, message: str = "", *,
                 severity: str = "alta", context: dict | None = None,
                 dedup_key: str | None = None, notify: bool | None = None,
                 now: datetime | None = None) -> dict:
    """Registra (ou agrega) um alerta. Não envia e-mail: quem envia é
    ``dispatch_pending``, para o caminho do job nunca travar em rede."""
    ensure_schema()
    moment = _now(now)
    stamp = _iso(moment)
    clean_title = observability.sanitize_text(title, max_len=200)
    clean_message = observability.sanitize_text(message, max_len=1000)
    clean_context = observability.sanitize(context or {})
    severity = severity if severity in ("media", "alta", "critica") else "alta"
    should_notify = severity in ("alta", "critica") if notify is None else notify
    key = _fingerprint(dedup_key or f"{kind}:{_normalize_key(clean_title)}")
    existing = db.query_one(
        "SELECT * FROM system_alerts WHERE dedup_key = ?", (key,))
    if existing is None:
        alert_id = db.execute(
            "INSERT INTO system_alerts (dedup_key, kind, severity, title,"
            " message, context, status, occurrences, notify, email_status,"
            " first_seen_at, last_seen_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', 1, ?, ?, ?, ?, ?, ?)",
            (key, kind, severity, clean_title, clean_message,
             json.dumps(clean_context, ensure_ascii=False),
             1 if should_notify else 0,
             "pending" if should_notify else "not_required",
             stamp, stamp, stamp, stamp))
        row = db.query_one("SELECT * FROM system_alerts WHERE id = ?",
                           (alert_id,))
        return {**_row_dict(row), "deduplicated": False}
    # Recorrência da mesma causa: agrega, reabre se resolvido e só
    # renotifica se o último envio já passou do cooldown.
    sent_at = _parse(existing["email_sent_at"])
    within_cooldown = bool(
        sent_at and moment - sent_at < timedelta(seconds=COOLDOWN_SECONDS))
    if not should_notify:
        email_status = "not_required"
    elif existing["email_status"] == "sent" and within_cooldown:
        email_status = "sent"
    elif existing["email_status"] in ("failed", "not_configured"):
        email_status = existing["email_status"]  # retry após cooldown
    else:
        email_status = "pending"
    db.execute(
        "UPDATE system_alerts SET kind = ?, severity = ?, title = ?,"
        " message = ?, context = ?, status = 'active',"
        " occurrences = occurrences + 1, notify = ?, email_status = ?,"
        " last_seen_at = ?, resolved_at = NULL, updated_at = ?"
        " WHERE id = ?",
        (kind, severity, clean_title, clean_message,
         json.dumps(clean_context, ensure_ascii=False),
         1 if should_notify else 0, email_status, stamp, stamp,
         existing["id"]))
    row = db.query_one("SELECT * FROM system_alerts WHERE id = ?",
                       (existing["id"],))
    return {**_row_dict(row),
            "deduplicated": email_status == "sent" and within_cooldown}


def record_job_failure(job_id: int, kind: str, error: str = "") -> dict | None:
    """Falha de job = evento crítico registrado (deduplicado por causa).

    Nunca levanta: registrar alerta não pode derrubar quem encerra o job.
    """
    try:
        clean_error = observability.sanitize_text(error, max_len=500)
        return record_alert(
            "job_failed",
            f"Job falhando: {kind}",
            clean_error or "Job encerrado com status failed.",
            severity="alta",
            context={"job_id": job_id, "job_kind": kind},
            dedup_key=f"job_failed:{kind}:{_normalize_key(clean_error)}")
    except Exception:
        return None


def _email_bodies(settings: Settings, alert: dict) -> tuple[str, str, str]:
    subject = observability.sanitize_text(
        f"[Pandora Astra alerta {alert['severity']}] {alert['title']}",
        max_len=180)
    context_lines = "\n".join(
        f"- {key}: {value}" for key, value in
        sorted((alert.get("context") or {}).items()))
    plain = (
        "Alerta crítico do Pandora Astra.\n\n"
        f"Tipo: {alert['kind']}\nSeveridade: {alert['severity']}\n"
        f"Título: {alert['title']}\nDetalhe: {alert['message']}\n"
        f"Ocorrências: {alert['occurrences']}\n"
        f"Primeira vez: {alert['first_seen_at']}\n"
        f"Última vez: {alert['last_seen_at']}\n"
        + (f"Contexto:\n{context_lines}\n" if context_lines else "")
        + f"\nPainel Admin: {settings.public_base_url}/admin\n"
        "Este e-mail não contém segredos nem dados de usuários.\n")
    esc = _html.escape
    html = (
        "<div style=\"font-family:Arial,sans-serif;max-width:640px;"
        "margin:auto\"><h2>Pandora Astra — alerta "
        f"{esc(alert['severity'])}</h2>"
        f"<p><strong>{esc(alert['title'])}</strong></p>"
        f"<p>{esc(alert['message'])}</p>"
        f"<p>Tipo: {esc(alert['kind'])} · Ocorrências: "
        f"{alert['occurrences']}<br>Primeira vez: "
        f"{esc(alert['first_seen_at'])} · Última vez: "
        f"{esc(alert['last_seen_at'])}</p>"
        + (f"<pre>{esc(context_lines)}</pre>" if context_lines else "")
        + f"<p><a href=\"{esc(settings.public_base_url)}/admin\">"
        "Abrir Painel Admin</a></p>"
        "<p style=\"color:#666;font-size:12px\">Sem segredos nem dados "
        "de usuários neste e-mail.</p></div>")
    return subject, plain, html


def dispatch_pending(settings: Settings, *, sender=None,
                     now: datetime | None = None,
                     cooldown_seconds: int = COOLDOWN_SECONDS) -> dict:
    """Envia os alertas pendentes para usaesuporte@gmail.com.

    ``sender`` é injetável nos testes; em produção é o ``send_email``
    Azure existente. Falha/não-configurado ficam registrados e só são
    tentados de novo após o cooldown (sem flood de tentativas).
    """
    ensure_schema()
    moment = _now(now)
    send = sender or send_email
    rows = db.query_all(
        "SELECT * FROM system_alerts WHERE status = 'active' AND notify = 1"
        " AND email_status IN ('pending', 'failed', 'not_configured')"
        " ORDER BY id ASC LIMIT 50")
    result = {"checked": len(rows), "sent": 0, "failed": 0,
              "not_configured": 0, "skipped_cooldown": 0,
              "recipient": ALERT_RECIPIENT,
              "email_configured": bool(settings.azure_email_endpoint
                                       and settings.azure_email_sender)}
    for row in rows:
        alert = _row_dict(row)
        last_attempt = _parse(alert.get("email_last_attempt_at"))
        if (alert["email_status"] in ("failed", "not_configured")
                and last_attempt
                and moment - last_attempt < timedelta(
                    seconds=cooldown_seconds)):
            result["skipped_cooldown"] += 1
            continue
        subject, plain, html = _email_bodies(settings, alert)
        try:
            send(settings, ALERT_RECIPIENT, subject, plain, html)
            status = "sent"
        except EmailNotConfigured:
            status = "not_configured"
        except Exception:  # EmailError/rede/provedor: honesto, sem detalhe
            status = "failed"
        stamp = _iso(moment)
        db.execute(
            "UPDATE system_alerts SET email_status = ?,"
            " email_attempts = email_attempts + 1,"
            " email_last_attempt_at = ?,"
            " email_sent_at = CASE WHEN ? = 'sent' THEN ?"
            " ELSE email_sent_at END, updated_at = ? WHERE id = ?",
            (status, stamp, status, stamp, stamp, alert["id"]))
        result[status] += 1
    return result


def evaluate_and_notify(settings: Settings, *,
                        resources: dict | None = None,
                        snapshot: dict | None = None,
                        sender=None,
                        now: datetime | None = None) -> dict:
    """Avalia os sinais críticos reais, registra e despacha e-mails.

    Sinais: alertas de observabilidade (taxa 5xx/p95/erros recentes),
    mesmo erro repetido, jobs falhando na última hora, disco baixo,
    VRAM da GPU no teto e RAM livre crítica.
    """
    ensure_schema()
    moment = _now(now)
    snap = snapshot if snapshot is not None else \
        observability.observability_snapshot(error_limit=100)
    res = resources if resources is not None else \
        governor.measure(settings.data_dir)
    recorded: list[dict] = []

    evaluation = observability.evaluate_alerts(snap)
    for item in evaluation["alerts"]:
        severity = "critica" if item["id"] == "error_rate_5xx" else "media"
        recorded.append(record_alert(
            item["id"], f"Observabilidade: {item['id']}", item["message"],
            severity=severity,
            context={"value": item.get("value"),
                     "threshold": item.get("threshold"),
                     "requests_total": evaluation["requests_total"],
                     "errors_5xx": evaluation["errors_5xx"]},
            dedup_key=f"observability:{item['id']}", now=moment))

    repeated = Counter(
        (error.get("error_type") or "erro", error.get("route") or "-")
        for error in snap.get("recent_errors") or [])
    for (error_type, route), count in repeated.most_common():
        if count < REPEATED_ERROR_MIN:
            continue
        recorded.append(record_alert(
            "repeated_error", f"Erro repetido: {error_type} em {route}",
            f"{count} ocorrências recentes do mesmo erro.",
            severity="alta",
            context={"error_type": error_type, "route": route,
                     "count": count},
            dedup_key=f"repeated_error:{error_type}:{route}", now=moment))

    since = _iso(moment - timedelta(seconds=FAILED_JOBS_WINDOW_SECONDS))
    failed = db.query_all(
        "SELECT kind, COUNT(*) AS n FROM jobs WHERE status = 'failed'"
        " AND updated_at >= ? GROUP BY kind ORDER BY n DESC", (since,))
    failed_total = sum(int(row["n"]) for row in failed)
    for row in failed:
        if int(row["n"]) < FAILED_JOBS_MIN:
            continue
        recorded.append(record_alert(
            "job_failures_repeated",
            f"Jobs falhando repetidamente: {row['kind']}",
            f"{row['n']} jobs {row['kind']} falharam na última hora "
            f"({failed_total} no total).",
            severity="critica",
            context={"job_kind": row["kind"], "failed_last_hour": int(row["n"]),
                     "failed_total_last_hour": failed_total},
            dedup_key=f"job_failures_repeated:{row['kind']}", now=moment))

    disk = res.get("disk") or {}
    disk_total = int(disk.get("total_bytes") or 0)
    disk_free = int(disk.get("free_bytes") or 0)
    disk_ratio = (disk_free / disk_total) if disk_total else None
    if disk_total and (disk_ratio < DISK_FREE_RATIO_MIN
                       or disk_free < DISK_FREE_BYTES_MIN):
        recorded.append(record_alert(
            "disk_low", "Disco com pouco espaço livre",
            f"{disk_free} bytes livres de {disk_total} "
            f"({disk_ratio:.1%}).",
            severity="critica",
            context={"disk_free_bytes": disk_free,
                     "disk_total_bytes": disk_total,
                     "disk_free_ratio": round(disk_ratio, 4)},
            dedup_key="disk_low", now=moment))

    gpu = res.get("gpu")
    if gpu and int(gpu.get("vram_total_mb") or 0) > 0:
        vram_ratio = int(gpu.get("vram_used_mb") or 0) / int(
            gpu["vram_total_mb"])
        if vram_ratio >= GPU_VRAM_RATIO_MAX:
            recorded.append(record_alert(
                "gpu_vram_high", "GPU com VRAM no teto",
                f"{gpu.get('name', 'GPU')}: {gpu.get('vram_used_mb')}/"
                f"{gpu['vram_total_mb']} MiB ({vram_ratio:.0%}), "
                f"uso {gpu.get('util_percent')}%.",
                severity="alta",
                context={"gpu_name": gpu.get("name"),
                         "vram_used_mb": gpu.get("vram_used_mb"),
                         "vram_total_mb": gpu.get("vram_total_mb"),
                         "vram_ratio": round(vram_ratio, 4),
                         "util_percent": gpu.get("util_percent")},
                dedup_key="gpu_vram_high", now=moment))

    ram_ratio = res.get("ram_free_ratio")
    if isinstance(ram_ratio, (int, float)) and ram_ratio < RAM_FREE_RATIO_MIN:
        recorded.append(record_alert(
            "memory_pressure", "RAM livre crítica",
            f"RAM livre em {ram_ratio:.1%} (pressão {res.get('pressure')}).",
            severity="alta",
            context={"ram_free_bytes": res.get("ram_free_bytes"),
                     "ram_total_bytes": res.get("ram_total_bytes"),
                     "ram_free_ratio": ram_ratio,
                     "pressure": res.get("pressure")},
            dedup_key="memory_pressure", now=moment))

    dispatch = dispatch_pending(settings, sender=sender, now=moment)
    return {
        "checked_at": _iso(moment),
        "recipient": ALERT_RECIPIENT,
        "email_configured": dispatch["email_configured"],
        "healthy": not recorded,
        "recorded": recorded,
        "recorded_count": len(recorded),
        "failed_jobs_last_hour": failed_total,
        "dispatch": dispatch,
        "thresholds": {
            "repeated_error_min": REPEATED_ERROR_MIN,
            "failed_jobs_min_per_kind_last_hour": FAILED_JOBS_MIN,
            "disk_free_ratio_min": DISK_FREE_RATIO_MIN,
            "disk_free_bytes_min": DISK_FREE_BYTES_MIN,
            "gpu_vram_ratio_max": GPU_VRAM_RATIO_MAX,
            "ram_free_ratio_min": RAM_FREE_RATIO_MIN,
            "email_cooldown_seconds": COOLDOWN_SECONDS,
        },
    }


def list_alerts(limit: int = 50, status: str = "") -> list[dict]:
    ensure_schema()
    rows = db.query_all(
        "SELECT * FROM system_alerts WHERE (? = '' OR status = ?)"
        " ORDER BY last_seen_at DESC, id DESC LIMIT ?",
        (status, status, min(max(int(limit), 1), 200)))
    return [_row_dict(row) for row in rows]


def summary() -> dict:
    ensure_schema()
    by_status = {row["status"]: int(row["n"]) for row in db.query_all(
        "SELECT status, COUNT(*) AS n FROM system_alerts GROUP BY status")}
    by_email = {row["email_status"]: int(row["n"]) for row in db.query_all(
        "SELECT email_status, COUNT(*) AS n FROM system_alerts"
        " GROUP BY email_status")}
    by_severity = {row["severity"]: int(row["n"]) for row in db.query_all(
        "SELECT severity, COUNT(*) AS n FROM system_alerts"
        " WHERE status = 'active' GROUP BY severity")}
    return {
        "recipient": ALERT_RECIPIENT,
        "active": by_status.get("active", 0),
        "resolved": by_status.get("resolved", 0),
        "by_status": by_status,
        "by_email_status": by_email,
        "active_by_severity": by_severity,
        "recent": list_alerts(limit=10),
        "note": ("E-mail só para severidade alta/crítica, deduplicado por "
                 "causa com cooldown de 1h; status sent/failed/"
                 "not_configured é o resultado real da rota Azure Email."),
    }


def resolve_alert(alert_id: int, now: datetime | None = None) -> dict | None:
    ensure_schema()
    stamp = _iso(_now(now))
    changed = db.execute_count(
        "UPDATE system_alerts SET status = 'resolved', resolved_at = ?,"
        " updated_at = ? WHERE id = ?", (stamp, stamp, alert_id))
    if not changed:
        return None
    row = db.query_one("SELECT * FROM system_alerts WHERE id = ?",
                       (alert_id,))
    return _row_dict(row)
