"""Cotas por usuário/plano, aplicadas no backend, com ledger de uso.

Sem travas globais: o limite é sempre o do plano do usuário.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .. import db
from ..config import Settings
from ..security import now_iso


class QuotaExceeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def plan_for_user(user) -> dict:
    row = db.query_one("SELECT * FROM plans WHERE id = ?", (user["plan_id"],))
    return dict(row)


def daily_ai_limit(settings: Settings, user) -> int:
    if settings.daily_ai_override is not None:
        return settings.daily_ai_override
    return plan_for_user(user)["daily_ai_messages"]


def ai_used_today(user_id: int) -> int:
    today = datetime.now(timezone.utc).date().isoformat()
    row = db.query_one(
        "SELECT COALESCE(SUM(quantity), 0) AS total FROM usage_ledger"
        " WHERE user_id = ? AND kind IN ('ai_message', 'ai_message_refund')"
        " AND substr(created_at, 1, 10) = ?",
        (user_id, today),
    )
    return int(row["total"])


def check_ai_quota(settings: Settings, user) -> None:
    limit = daily_ai_limit(settings, user)
    if ai_used_today(user["id"]) >= limit:
        raise QuotaExceeded(
            f"Cota diária de mensagens de IA atingida ({limit}/dia no seu plano). "
            "Ela renova à meia-noite (UTC)."
        )


def record_usage(user_id: int, workspace_id: int | None, kind: str,
                 quantity: int, metadata: dict | None = None) -> None:
    db.execute(
        "INSERT INTO usage_ledger (user_id, workspace_id, kind, quantity, metadata, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, workspace_id, kind, quantity,
         json.dumps(metadata or {}, ensure_ascii=False), now_iso()),
    )


def check_project_quota(user) -> None:
    plan = plan_for_user(user)
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM projects WHERE owner_id = ?", (user["id"],)
    )
    if int(row["total"]) >= plan["max_projects"]:
        raise QuotaExceeded(
            f"Limite de projetos do plano {plan['name']} atingido "
            f"({plan['max_projects']} projetos)."
        )


def storage_used_bytes(user_id: int) -> int:
    row = db.query_one(
        "SELECT COALESCE(SUM(f.size_bytes), 0) AS total FROM project_files f"
        " JOIN projects p ON p.id = f.project_id WHERE p.owner_id = ?",
        (user_id,),
    )
    return int(row["total"])


def check_storage_quota(user, additional_bytes: int) -> None:
    plan = plan_for_user(user)
    if storage_used_bytes(user["id"]) + additional_bytes > plan["storage_bytes"]:
        raise QuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido."
        )
