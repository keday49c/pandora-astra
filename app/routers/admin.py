"""Painel administrativo completo do Pandora Astra (somente OWNER).

Todos os números vêm do banco real. Ações destrutivas/administrativas são
registradas em admin_audit. Nenhum segredo é devolvido pelas rotas.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone

import html as _html
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings
from ..security import create_password_reset_token, delete_user_sessions, now_iso
from ..services import billing as billing_service
from ..services import alerts as alerts_service
from ..services import governor, observability
from ..services.quotas import (COST_NOTE, ai_used_today, cost_block,
                               storage_used_bytes, token_totals)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
SUPPORT_EMAIL = "usaesuporte@gmail.com"
ACTIVE = ("active", "trialing", "authorized", "approved", "paid")

def owner(request: Request):
    user = current_user(request)
    if user["role"] != "OWNER":
        raise HTTPException(status_code=403, detail="Somente o proprietário.")
    billing_service.ensure_tables()
    return user


def audit(admin_id: int, action: str, target_type: str, target_id, detail: dict):
    db.execute(
        "INSERT INTO admin_audit (admin_user_id, action, target_type, target_id, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (admin_id, action, target_type, str(target_id),
         json.dumps(detail, ensure_ascii=False), now_iso()),
    )


def rows(sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in db.query_all(sql, params)]


def one(sql: str, params: tuple = ()) -> dict:
    row = db.query_one(sql, params)
    return dict(row) if row else {}


def maintenance() -> dict:
    row = db.query_one("SELECT value FROM app_state WHERE key='maintenance_mode'")
    try:
        data = json.loads(row["value"]) if row else {}
    except Exception:
        data = {}
    return {"enabled": bool(data.get("enabled")),
            "message": data.get("message") or "Estamos em manutenção programada.",
            "updated_at": data.get("updated_at")}


def _usage_by(sql_group: str) -> list[dict]:
    return rows(
        "SELECT " + sql_group + " AS label, COUNT(*) AS entries,"
        " COALESCE(SUM(quantity),0) AS quantity,"
        " COALESCE(SUM(CASE WHEN substr(created_at,1,10)=date('now') THEN quantity ELSE 0 END),0) AS today"
        " FROM usage_ledger GROUP BY label ORDER BY quantity DESC LIMIT 100"
    )


def _token_summary() -> dict:
    total_in = total_out = total = today = responses = without = 0
    for row in db.query_all(
            "SELECT metadata, created_at FROM usage_ledger WHERE kind='ai_usage'"):
        try:
            meta = json.loads(row["metadata"] or "{}")
        except Exception:
            continue
        usage = meta.get("usage") if isinstance(meta, dict) else None
        if not isinstance(usage, dict):
            without += 1
            continue
        responses += 1
        total_in += int(usage.get("input_tokens") or 0)
        total_out += int(usage.get("output_tokens") or 0)
        value = int(usage.get("total_tokens") or 0)
        total += value
        if row["created_at"][:10] == datetime.now(timezone.utc).date().isoformat():
            today += value
    return {"input_tokens": total_in, "output_tokens": total_out,
            "total_tokens": total, "total_tokens_today": today,
            "responses_with_usage": responses,
            "responses_without_usage": without,
            "cost": cost_block(),
            "cost_note": COST_NOTE}


def _sanitized_errors(error_rows: list[dict]) -> list[dict]:
    for row in error_rows:
        if row.get("error"):
            row["error"] = observability.sanitize_text(
                row["error"], max_len=500)
    return error_rows


def _observability_summary(error_limit: int = 20) -> dict:
    snapshot = observability.observability_snapshot(error_limit)
    evaluation = observability.evaluate_alerts(snapshot)
    counters = snapshot["counters"]
    latencies = sorted(
        ({"series": key, **stats}
         for key, stats in snapshot["latencies"].items()),
        key=lambda item: item.get("p95_ms") or 0, reverse=True)
    return {
        "started_at": snapshot["started_at"],
        "uptime_seconds": snapshot["uptime_seconds"],
        "requests_total": evaluation["requests_total"],
        "errors_5xx": evaluation["errors_5xx"],
        "error_rate_5xx_percent": round(
            100.0 * evaluation["errors_5xx"] / evaluation["requests_total"],
            2) if evaluation["requests_total"] else 0.0,
        "counters": counters,
        "latencies_top_p95": latencies[:10],
        "recent_errors": snapshot["recent_errors"],
        "evaluation": evaluation,
        "note": snapshot["note"],
    }


def _health_detailed(request: Request) -> dict:
    """Health detalhado (OWNER): banco, disco, filas, governor, e-mail,
    IA, billing, manutenção e alertas — só fatos, nenhum segredo."""
    settings = get_settings(request)
    from ..main import VERSION
    checks: dict[str, bool] = {}
    try:
        checks["database"] = bool(db.query_one("SELECT 1 ok"))
    except Exception:
        checks["database"] = False
    resources = governor.measure(settings.data_dir)
    disk = resources["disk"]
    checks["storage_writable_space"] = disk["free_bytes"] > 0
    checks["disk_above_alert_threshold"] = not (
        disk["total_bytes"] and (
            disk["free_bytes"] / disk["total_bytes"]
            < alerts_service.DISK_FREE_RATIO_MIN
            or disk["free_bytes"] < alerts_service.DISK_FREE_BYTES_MIN))
    jobs_by_status = {row["label"]: row["value"] for row in rows(
        "SELECT status label, COUNT(*) value FROM jobs GROUP BY status")}
    failed_last_hour = one(
        "SELECT COUNT(*) c FROM jobs WHERE status='failed'"
        " AND updated_at >= datetime('now', '-1 hour')")["c"]
    email_configured = bool(settings.azure_email_endpoint
                            and settings.azure_email_sender)
    return {
        "status": "ok" if checks["database"] else "degraded",
        "version": VERSION,
        "generated_at": now_iso(),
        "checks": checks,
        "maintenance": maintenance(),
        "resources": resources,
        "jobs_by_status": jobs_by_status,
        "failed_jobs_last_hour": failed_last_hour,
        "observability": _observability_summary(),
        "alerts": alerts_service.summary(),
        "email": {
            "configured": email_configured,
            "status": "configured" if email_configured
            else "not_configured",
            "alert_recipient": alerts_service.ALERT_RECIPIENT,
            "route": "Azure Communication Email (identidade gerenciada)",
        },
        "provider": {
            "configured": settings.ai_configured,
            "deployment": settings.azure_deployment or None,
            "auth_mode": "api_key" if settings.azure_api_key else
            "managed_identity" if settings.azure_use_managed_identity
            else None,
        },
        "billing": billing_service.billing_status(settings),
        "cost": cost_block(),
    }


@router.get("/health/detailed")
def health_detailed(request: Request):
    owner(request)
    return _health_detailed(request)


@router.get("/alerts")
def list_alerts(request: Request, status: str = "", limit: int = 50):
    owner(request)
    return {"alerts": alerts_service.list_alerts(limit=limit, status=status),
            "summary": alerts_service.summary()}


@router.post("/alerts/check")
def check_alerts(request: Request):
    """Avalia sinais críticos agora, registra e despacha e-mail
    deduplicado para usaesuporte@gmail.com (status honesto)."""
    admin = owner(request)
    result = alerts_service.evaluate_and_notify(get_settings(request))
    audit(admin["id"], "alerts_check", "system", "alerts", {
        "recorded_count": result["recorded_count"],
        "dispatch": {k: result["dispatch"][k] for k in
                     ("sent", "failed", "not_configured",
                      "skipped_cooldown")},
    })
    return result


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: int, request: Request):
    admin = owner(request)
    alert = alerts_service.resolve_alert(alert_id)
    if alert is None:
        raise HTTPException(404, "Alerta não encontrado.")
    audit(admin["id"], "alert_resolve", "system_alert", alert_id,
          {"kind": alert["kind"]})
    return {"ok": True, "alert": alert}


@router.get("/backup/status")
def backup_status(request: Request):
    """Estado do backup criptografado (OWNER): configurado ou não e
    último arquivo no destino local, sem expor chave nem caminho
    completo. Restore é CLI testado (services/backup.py)."""
    owner(request)
    settings = get_settings(request)
    dest = os.environ.get("PANDORA_BACKUP_DIR", "").strip() or str(
        settings.data_dir.parent / "backups-agendados")
    files = []
    if dest:
        from pathlib import Path as _Path
        folder = _Path(dest)
        if folder.is_dir():
            entries = sorted(
                (p for p in folder.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime, reverse=True)
            files = [{
                "name": p.name, "size_bytes": p.stat().st_size,
                "modified_at": datetime.fromtimestamp(
                    p.stat().st_mtime, tz=timezone.utc).isoformat(),
            } for p in entries[:5]]
    return {
        "key_configured": bool(os.environ.get("PANDORA_BACKUP_KEY")),
        "destination_configured": True,
        "destination_kind": ("s3" if os.environ.get(
            "PANDORA_BACKUP_S3_BUCKET") else "vm_local"),
        "destination_label": "F:\\PandoraAstra\\backups-agendados (VM)",
        "schedule": "diário às 03:00 (tarefa PandoraAstraBackup)",
        "retention": int(os.environ.get("PANDORA_BACKUP_RETENTION", "14")),
        "recent_backups": files,
        "restore": "CLI: python -m app.services.backup restore "
                   "(restore testado em ambiente isolado)",
    }


@router.get("/overview")
def overview(request: Request):
    owner(request)
    settings = get_settings(request)
    return {
        "generated_at": now_iso(),
        "support_email": SUPPORT_EMAIL,
        "maintenance": maintenance(),
        "counts": {
            "users": one("SELECT COUNT(*) c FROM users")["c"],
            "blocked_users": one("SELECT COUNT(*) c FROM users WHERE blocked=1")["c"],
            "projects": one("SELECT COUNT(*) c FROM projects")["c"],
            "conversations": one("SELECT COUNT(*) c FROM conversations")["c"],
            "messages": one("SELECT COUNT(*) c FROM messages")["c"],
            "jobs": one("SELECT COUNT(*) c FROM jobs")["c"],
            "failed_jobs": one("SELECT COUNT(*) c FROM jobs WHERE status='failed'")["c"],
            "active_subscriptions": one(
                "SELECT COUNT(*) c FROM subscriptions WHERE status IN (?,?,?,?,?)", ACTIVE)["c"],
            "support_new": one(
                "SELECT COUNT(*) c FROM support_messages WHERE status='new'")["c"],
            "pending_webhooks": one(
                "SELECT COUNT(*) c FROM billing_events WHERE status='pending_reconciliation'")["c"],
        },
        "users_by_plan": rows(
            "SELECT plan_id label, COUNT(*) value FROM users GROUP BY plan_id ORDER BY value DESC"),
        "subscriptions_by_status": rows(
            "SELECT provider || ' · ' || status label, COUNT(*) value FROM subscriptions"
            " GROUP BY provider,status ORDER BY value DESC"),
        "jobs_by_status": rows(
            "SELECT status label, COUNT(*) value FROM jobs GROUP BY status ORDER BY value DESC"),
        "usage_by_service": _usage_by("kind"),
        "tokens": _token_summary(),
        "resources": governor.measure(settings.data_dir),
        "observability": _observability_summary(),
        "alerts": alerts_service.summary(),
        "billing": billing_service.billing_status(settings),
        "recent_errors": _sanitized_errors(rows(
            "SELECT id,kind,status,error,updated_at FROM jobs WHERE status='failed'"
            " ORDER BY id DESC LIMIT 10")),
        "recent_webhooks": rows(
            "SELECT id,provider,event_id,event_type,signature_valid,status,created_at,processed_at"
            " FROM billing_events ORDER BY id DESC LIMIT 10"),
        "recent_audit": rows(
            "SELECT * FROM admin_audit ORDER BY id DESC LIMIT 10"),
    }


@router.get("/users")
def list_users(request: Request, q: str = "", plan_id: str = "", status: str = ""):
    owner(request)
    where, params = ["1=1"], []
    if q.strip():
        where.append("(lower(u.name) LIKE ? OR lower(u.email) LIKE ?)")
        needle = f"%{q.strip().lower()}%"
        params += [needle, needle]
    if plan_id:
        where.append("u.plan_id=?"); params.append(plan_id)
    if status == "blocked":
        where.append("u.blocked=1")
    elif status == "active":
        where.append("u.blocked=0")
    users = rows(
        "SELECT u.id,u.name,u.email,u.role,u.plan_id,u.blocked,u.blocked_reason,"
        "u.terms_accepted_at,u.terms_version,u.created_at,"
        "(SELECT COUNT(*) FROM projects p WHERE p.owner_id=u.id) projects,"
        "(SELECT COUNT(*) FROM conversations c WHERE c.owner_id=u.id) conversations,"
        "(SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires_at>?) sessions "
        "FROM users u WHERE " + " AND ".join(where) + " ORDER BY u.id DESC LIMIT 500",
        tuple([now_iso()] + params),
    )
    plans = {r["id"]: dict(r) for r in db.query_all("SELECT * FROM plans")}
    from ..services.quotas import effective_plan_id
    for user in users:
        user["effective_plan_id"] = effective_plan_id(user)
        user["entitlement"] = ("owner_business" if user["role"] == "OWNER"
                               else "plan")
        user["ai_messages_today"] = ai_used_today(user["id"])
        user["ai_daily_limit"] = plans.get(user["effective_plan_id"], {}).get("daily_ai_messages")
        user["storage_used_bytes"] = storage_used_bytes(user["id"])
        user["storage_limit_bytes"] = plans.get(user["effective_plan_id"], {}).get("storage_bytes")
        user["tokens"] = token_totals(user["id"])
        user["subscriptions"] = rows(
            "SELECT provider,external_id,plan_id,status,current_period_end,updated_at"
            " FROM subscriptions WHERE user_id=? ORDER BY id DESC", (user["id"],))
    return {"users": users, "plans": list(plans.values())}


class UserPatch(BaseModel):
    blocked: bool | None = None
    plan_id: str | None = None
    reason: str = Field(default="", max_length=500)


@router.patch("/users/{user_id}")
def patch_user(user_id: int, payload: UserPatch, request: Request):
    admin = owner(request)
    target = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not target:
        raise HTTPException(404, "Usuário não encontrado.")
    changes = {}
    if payload.blocked is not None:
        if user_id == admin["id"] and payload.blocked:
            raise HTTPException(422, "Você não pode bloquear a própria conta proprietária.")
        if target["role"] == "OWNER" and payload.blocked:
            raise HTTPException(422, "Conta proprietária não pode ser bloqueada.")
        db.execute("UPDATE users SET blocked=?, blocked_reason=? WHERE id=?",
                   (1 if payload.blocked else 0,
                    payload.reason if payload.blocked else "", user_id))
        if payload.blocked:
            delete_user_sessions(user_id)
        changes["blocked"] = payload.blocked
    if payload.plan_id is not None:
        plan = db.query_one("SELECT * FROM plans WHERE id=?", (payload.plan_id,))
        if not plan:
            raise HTTPException(422, "Plano inválido.")
        old = target["plan_id"]
        db.execute("UPDATE users SET plan_id=? WHERE id=?", (payload.plan_id, user_id))
        # Registro manual explícito: sobrevive ao restart e nunca finge pagamento.
        status = "active" if payload.plan_id != "free" else "canceled"
        db.execute(
            "INSERT INTO subscriptions (user_id,provider,external_id,plan_id,status,current_period_end,created_at,updated_at)"
            " VALUES (?,'admin',?,?,?,?,?,?)"
            " ON CONFLICT(provider,external_id) DO UPDATE SET user_id=excluded.user_id,"
            " plan_id=excluded.plan_id,status=excluded.status,updated_at=excluded.updated_at",
            (user_id, f"manual:{user_id}", payload.plan_id, status, None, now_iso(), now_iso()))
        changes["plan_id"] = {"from": old, "to": payload.plan_id, "manual_override": True}
    if not changes:
        raise HTTPException(422, "Nenhuma alteração informada.")
    audit(admin["id"], "user_update", "user", user_id,
          {"changes": changes, "reason": payload.reason})
    return {"ok": True, "user": one(
        "SELECT id,name,email,role,plan_id,blocked,blocked_reason,created_at FROM users WHERE id=?",
        (user_id,))}


@router.post("/users/{user_id}/reset-link")
def reset_link(user_id: int, request: Request):
    admin = owner(request)
    target = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not target:
        raise HTTPException(404, "Usuário não encontrado.")
    token = create_password_reset_token(user_id)
    audit(admin["id"], "password_reset_link_created", "user", user_id,
          {"expires_minutes": 60})
    settings = get_settings(request)
    return {"reset_url": f"{settings.public_base_url}/redefinir-senha?token={token}",
            "expires_minutes": 60,
            "warning": "Link pessoal de uso único. Envie somente ao titular da conta."}


@router.get("/billing")
def billing(request: Request):
    owner(request)
    return {
        "subscriptions": rows(
            "SELECT s.*,u.name user_name,u.email user_email FROM subscriptions s"
            " JOIN users u ON u.id=s.user_id ORDER BY s.id DESC LIMIT 500"),
        "events": rows(
            "SELECT id,provider,event_id,event_type,signature_valid,status,detail,created_at,processed_at"
            " FROM billing_events ORDER BY id DESC LIMIT 200"),
        "intents": rows(
            "SELECT i.*,u.name user_name,u.email user_email FROM billing_intents i"
            " LEFT JOIN users u ON u.id=i.user_id ORDER BY i.id DESC LIMIT 200"),
        "status": billing_service.billing_status(get_settings(request)),
    }


@router.post("/billing/reconcile-pending")
async def reconcile_pending(request: Request):
    admin = owner(request)
    settings = get_settings(request)
    events = rows(
        "SELECT * FROM billing_events WHERE status='pending_reconciliation'"
        " ORDER BY id ASC LIMIT 100")
    results = []
    for event in events:
        try:
            payload = json.loads(event["payload"] or "{}")
        except Exception:
            payload = {}
        if event["provider"] == "stripe":
            result = await billing_service.confirm_stripe_event(settings, payload)
        elif event["provider"] == "mercadopago":
            result = await billing_service.confirm_mercadopago_event(settings, payload)
        else:
            result = {"confirmed": False, "reason": "provedor desconhecido"}
        status = "confirmed" if result.get("confirmed") else "pending_reconciliation"
        billing_service.mark_event(event["id"], status,
                                   json.dumps(result, ensure_ascii=False))
        results.append({"event_id": event["event_id"], "provider": event["provider"],
                        "confirmed": bool(result.get("confirmed")), "result": result})
    audit(admin["id"], "billing_reconcile_pending", "billing", "pending",
          {"checked": len(results),
           "confirmed": sum(1 for r in results if r["confirmed"])})
    return {"checked": len(results),
            "confirmed": sum(1 for r in results if r["confirmed"]),
            "still_pending": sum(1 for r in results if not r["confirmed"]),
            "results": results,
            "note": "Sem chave própria do provedor no servidor, a confirmação continua pela reconciliação externa a cada 15 minutos."}


@router.get("/usage")
def usage(request: Request):
    owner(request)
    return {
        "tokens": _token_summary(),
        "cost": cost_block(),
        "by_service": _usage_by("kind"),
        "by_plan": rows(
            "SELECT u.plan_id label, COUNT(*) entries, COALESCE(SUM(l.quantity),0) quantity,"
            " COALESCE(SUM(CASE WHEN substr(l.created_at,1,10)=date('now') THEN l.quantity ELSE 0 END),0) today"
            " FROM usage_ledger l JOIN users u ON u.id=l.user_id"
            " GROUP BY u.plan_id ORDER BY quantity DESC"),
        "by_user": rows(
            "SELECT u.id user_id,u.name,u.email,u.plan_id,COUNT(*) entries,"
            " COALESCE(SUM(l.quantity),0) quantity,"
            " COALESCE(SUM(CASE WHEN substr(l.created_at,1,10)=date('now') THEN l.quantity ELSE 0 END),0) today"
            " FROM usage_ledger l JOIN users u ON u.id=l.user_id"
            " GROUP BY u.id ORDER BY quantity DESC LIMIT 100"),
        "ledger": rows(
            "SELECT l.id,l.user_id,u.name user_name,u.email user_email,u.plan_id,"
            "l.kind,l.quantity,l.metadata,l.created_at FROM usage_ledger l"
            " JOIN users u ON u.id=l.user_id ORDER BY l.id DESC LIMIT 200"),
    }


@router.get("/message-feedback")
def message_feedback(request: Request, rating: str = "", limit: int = 100):
    """Qualidade das respostas: gostei/não gostei dos usuários (OWNER).

    Totais reais do banco + votos recentes com trecho da resposta e
    motivo opcional — base para melhorar prompts/modos, sem inventar
    métrica. ``rating=like|dislike`` filtra a lista."""
    owner(request)
    if rating not in ("", "like", "dislike"):
        raise HTTPException(422, "rating deve ser like ou dislike.")
    limit = max(1, min(limit, 500))
    totals = one(
        "SELECT COUNT(*) total,"
        " COALESCE(SUM(rating='like'),0) likes,"
        " COALESCE(SUM(rating='dislike'),0) dislikes,"
        " COALESCE(SUM(substr(created_at,1,10)=date('now')),0) today"
        " FROM message_feedback")
    total = int(totals.get("total") or 0)
    likes = int(totals.get("likes") or 0)
    items = rows(
        "SELECT f.id,f.rating,f.reason,f.created_at,f.updated_at,"
        " f.message_id,f.conversation_id,c.title conversation_title,"
        " u.id user_id,u.name user_name,u.email user_email,u.plan_id,"
        " substr(m.content,1,400) message_excerpt,m.mode"
        " FROM message_feedback f"
        " JOIN messages m ON m.id=f.message_id"
        " JOIN conversations c ON c.id=f.conversation_id"
        " JOIN users u ON u.id=f.user_id"
        " WHERE (?='' OR f.rating=?)"
        " ORDER BY f.updated_at DESC, f.id DESC LIMIT ?",
        (rating, rating, limit))
    return {
        "totals": {**totals,
                   "like_rate": (likes / total) if total else None},
        "by_mode": rows(
            "SELECT COALESCE(m.mode,'') mode,COUNT(*) total,"
            " COALESCE(SUM(f.rating='like'),0) likes,"
            " COALESCE(SUM(f.rating='dislike'),0) dislikes"
            " FROM message_feedback f JOIN messages m ON m.id=f.message_id"
            " GROUP BY COALESCE(m.mode,'') ORDER BY total DESC"),
        "items": items,
    }


@router.get("/operations")
def operations(request: Request, q: str = "", status: str = ""):
    owner(request)
    needle = f"%{q.strip().lower()}%"
    projects = rows(
        "SELECT p.id,p.name,p.description,p.kind,p.generation_source,p.owner_id,"
        "u.name owner_name,u.email owner_email,p.created_at,p.updated_at,"
        "(SELECT COUNT(*) FROM project_files f WHERE f.project_id=p.id) files,"
        "(SELECT COALESCE(SUM(size_bytes),0) FROM project_files f WHERE f.project_id=p.id) bytes"
        " FROM projects p JOIN users u ON u.id=p.owner_id"
        " WHERE (?='' OR lower(p.name) LIKE ? OR lower(u.email) LIKE ?)"
        " ORDER BY p.updated_at DESC LIMIT 200", (q.strip(), needle, needle))
    conversations = rows(
        "SELECT c.id,c.title,c.mode,c.archived,c.owner_id,u.name owner_name,"
        "u.email owner_email,c.project_id,c.created_at,c.updated_at,"
        "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) messages"
        " FROM conversations c JOIN users u ON u.id=c.owner_id"
        " WHERE (?='' OR lower(c.title) LIKE ? OR lower(u.email) LIKE ?)"
        " ORDER BY c.updated_at DESC LIMIT 200", (q.strip(), needle, needle))
    jobs = rows(
        "SELECT j.*,u.name owner_name,u.email owner_email FROM jobs j"
        " JOIN users u ON u.id=j.user_id"
        " WHERE (?='' OR j.status=?) AND (?='' OR lower(j.kind) LIKE ? OR lower(u.email) LIKE ?)"
        " ORDER BY j.id DESC LIMIT 300",
        (status, status, q.strip(), needle, needle))
    for job in jobs:
        job.pop("payload", None)  # pode conter prompt do usuário; admin não precisa
    return {"projects": projects, "conversations": conversations, "jobs": jobs}


@router.post("/jobs/{job_id}/refund-quota")
def refund_job(job_id: int, request: Request):
    admin = owner(request)
    job = db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        raise HTTPException(404, "Job não encontrado.")
    if job["status"] != "failed":
        raise HTTPException(422, "Só job com falha pode receber reembolso manual de cota.")
    kind_map = {"builder": "builder_generation", "builder_generation": "builder_generation",
                "automation": "automation_run", "automation_run": "automation_run"}
    base_kind = kind_map.get(job["kind"])
    if not base_kind:
        # Builder grava kinds variados; payload/result pode indicar geração.
        base_kind = "builder_generation"
    refund_kind = base_kind + "_refund"
    marker = f"admin_job_refund:{job_id}"
    exists = db.query_one(
        "SELECT id FROM usage_ledger WHERE user_id=? AND kind=? AND metadata LIKE ?",
        (job["user_id"], refund_kind, f"%{marker}%"))
    automatic = db.query_one(
        "SELECT id FROM usage_ledger WHERE user_id=? AND kind=? AND created_at>=?"
        " AND metadata LIKE '%job%'",
        (job["user_id"], refund_kind, job["created_at"]))
    if exists:
        return {"ok": True, "already_refunded": True}
    # Se o sistema já reembolsou automaticamente, não duplicar: procura
    # reembolso do mesmo usuário/kind após a criação do job.
    auto = db.query_one(
        "SELECT id,metadata FROM usage_ledger WHERE user_id=? AND kind=?"
        " AND quantity<0 AND created_at>=? ORDER BY id DESC LIMIT 1",
        (job["user_id"], refund_kind, job["created_at"]))
    if auto and str(job_id) in (auto["metadata"] or ""):
        return {"ok": True, "already_refunded": True, "automatic": True}
    db.execute(
        "INSERT INTO usage_ledger (user_id,workspace_id,kind,quantity,metadata,created_at)"
        " VALUES (?,?,?,?,?,?)",
        (job["user_id"], job["workspace_id"], refund_kind, -1,
         json.dumps({"admin_refund": marker, "job_id": job_id}), now_iso()))
    audit(admin["id"], "job_quota_refund", "job", job_id,
          {"user_id": job["user_id"], "kind": refund_kind})
    return {"ok": True, "already_refunded": False, "kind": refund_kind}


@router.get("/system")
def system(request: Request):
    owner(request)
    settings = get_settings(request)
    from ..main import VERSION
    disk = shutil.disk_usage(settings.data_dir)
    return {
        "version": VERSION,
        "generated_at": now_iso(),
        "health": {"live": True, "database": bool(db.query_one("SELECT 1 ok")),
                   "storage_free_bytes": disk.free},
        "maintenance": maintenance(),
        "resources": governor.measure(settings.data_dir),
        "health_detailed": _health_detailed(request),
        "observability": _observability_summary(),
        "alerts": alerts_service.summary(),
        "billing": billing_service.billing_status(settings),
        "provider": {"configured": settings.ai_configured,
                     "deployment": settings.azure_deployment or None,
                     "auth_mode": "api_key" if settings.azure_api_key else
                     "managed_identity" if settings.azure_use_managed_identity else None},
        "recent_errors": _sanitized_errors(rows(
            "SELECT id,user_id,kind,status,error,created_at,updated_at FROM jobs"
            " WHERE status='failed' ORDER BY id DESC LIMIT 50")),
        "recent_webhooks": rows(
            "SELECT id,provider,event_id,event_type,signature_valid,status,detail,created_at,processed_at"
            " FROM billing_events ORDER BY id DESC LIMIT 50"),
        "audit": rows("SELECT * FROM admin_audit ORDER BY id DESC LIMIT 100"),
    }


class PlanPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    daily_ai_messages: int | None = Field(default=None, ge=0, le=1000000)
    max_projects: int | None = Field(default=None, ge=0, le=1000000)
    storage_bytes: int | None = Field(default=None, ge=0)
    price_brl_cents: int | None = Field(default=None, ge=0)
    price_usd_cents: int | None = Field(default=None, ge=0)


@router.get("/settings")
def settings_view(request: Request):
    owner(request)
    return {"plans": rows("SELECT * FROM plans ORDER BY daily_ai_messages"),
            "maintenance": maintenance(), "support_email": SUPPORT_EMAIL,
            "provider_price_note": "Preço/cota editados valem no backend e na página. Links/planos já criados no Mercado Pago/Stripe mantêm o valor externo até serem atualizados no provedor."}


@router.patch("/settings/plans/{plan_id}")
def patch_plan(plan_id: str, payload: PlanPatch, request: Request):
    admin = owner(request)
    plan = db.query_one("SELECT * FROM plans WHERE id=?", (plan_id,))
    if not plan:
        raise HTTPException(404, "Plano não encontrado.")
    data = payload.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(422, "Nenhuma alteração informada.")
    if plan_id == "free" and (data.get("price_brl_cents", 0) or data.get("price_usd_cents", 0)):
        raise HTTPException(422, "Plano Free deve continuar R$ 0.")
    assignments = ", ".join(f"{key}=?" for key in data)
    db.execute(f"UPDATE plans SET {assignments} WHERE id=?",
               tuple(data.values()) + (plan_id,))
    audit(admin["id"], "plan_update", "plan", plan_id,
          {"before": dict(plan), "after": data})
    return {"ok": True, "plan": one("SELECT * FROM plans WHERE id=?", (plan_id,)),
            "provider_price_note": "Backend/página atualizados. Atualize também o plano/link externo no Mercado Pago/Stripe para cobrar o novo valor."}


class MaintenancePatch(BaseModel):
    enabled: bool
    message: str = Field(default="", max_length=500)


@router.patch("/settings/maintenance")
def patch_maintenance(payload: MaintenancePatch, request: Request):
    admin = owner(request)
    data = {"enabled": payload.enabled,
            "message": payload.message.strip() or "Estamos em manutenção programada.",
            "updated_at": now_iso()}
    db.execute(
        "INSERT INTO app_state (key,value) VALUES ('maintenance_mode',?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(data, ensure_ascii=False),))
    audit(admin["id"], "maintenance_update", "system", "maintenance", data)
    return {"ok": True, "maintenance": data}


# ------------------------------------------------- Reclamações e Sugestões
import re as _re
import secrets as _secrets
import time as _time
from collections import defaultdict as _defaultdict

from fastapi import BackgroundTasks as _BackgroundTasks

from ..security import SESSION_COOKIE as _SESSION_COOKIE
from ..security import user_for_token as _user_for_token

_support_hits: dict[str, list[float]] = _defaultdict(list)
_EMAIL_RE = _re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SupportIn(BaseModel):
    kind: str = Field(pattern="^(reclamacao|sugestao|elogio|duvida)$")
    subject: str = Field(min_length=3, max_length=160)
    message: str = Field(min_length=5, max_length=5000)
    contact_email: str = Field(max_length=200)
    contact_name: str = Field(default="", max_length=120)
    website: str = Field(default="", max_length=200)  # honeypot anti-spam


def _support_allowed(key: str, limit: int) -> bool:
    now = _time.time()
    hits = [t for t in _support_hits[key] if now - t < 3600]
    _support_hits[key] = hits
    if len(hits) >= limit:
        return False
    hits.append(now)
    return True


def _notify_support(settings, msg: dict) -> None:
    """Notifica usaesuporte@gmail.com; registra o resultado sem fingir envio."""
    from ..services.email import EmailError, EmailNotConfigured, send_email
    subject = f"[Pandora Astra {msg['protocol']}] {msg['kind']}: {msg['subject']}"
    plain = (f"Protocolo: {msg['protocol']}\nTipo: {msg['kind']}\n"
             f"Nome: {msg['contact_name'] or '-'}\nContato: {msg['contact_email']}\n"
             f"Assunto: {msg['subject']}\n\n{msg['message']}\n\n"
             "Responder pelo Painel Admin > Reclamações e Sugestões.")
    esc = _html.escape
    html = "<div style=\"font-family:Arial,sans-serif;max-width:640px;margin:auto\">" \
           f"<h2>Pandora Astra — {esc(msg['protocol'])}</h2>" \
           f"<p><strong>Tipo:</strong> {esc(msg['kind'])}<br><strong>Contato:</strong> {esc(msg['contact_email'])}</p>" \
           f"<p><strong>{esc(msg['subject'])}</strong></p><p>{esc(msg['message'])}</p></div>"
    try:
        send_email(settings, SUPPORT_EMAIL, subject, plain, html)
        status = "sent"
    except EmailNotConfigured:
        status = "not_configured"
    except EmailError:
        status = "failed"
    db.execute(
        "UPDATE support_messages SET email_notification_status=?, updated_at=?"
        " WHERE id=?", (status, now_iso(), msg["id"]))


@router.post("/support/messages", status_code=201)
def create_support_message(payload: SupportIn, request: Request,
                           background: _BackgroundTasks):
    """Canal público (logado ou visitante) de reclamações e sugestões."""
    if payload.website.strip():  # honeypot: robô, descarta sem registrar
        return {"ok": True, "protocol": "ASTRA-RECEBIDO"}
    email = payload.contact_email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(422, "E-mail de contato inválido.")
    ip = request.client.host if request.client else "desconhecido"
    if not _support_allowed(f"ip:{ip}", 10) or not _support_allowed(f"email:{email}", 5):
        raise HTTPException(429, "Muitas mensagens em pouco tempo. Tente mais tarde ou escreva para usaesuporte@gmail.com.")
    user = _user_for_token(request.cookies.get(_SESSION_COOKIE))
    protocol = "ASTRA-" + datetime.now(timezone.utc).strftime("%Y%m%d") + "-" + \
        _secrets.token_hex(3).upper()
    now = now_iso()
    msg_id = db.execute(
        "INSERT INTO support_messages (protocol,user_id,kind,subject,message,"
        "contact_email,contact_name,status,email_notification_status,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,'new','pending',?,?)",
        (protocol, user["id"] if user else None, payload.kind,
         payload.subject.strip(), payload.message.strip(), email,
         payload.contact_name.strip(), now, now))
    msg = {"id": msg_id, "protocol": protocol, "kind": payload.kind,
           "subject": payload.subject.strip(), "message": payload.message.strip(),
           "contact_email": email, "contact_name": payload.contact_name.strip()}
    background.add_task(_notify_support, get_settings(request), msg)
    return {"ok": True, "protocol": protocol,
            "message": "Recebido! Guarde seu protocolo. Respondemos pelo e-mail de contato."}


@router.get("/support/messages")
def list_support_messages(request: Request, status: str = "", kind: str = ""):
    owner(request)
    return {"messages": rows(
        "SELECT s.*,u.name user_name,u.email user_email FROM support_messages s"
        " LEFT JOIN users u ON u.id=s.user_id"
        " WHERE (?='' OR s.status=?) AND (?='' OR s.kind=?)"
        " ORDER BY CASE s.status WHEN 'new' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END,"
        " s.id DESC LIMIT 500", (status, status, kind, kind))}


class SupportPatch(BaseModel):
    status: str = Field(pattern="^(new|in_progress|answered|archived)$")
    admin_reply: str = Field(default="", max_length=5000)


@router.patch("/support/messages/{message_id}")
def patch_support_message(message_id: int, payload: SupportPatch, request: Request,
                          background: _BackgroundTasks):
    admin = owner(request)
    msg = db.query_one("SELECT * FROM support_messages WHERE id=?", (message_id,))
    if not msg:
        raise HTTPException(404, "Mensagem não encontrada.")
    now = now_iso()
    db.execute(
        "UPDATE support_messages SET status=?, admin_reply=?, updated_at=?,"
        " replied_at=CASE WHEN ?='answered' THEN ? ELSE replied_at END WHERE id=?",
        (payload.status, payload.admin_reply.strip(), now, payload.status, now, message_id))
    audit(admin["id"], "support_message_update", "support_message", message_id,
          {"status": payload.status, "has_reply": bool(payload.admin_reply.strip())})
    if payload.status == "answered" and payload.admin_reply.strip():
        def _reply_email():
            from ..services.email import EmailError, EmailNotConfigured, send_email
            try:
                send_email(
                    get_settings(request), msg["contact_email"],
                    f"[Pandora Astra {msg['protocol']}] Resposta do suporte",
                    f"Olá.\n\nSobre sua mensagem ({msg['subject']}):\n\n"
                    f"{payload.admin_reply.strip()}\n\nProtocolo {msg['protocol']} · "
                    "Suporte: usaesuporte@gmail.com",
                    f"<div style=\"font-family:Arial,sans-serif\"><h2>Pandora Astra</h2>"
                    f"<p>{_html.escape(payload.admin_reply.strip())}</p>"
                    f"<p>Protocolo {_html.escape(msg['protocol'])}</p></div>")
                db.execute("UPDATE support_messages SET email_notification_status='reply_sent'"
                           " WHERE id=?", (message_id,))
            except (EmailNotConfigured, EmailError):
                db.execute("UPDATE support_messages SET email_notification_status='reply_failed'"
                           " WHERE id=?", (message_id,))
        background.add_task(_reply_email)
    return {"ok": True, "message": one(
        "SELECT * FROM support_messages WHERE id=?", (message_id,))}
