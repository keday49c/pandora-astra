"""Notificações no produto (seção 60): caixa de entrada do usuário.

Tabelas ADITIVAS criadas aqui (``CREATE TABLE IF NOT EXISTS``), sem tocar
no esquema central: ``notifications`` e ``notification_preferences``.
Tudo é isolado por usuário; preferências por categoria são respeitadas
na criação (categoria desligada = notificação não é criada, retorno
``None`` honesto). Eventos reais do produto entram pelos helpers
``notify_job_finished`` e ``notify_subscription`` — quem conclui um job
ou confirma uma assinatura chama o helper (integração documentada no
relatório da frente); nada aqui inventa evento.
"""
from __future__ import annotations

import json

from .. import db
from ..security import now_iso

# tipo -> categoria de preferência
CATEGORIES = {
    "job_completed": "jobs",
    "job_failed": "jobs",
    "subscription": "subscription",
    "system": "system",
    "info": "system",
}
ALLOWED_TYPES = tuple(CATEGORIES)
MAX_PER_USER = 500          # retenção: mantém as 500 mais recentes
MAX_MANUAL_PER_DAY = 100    # criação manual via API (anti-spam da própria conta)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    type TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    link TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT,
    read_at TEXT,
    archived_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_notifications_user
    ON notifications(user_id, archived_at, read_at, id);
CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    jobs_enabled INTEGER NOT NULL DEFAULT 1,
    subscription_enabled INTEGER NOT NULL DEFAULT 1,
    system_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);
