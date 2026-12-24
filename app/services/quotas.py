"""Cotas por usuário/plano, aplicadas no backend, com ledger de uso.

Sem travas globais: o limite é sempre o do plano do usuário.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone

_QUOTA_LOCK = threading.RLock()

from .. import db
from ..config import Settings
from ..security import now_iso


class QuotaExceeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


OWNER_EFFECTIVE_PLAN = "business"


def effective_plan_id(user) -> str:
    """Entitlement efetivo: OWNER (administrador) tem benefícios/cotas do
    plano mais caro (Business) sem cobrança e sem assinatura paga falsa —
    o plan_id gravado/ledger de pagamento não muda. Demais usuários: só
    o plano confirmado por pagamento (regra normal)."""
    try:
        role = user["role"]
    except Exception:
        role = None
    if role == "OWNER":
        return OWNER_EFFECTIVE_PLAN
    return user["plan_id"]


def plan_for_user(user) -> dict:
    row = db.query_one("SELECT * FROM plans WHERE id = ?",
                       (effective_plan_id(user),))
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
        " + (SELECT COALESCE(SUM(v.size_bytes), 0) FROM file_versions v"
        "   JOIN projects p ON p.id = v.project_id WHERE p.owner_id = ?)"
        " + (SELECT COALESCE(SUM(LENGTH(CAST(COALESCE(v.content, '') AS BLOB))), 0)"
        "   FROM artifact_versions v JOIN artifacts a ON a.id = v.artifact_id"
        "   WHERE a.owner_id = ?)"
        " AS total",
        (user_id, user_id, user_id, user_id, user_id, user_id),
    )
    return int(row["total"])


COST_NOTE = ("Custo monetário: não estimado. O preço oficial do "
             "GPT-6.3 Astra ainda não foi publicado; os tokens do ledger "
             "são reais (usage do provedor) e qualquer conversão para "
             "dinheiro seria apenas uma estimativa sem base oficial.")


def cost_block() -> dict:
    """Custo do ledger sem preço oficial: nenhum valor inventado."""
    return {
        "status": "not_estimated_no_official_price",
        "is_estimate": False,
        "amount": None,
        "currency": None,
        "official_price_published": False,
        "model": "GPT-6.3 Astra",
        "note": COST_NOTE,
    }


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
    totals["cost"] = cost_block()
    totals["cost_note"] = COST_NOTE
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
                           label: str, *, limit: int | None = None,
                           multiplier: int = 1) -> None:
    """Cota diária por plano para gerações/automações (mesmo teto diário do
    plano; ledger separado por kind). Backend-enforced, 429 no chamador.

    ``limit`` fixa um teto próprio do serviço (ex.: imagens na GPU);
    ``multiplier`` escala o teto do plano (ex.: exportações baratas)."""
    effective = limit if limit is not None else (
        daily_ai_limit(settings, user) * max(1, multiplier))
    if used_today_kind(user["id"], kind) >= effective:
        raise QuotaExceeded(
            f"Cota diária de {label} atingida ({effective}/dia no seu plano). "
            "Ela renova à meia-noite (UTC)."
        )


# Modos caros por plano (custo de IA): Free/Starter até Balanced,
# Creator até Pro, demais todos. OWNER mantém acesso administrativo.
MODE_RANK = {"economy": 0, "flash": 1, "balanced": 2, "pro": 3, "ultra": 4, "auto": 4}
PLAN_MODE_MAX = {"free": 2, "starter": 2, "creator": 3, "pro": 4,
                 "ultra": 4, "business": 4}


def check_mode_allowed(user, mode: str) -> None:
    if user["role"] == "OWNER":
        return
    if MODE_RANK.get(mode, 2) > PLAN_MODE_MAX.get(effective_plan_id(user), 2):
        raise QuotaExceeded(
            f"O modo {mode} não está incluído no seu plano atual. "
            "Faça upgrade para liberar modos avançados.")


def reserve_ai_quota(settings: Settings, user, workspace_id: int,
                     metadata: dict | None = None) -> None:
    """Confere e reserva 1 mensagem atomicamente (sem corrida)."""
    with _QUOTA_LOCK:
        check_ai_quota(settings, user)
        record_usage(user["id"], workspace_id, "ai_message", 1, metadata or {})


def reserve_daily_kind(settings: Settings, user, workspace_id: int,
                       kind: str, label: str,
                       metadata: dict | None = None, *,
                       limit: int | None = None,
                       multiplier: int = 1) -> None:
    """Confere e reserva 1 unidade do kind atomicamente (sem corrida).

    Todos os serviços cobrados por cota usam esta reserva — nunca
    check + record separados, que duas requisições simultâneas furam."""
    with _QUOTA_LOCK:
        check_daily_kind_quota(settings, user, kind, label,
                               limit=limit, multiplier=multiplier)
        record_usage(user["id"], workspace_id, kind, 1, metadata or {})


# Rate limit por minuto (janela deslizante em memória do processo):
# complementa a cota diária do ledger em serviços chamáveis em rajada
# (leitura de link, sandbox). Reinício do processo zera a janela — a
# cota diária persistida continua sendo o teto duro.
_RATE_LOCK = threading.Lock()
_RATE_HITS: dict[str, deque] = {}


def check_rate_limit(key: str, limit: int, window_seconds: float = 60.0,
                     label: str = "requisições") -> None:
    """Levanta QuotaExceeded se ``key`` estourou ``limit`` na janela."""
    now = time.monotonic()
    with _RATE_LOCK:
        hits = _RATE_HITS.setdefault(key, deque())
        while hits and hits[0] <= now - window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            raise QuotaExceeded(
                f"Muitas {label} em pouco tempo ({limit}/min). "
                "Aguarde um minuto e tente de novo.")
        hits.append(now)


def reset_rate_limits() -> None:
    """Só para testes: limpa as janelas em memória."""
    with _RATE_LOCK:
        _RATE_HITS.clear()
