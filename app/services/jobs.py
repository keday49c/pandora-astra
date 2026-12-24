"""Registro de tarefas reais (exportações, chamadas de IA etc.).

Builder assíncrono (v0.4.1): job persistido com status, etapa e
progresso por MARCOS reais (nunca percentual inventado por relógio):
0 enfileirado → 10 preparando → 20 gerando com IA → 80 validando
arquivos → 90 gravando projeto → 100 concluído. Resultado/erro e o
payload ficam no banco: polling/SSE leem daqui e um restart consegue
retomar a fila (queued) ou encerrar com reembolso (running órfão).
"""
from __future__ import annotations

import json

from .. import db
from ..security import now_iso

TERMINAL = ("completed", "failed", "cancelled")


def create_job(user_id: int, workspace_id: int | None, kind: str,
               status: str = "running", detail: str = "",
               payload: dict | None = None,
               project_id: int | None = None) -> int:
    now = now_iso()
    return db.execute(
        "INSERT INTO jobs (user_id, workspace_id, kind, status, detail,"
        " progress, stage, payload, project_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, workspace_id, kind, status, detail,
         0 if status == "queued" else 10,
         "Na fila" if status == "queued" else "Executando",
         json.dumps(payload, ensure_ascii=False) if payload else None,
         project_id, now, now),
    )


def update_job(job_id: int, *, status: str | None = None,
               progress: int | None = None, stage: str | None = None,
               detail: str | None = None,
               project_id: int | None = None) -> None:
    sets, params = [], []
    for column, value in (("status", status), ("progress", progress),
                          ("stage", stage), ("detail", detail),
                          ("project_id", project_id)):
        if value is not None:
            sets.append(f"{column} = ?")
            params.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    params.append(now_iso())
    params.append(job_id)
    db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", tuple(params))


def finish_job(job_id: int, status: str, detail: str = "",
               result: dict | None = None, error: str | None = None,
               project_id: int | None = None) -> bool:
    """Encerra o job uma única vez. Retorna False se já estava terminal
    (protege o reembolso de cota contra duplicidade)."""
    row = db.query_one("SELECT status, kind FROM jobs WHERE id = ?",
                       (job_id,))
    if row is None or row["status"] in TERMINAL:
        return False
    db.execute(
        "UPDATE jobs SET status = ?, detail = ?, progress = ?, stage = ?,"
        " result = ?, error = ?, project_id = COALESCE(?, project_id),"
        " updated_at = ? WHERE id = ?",
        (status, detail, 100 if status == "completed" else _progress_of(job_id),
         "Concluído" if status == "completed"
         else "Cancelado" if status == "cancelled" else "Falhou",
         json.dumps(result, ensure_ascii=False) if result is not None else None,
         error, project_id, now_iso(), job_id),
    )
    if status == "failed":
        # Alerta externo: registra a causa (deduplicado); o e-mail para
        # usaesuporte@gmail.com sai pelo despachante (agendador/Admin),
        # nunca síncrono no caminho do job. Falha ao alertar não derruba.
        try:
            from . import alerts as alerts_service
            alerts_service.record_job_failure(
                job_id, row["kind"], error or detail)
        except Exception:
            pass
    return True


def _progress_of(job_id: int) -> int:
    row = db.query_one("SELECT progress FROM jobs WHERE id = ?", (job_id,))
    return int(row["progress"]) if row else 0


def job_dict(row) -> dict:
    data = dict(row)
    for key in ("result", "payload"):
        raw = data.get(key)
        if isinstance(raw, str) and raw:
            try:
                data[key] = json.loads(raw)
            except ValueError:
                data[key] = None
    return data
