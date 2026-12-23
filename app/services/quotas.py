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
    """Arquivos de projeto + anexos + artefatos (texto) + checkpoints (zip)."""
    row = db.query_one(
        "SELECT"
        " (SELECT COALESCE(SUM(f.size_bytes), 0) FROM project_files f"
        "   JOIN projects p ON p.id = f.project_id WHERE p.owner_id = ?)"
        " + (SELECT COALESCE(SUM(size_bytes), 0) FROM attachments"
        "   WHERE owner_id = ?)"
        " + (SELECT COALESCE(SUM(LENGTH(CAST(COALESCE(content, '') AS BLOB))), 0)"
        "   FROM artifacts WHERE owner_id = ?)"
        " + (SELECT COALESCE(SUM(size_bytes), 0) FROM project_checkpoints"
        "   WHERE owner_id = ?)"
        " AS total",
        (user_id, user_id, user_id, user_id),
    )
    return int(row["total"])


def token_totals(user_id: int) -> dict:
    """Totais reais de tokens do ledger (kind='ai_usage').

    Só soma o que o provedor informou; respostas sem usage entram com
    quantity=0 e metadados null — nunca estimadas.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    rows = db.query_all(
        "SELECT quantity, metadata, created_at FROM usage_ledger"
        " WHERE user_id = ? AND kind = 'ai_usage'",
        (user_id,),
    )
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
              "responses_with_usage": 0, "responses_without_usage": 0,
              "total_tokens_today": 0}
    for row in rows:
        try:
            meta = json.loads(row["metadata"] or "{}")
        except ValueError:
            meta = {}
        usage = meta.get("usage")
        if not isinstance(usage, dict) or usage.get("total_tokens") is None:
            totals["responses_without_usage"] += 1
            continue
        totals["responses_with_usage"] += 1
        totals["input_tokens"] += int(usage.get("input_tokens") or 0)
        totals["output_tokens"] += int(usage.get("output_tokens") or 0)
        totals["total_tokens"] += int(usage["total_tokens"])
        if row["created_at"][:10] == today:
            totals["total_tokens_today"] += int(usage["total_tokens"])
    return totals


def check_storage_quota(user, additional_bytes: int) -> None:
    plan = plan_for_user(user)
    if storage_used_bytes(user["id"]) + additional_bytes > plan["storage_bytes"]:
        raise QuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido."
        )


def used_today_kind(user_id: int, kind: str) -> int:
    """Uso do dia já líquido de reembolsos (kind '<kind>_refund', qtd. < 0).

    O Builder assíncrono reserva a cota ao enfileirar e reembolsa em
    falha — o saldo nunca fica negativo.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    row = db.query_one(
        "SELECT COALESCE(SUM(quantity), 0) AS total FROM usage_ledger"
        " WHERE user_id = ? AND kind IN (?, ?) AND substr(created_at, 1, 10) = ?",
        (user_id, kind, f"{kind}_refund", today),
    )
    return max(0, int(row["total"]))


def check_daily_kind_quota(settings: Settings, user, kind: str,
                           label: str) -> None:
    """Cota diária por plano para gerações/automações (mesmo teto diário do
    plano; ledger separado por kind). Backend-enforced, 429 no chamador."""
    limit = daily_ai_limit(settings, user)
    if used_today_kind(user["id"], kind) >= limit:
        raise QuotaExceeded(
            f"Cota diária de {label} atingida ({limit}/dia no seu plano). "
            "Ela renova à meia-noite (UTC)."
        )