"""

_schema_conn_id: int | None = None


def ensure_schema() -> None:
    """Cria as tabelas aditivas uma vez por banco (idempotente).

    A chave é a identidade da conexão: testes/trocas de banco recriam.
    """
    global _schema_conn_id
    conn = db.get_conn()
    if _schema_conn_id == id(conn):
        return
    with db._lock:  # mesmo lock das escritas do módulo db
        conn.executescript(_SCHEMA)
        conn.commit()
    _schema_conn_id = id(conn)


def preferences(user_id: int) -> dict:
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM notification_preferences WHERE user_id = ?", (user_id,))
    if row is None:
        return {"jobs": True, "subscription": True, "system": True}
    return {
        "jobs": bool(row["jobs_enabled"]),
        "subscription": bool(row["subscription_enabled"]),
        "system": bool(row["system_enabled"]),
    }


def set_preferences(user_id: int, *, jobs: bool | None = None,
                    subscription: bool | None = None,
                    system: bool | None = None) -> dict:
    ensure_schema()
    current = preferences(user_id)
    merged = {
        "jobs": current["jobs"] if jobs is None else bool(jobs),
        "subscription": (current["subscription"] if subscription is None
                         else bool(subscription)),
        "system": current["system"] if system is None else bool(system),
    }
    db.execute(
        "INSERT INTO notification_preferences"
        " (user_id, jobs_enabled, subscription_enabled, system_enabled, updated_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET jobs_enabled = excluded.jobs_enabled,"
        " subscription_enabled = excluded.subscription_enabled,"
        " system_enabled = excluded.system_enabled,"
        " updated_at = excluded.updated_at",
        (user_id, int(merged["jobs"]), int(merged["subscription"]),
         int(merged["system"]), now_iso()),
    )
    return merged


def create_notification(user_id: int, type: str, title: str, body: str = "",
                        link: str | None = None,
                        metadata: dict | None = None,
                        dedupe_key: str | None = None) -> dict | None:
    """Cria respeitando a preferência da categoria.

    Retorna a notificação, a existente (mesmo ``dedupe_key``) ou ``None``
    se a categoria estiver desligada nas preferências do usuário.
    """
    ensure_schema()
    if type not in CATEGORIES:
        raise ValueError(f"Tipo de notificação inválido: {type}")
    if not preferences(user_id)[CATEGORIES[type]]:
        return None
    if dedupe_key:
        existing = db.query_one(
            "SELECT * FROM notifications WHERE user_id = ? AND dedupe_key = ?",
            (user_id, dedupe_key))
        if existing is not None:
            return _dict(existing)
    notif_id = db.execute(
        "INSERT INTO notifications"
        " (user_id, type, title, body, link, metadata, dedupe_key, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, type, title.strip()[:200], body.strip()[:2000],
         link, json.dumps(metadata or {}, ensure_ascii=False),
         dedupe_key, now_iso()),
    )
    _prune(user_id)
    return _dict(db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (notif_id,)))


def _prune(user_id: int) -> None:
    db.execute(
        "DELETE FROM notifications WHERE user_id = ? AND id NOT IN"
        " (SELECT id FROM notifications WHERE user_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (user_id, user_id, MAX_PER_USER),
    )


# --- Eventos reais do produto (chamados por quem conclui o fato) ---

def notify_job_finished(user_id: int, job_id: int, kind: str,
                        status: str, detail: str = "") -> dict | None:
    """Job concluído/falhou. Dedupe por job: retry não duplica."""
    if status == "completed":
        return create_notification(
            user_id, "job_completed", "Tarefa concluída",
            detail or f"A tarefa {kind} terminou com sucesso.",
            metadata={"job_id": job_id, "kind": kind},
            dedupe_key=f"job:{job_id}:completed")
    if status == "failed":
        return create_notification(
            user_id, "job_failed", "Tarefa falhou",
            detail or f"A tarefa {kind} não foi concluída.",
            metadata={"job_id": job_id, "kind": kind},
            dedupe_key=f"job:{job_id}:failed")
    return None


def notify_subscription(user_id: int, plan_name: str, status: str,
                        dedupe_key: str | None = None) -> dict | None:
    """Assinatura confirmada/cancelada (só após confirmação por API)."""
    if status in ("active", "authorized", "approved", "paid", "trialing"):
        title, body = "Assinatura ativa", f"Seu plano {plan_name} está ativo."
    elif status in ("cancelled", "canceled", "expired", "paused"):
        title = "Assinatura encerrada"
        body = f"Seu plano {plan_name} foi encerrado ({status})."
    else:
        title, body = "Assinatura atualizada", f"Plano {plan_name}: {status}."
    return create_notification(
        user_id, "subscription", title, body, link="/planos",
        metadata={"plan": plan_name, "status": status},
        dedupe_key=dedupe_key)


# --- Leitura / estado ---

def _dict(row) -> dict:
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except ValueError:
        metadata = {}
    return {
        "id": row["id"], "type": row["type"],
        "category": CATEGORIES.get(row["type"], "system"),
        "title": row["title"], "body": row["body"], "link": row["link"],
        "metadata": metadata,
        "read": row["read_at"] is not None, "read_at": row["read_at"],
        "archived": row["archived_at"] is not None,
        "archived_at": row["archived_at"], "created_at": row["created_at"],
    }


def list_notifications(user_id: int, status: str = "active",
                       limit: int = 50) -> list[dict]:
    """status: active (não arquivadas) | unread | read | archived | all."""
    ensure_schema()
    where = {"active": "archived_at IS NULL",
             "unread": "archived_at IS NULL AND read_at IS NULL",
             "read": "archived_at IS NULL AND read_at IS NOT NULL",
             "archived": "archived_at IS NOT NULL",
             "all": "1 = 1"}
    if status not in where:
        raise ValueError(f"status inválido: {status}")
    rows = db.query_all(
        f"SELECT * FROM notifications WHERE user_id = ? AND {where[status]}"
        " ORDER BY id DESC LIMIT ?",
        (user_id, max(1, min(limit, 200))))
    return [_dict(r) for r in rows]


def unread_count(user_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM notifications"
        " WHERE user_id = ? AND archived_at IS NULL AND read_at IS NULL",
        (user_id,))
    return int(row["total"])


def _own(user_id: int, notification_id: int):
    ensure_schema()
    return db.query_one(
        "SELECT * FROM notifications WHERE id = ? AND user_id = ?",
        (notification_id, user_id))


def mark_read(user_id: int, notification_id: int) -> dict | None:
    if _own(user_id, notification_id) is None:
        return None
    db.execute(
        "UPDATE notifications SET read_at = COALESCE(read_at, ?)"
        " WHERE id = ? AND user_id = ?",
        (now_iso(), notification_id, user_id))
    return _dict(_own(user_id, notification_id))


def mark_all_read(user_id: int) -> int:
    ensure_schema()
    before = unread_count(user_id)
    db.execute(
        "UPDATE notifications SET read_at = ?"
        " WHERE user_id = ? AND archived_at IS NULL AND read_at IS NULL",
        (now_iso(), user_id))
    return before


def archive(user_id: int, notification_id: int) -> dict | None:
    if _own(user_id, notification_id) is None:
        return None
    now = now_iso()
    db.execute(
        "UPDATE notifications SET archived_at = COALESCE(archived_at, ?),"
        " read_at = COALESCE(read_at, ?) WHERE id = ? AND user_id = ?",
        (now, now, notification_id, user_id))
    return _dict(_own(user_id, notification_id))


def delete(user_id: int, notification_id: int) -> bool:
    if _own(user_id, notification_id) is None:
        return False
    db.execute("DELETE FROM notifications WHERE id = ? AND user_id = ?",
               (notification_id, user_id))
    return True


def manual_created_today(user_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM notifications WHERE user_id = ?"
        " AND substr(created_at, 1, 10) = substr(?, 1, 10)",
        (user_id, now_iso()))
    return int(row["total"])
