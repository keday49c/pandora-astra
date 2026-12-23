"""Registro de tarefas reais (exportações, chamadas de IA etc.)."""
from __future__ import annotations

from .. import db
from ..security import now_iso


def create_job(user_id: int, workspace_id: int | None, kind: str,
               status: str = "running", detail: str = "") -> int:
    now = now_iso()
    return db.execute(
        "INSERT INTO jobs (user_id, workspace_id, kind, status, detail, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, workspace_id, kind, status, detail, now, now),
    )


def finish_job(job_id: int, status: str, detail: str = "") -> None:
    db.execute(
        "UPDATE jobs SET status = ?, detail = ?, updated_at = ? WHERE id = ?",
        (status, detail, now_iso(), job_id),
    )
