"""Automações reais e simples: resumo/relatório de documento do projeto.

Manual (POST .../run) ou agendada (daily/weekly, next_run_at + agendador
em segundo plano quando PANDORA_AUTOMATION_SCHEDULER=1, e POST
/automations/run-due). Cada execução persiste run + job + artefato com o
relatório e entra no ledger (cota diária do plano).

Resumo: IA real quando configurada; senão resumo extrativo determinístico
rotulado (source="extractive") — nunca finge ser IA.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import Settings
from ..security import now_iso
from . import ai as ai_service
from . import jobs as jobs_service
from .quotas import QuotaExceeded, record_usage, reserve_daily_kind

SCHEDULES = ("manual", "daily", "weekly")
STOPWORDS = {
    "a", "o", "e", "de", "do", "da", "em", "para", "com", "que", "um",
    "uma", "os", "as", "dos", "das", "no", "na", "nos", "nas", "por",
    "pelo", "pela", "se", "ao", "à", "é", "são", "foi", "ser", "como",
    "mais", "muito", "já", "ou", "quando", "também", "sobre", "entre",
}


def next_run(schedule: str, from_dt: datetime | None = None) -> str | None:
    if schedule == "manual":
        return None
    base = from_dt or datetime.now(timezone.utc)
    delta = timedelta(days=1) if schedule == "daily" else timedelta(days=7)
    return (base + delta).isoformat(timespec="seconds")


def extractive_summary(text: str, instruction: str = "") -> str:
    """Resumo extrativo determinístico (sem IA), rotulado como tal."""
    clean = re.sub(r"\s+", " ", text).strip()
    words = re.findall(r"[A-Za-zÀ-ÿ0-9]+", clean.lower())
    headings = [ln.strip("# ").strip() for ln in text.splitlines()
                if ln.strip().startswith("#")]
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean)
                 if len(s.strip()) >= 40]
    keywords = [w for w, _ in Counter(
        w for w in words if len(w) > 3 and w not in STOPWORDS
    ).most_common(8)]
    lines = [
        "## Resumo (extrativo, sem IA)",
        "",
        f"- Palavras no documento: {len(words)}",
        f"- Caracteres: {len(text)}",
    ]
    if instruction:
        lines.append(f"- Instrução da automação: {instruction}")
    if headings:
        lines += ["", "### Seções encontradas", ""]
        lines += [f"- {h}" for h in headings[:20]]
    if keywords:
        lines += ["", "### Termos mais frequentes", "",
                  ", ".join(keywords)]
    if sentences:
        lines += ["", "### Trechos principais", ""]
        lines += [f"- {s[:280]}" for s in sentences[:5]]
    if not sentences and not headings:
        lines += ["", clean[:600] or "(documento vazio)"]
    return "\n".join(lines)


async def _summarize(settings: Settings, text: str,
                     instruction: str) -> tuple[str, str, dict | None]:
    if settings.ai_configured:
        try:
            prompt = (
                "Resuma o documento abaixo em português brasileiro, em "
                "Markdown, com: resumo executivo, pontos principais e "
                "próximos passos sugeridos. Não invente fatos fora do texto."
            )
            if instruction:
                prompt += f"\nInstrução adicional: {instruction}"
            answer, usage = await ai_service.complete_chat(
                settings,
                [{"role": "system", "content": ai_service.IDENTITY_PROMPT},
                 {"role": "user",
                  "content": f"{prompt}\n\n--- DOCUMENTO ---\n{text[:24000]}"}],
                mode="balanced",
            )
            if answer.strip():
                return answer.strip(), "ai", usage
        except Exception:
            pass  # cai para o extrativo rotulado abaixo
    return extractive_summary(text, instruction), "extractive", None


def _source_text(automation) -> tuple[str, str]:
    """(texto, descrição da fonte) do documento ligado à automação."""
    if automation["artifact_id"]:
        row = db.query_one(
            "SELECT name, content FROM artifacts WHERE id = ? AND owner_id = ?",
            (automation["artifact_id"], automation["owner_id"]),
        )
        if row is None:
            raise ValueError("Artefato de origem não encontrado.")
        return row["content"] or "", f"artefato '{row['name']}'"
    if automation["project_id"] and automation["source_path"]:
        row = db.query_one(
            "SELECT content FROM project_files WHERE project_id = ? AND path = ?",
            (automation["project_id"], automation["source_path"]),
        )
        if row is None or row["content"] is None:
            raise ValueError(
                f"Arquivo '{automation['source_path']}' não encontrado "
                "no projeto (ou é binário)."
            )
        return row["content"], f"arquivo '{automation['source_path']}'"
    raise ValueError("Automação sem documento de origem.")


async def run_automation(settings: Settings, automation, user,
                         trigger: str = "manual") -> dict:
    """Executa uma automação e persiste run/job/artefato/ledger."""
    workspace_id = automation["workspace_id"]
    reserve_daily_kind(settings, user, workspace_id, "automation_run",
                       "automações",
                       {"automation_id": automation["id"],
                        "trigger": trigger})
    job_id = jobs_service.create_job(
        user["id"], workspace_id, "automation_run",
        detail=f"Automação {automation['name']}",
    )
    started = now_iso()
    run_id = db.execute(
        "INSERT INTO automation_runs"
        " (automation_id, owner_id, job_id, status, trigger, started_at)"
        " VALUES (?, ?, ?, 'running', ?, ?)",
        (automation["id"], user["id"], job_id, trigger, started),
    )
    try:
        text, source_desc = _source_text(automation)
        summary, source, usage = await _summarize(
            settings, text, automation["instruction"] or "")
        report = (
            f"# Relatório — {automation['name']}\n\n"
            f"- Gerado em: {started}\n"
            f"- Fonte: {source_desc}\n"
            f"- Método: {'IA (GPT-6.3 Astra via Azure)' if source == 'ai' else 'resumo extrativo (sem IA)'}\n"
            f"- Disparo: {trigger}\n\n{summary}\n"
        )
        artifact_id = db.execute(
            "INSERT INTO artifacts"
            " (workspace_id, owner_id, project_id, conversation_id, type,"
            "  name, content, storage_path, version, created_at, updated_at)"
            " VALUES (?, ?, ?, NULL, 'document', ?, ?, NULL, 1, ?, ?)",
            (workspace_id, user["id"], automation["project_id"],
             f"Relatório — {automation['name']} — {started[:10]}",
             report, started, started),
        )
        finished = now_iso()
        db.execute(
            "UPDATE automation_runs SET status = 'completed', source = ?,"
            " result_text = ?, result_artifact_id = ?, finished_at = ?"
            " WHERE id = ?",
            (source, report, artifact_id, finished, run_id),
        )
        db.execute(
            "UPDATE automations SET last_run_at = ?, next_run_at = ?,"
            " updated_at = ? WHERE id = ?",
            (finished, next_run(automation["schedule"]), finished,
             automation["id"]),
        )
        record_usage(user["id"], workspace_id, "automation_run_detail", 0,
                     {"automation_id": automation["id"], "source": source,
                      "usage": usage})
        jobs_service.finish_job(job_id, "completed",
                                f"Automação {automation['name']}")
    except Exception as exc:
        finished = now_iso()
        db.execute(
            "UPDATE automation_runs SET status = 'failed', error = ?,"
            " finished_at = ? WHERE id = ?",
            (str(exc)[:300], finished, run_id),
        )
        db.execute(
            "UPDATE automations SET last_run_at = ?, next_run_at = ?,"
            " updated_at = ? WHERE id = ?",
            (finished, next_run(automation["schedule"]), finished,
             automation["id"]),
        )
        jobs_service.finish_job(job_id, "failed", str(exc)[:300])
        record_usage(user["id"], workspace_id, "automation_run_refund", -1,
                     {"automation_id": automation["id"],
                      "reason": str(exc)[:200]})
        raise
    row = db.query_one("SELECT * FROM automation_runs WHERE id = ?", (run_id,))
    return run_dict(row)


def run_dict(row) -> dict:
    return {
        "id": row["id"], "automation_id": row["automation_id"],
        "job_id": row["job_id"], "status": row["status"],
        "trigger": row["trigger"], "source": row["source"],
        "result_text": row["result_text"],
        "result_artifact_id": row["result_artifact_id"],
        "error": row["error"], "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def automation_dict(row) -> dict:
    return {
        "id": row["id"], "project_id": row["project_id"],
        "name": row["name"], "kind": row["kind"],
        "source_path": row["source_path"], "artifact_id": row["artifact_id"],
        "instruction": row["instruction"], "schedule": row["schedule"],
        "enabled": bool(row["enabled"]), "next_run_at": row["next_run_at"],
        "last_run_at": row["last_run_at"], "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def run_due(settings: Settings, owner_id: int | None = None) -> list[dict]:
    """Roda automações vencidas (agendador ou POST /automations/run-due)."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sql = ("SELECT * FROM automations WHERE enabled = 1"
           " AND schedule != 'manual' AND next_run_at IS NOT NULL"
           " AND next_run_at <= ?")
    params: list = [now]
    if owner_id is not None:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    results = []
    for automation in db.query_all(sql, tuple(params)):
        user = db.query_one("SELECT * FROM users WHERE id = ?",
                            (automation["owner_id"],))
        if user is None:
            continue
        try:
            run = await run_automation(settings, automation, user,
                                       trigger="scheduled")
            results.append({"automation_id": automation["id"],
                            "status": run["status"], "run_id": run["id"]})
        except Exception as exc:  # cota/fonte: registra e segue
            results.append({"automation_id": automation["id"],
                            "status": "failed", "error": str(exc)[:200]})
    return results
