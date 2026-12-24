"""Multi-workspace por usuário (seção 43).

Cada usuário tem vários workspaces (o cadastro já cria o primeiro).
Criar/renomear/arquivar/trocar (workspace ativo persistido por usuário),
projetos por workspace (mover projeto entre workspaces) e busca de
projetos/conversas para a command palette (seção 50).

Isolamento: toda leitura/escrita exige dono ou membro
(``workspace_members``); mutações estruturais (renomear/arquivar) só do
dono. Workspace de outro usuário responde como inexistente (404 no
router), nunca vaza existência.

Cotas por plano (backend-enforced, sem trava global): número de
workspaces do usuário (inclui arquivados, para arquivar não virar
contorno de cota). Projetos continuam na cota de projetos do plano
(``services.quotas.check_project_quota``) somando TODOS os workspaces —
mover de workspace não cria projeto novo nem fura cota.

Tabelas/colunas ADITIVAS criadas aqui (``CREATE TABLE IF NOT EXISTS`` +
``ALTER TABLE`` idempotente), sem tocar no esquema central.
"""
from __future__ import annotations

from .quotas import effective_plan_id

from .. import db
from ..security import now_iso

# Cota de workspaces por plano (dono). OWNER tem teto alto administrativo.
PLAN_WORKSPACE_LIMITS = {
    "free": 1, "starter": 3, "creator": 10,
    "pro": 25, "ultra": 100, "business": 500,
}
OWNER_WORKSPACE_LIMIT = 500
MAX_NAME = 80
MAX_DESCRIPTION = 300

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_active_workspace (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workspaces_owner ON workspaces(owner_id, id);
CREATE INDEX IF NOT EXISTS idx_projects_workspace ON projects(workspace_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_conversations_workspace
    ON conversations(workspace_id, updated_at);
"""

_ADDED_COLUMNS = [
    ("description", "TEXT NOT NULL DEFAULT ''"),
    ("color", "TEXT NOT NULL DEFAULT ''"),
    ("archived_at", "TEXT"),
    ("updated_at", "TEXT"),
]

_schema_conn_id: int | None = None


def ensure_schema() -> None:
    global _schema_conn_id
    conn = db.get_conn()
    if _schema_conn_id == id(conn):
        return
    with db._lock:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(workspaces)")}
        for name, definition in _ADDED_COLUMNS:
            if name not in existing:
                conn.execute(
                    f"ALTER TABLE workspaces ADD COLUMN {name} {definition}")
        conn.executescript(_SCHEMA)
        conn.commit()
    _schema_conn_id = id(conn)


class WorkspaceError(Exception):
    """Erro de domínio com status HTTP sugerido para o router."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


def workspace_limit(user) -> int:
    if user["role"] == "OWNER":
        return OWNER_WORKSPACE_LIMIT
    return PLAN_WORKSPACE_LIMITS.get(effective_plan_id(user), 1)


def _row_dict(row, active_id: int | None, role: str) -> dict:
    counts = db.query_one(
        "SELECT (SELECT COUNT(*) FROM projects WHERE workspace_id = ?) AS p,"
        " (SELECT COUNT(*) FROM conversations WHERE workspace_id = ?"
        "   AND archived = 0) AS c",
        (row["id"], row["id"]),
    )
    keys = row.keys()
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] if "description" in keys else "",
        "color": row["color"] if "color" in keys else "",
        "owner_id": row["owner_id"],
        "role": role,
        "archived": bool(row["archived_at"]) if "archived_at" in keys else False,
        "archived_at": row["archived_at"] if "archived_at" in keys else None,
        "is_active": active_id is not None and row["id"] == active_id,
        "project_count": int(counts["p"]),
        "conversation_count": int(counts["c"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"] if "updated_at" in keys else None,
    }


def _accessible(user_id: int, workspace_id: int):
    """(linha, papel) se dono/membro; senão (None, None)."""
    ensure_schema()
    row = db.query_one("SELECT * FROM workspaces WHERE id = ?", (workspace_id,))
    if row is None:
        return None, None
    if row["owner_id"] == user_id:
        return row, "OWNER"
    member = db.query_one(
        "SELECT role FROM workspace_members"
        " WHERE workspace_id = ? AND user_id = ?",
        (workspace_id, user_id),
    )
    if member is None:
        return None, None
    return row, member["role"]


def _owned(user_id: int, workspace_id: int):
    row, role = _accessible(user_id, workspace_id)
    if row is None:
        raise WorkspaceError("Workspace não encontrado.", 404)
    if role != "OWNER":
        raise WorkspaceError(
            "Só o dono do workspace pode fazer esta alteração.", 403)
    return row


def active_workspace_id(user) -> int:
    """Workspace ativo do usuário; cai para o mais antigo não arquivado.

    Usuário sem nenhum workspace (não deveria ocorrer: o cadastro cria
    um) ganha o padrão aqui, para nunca ficar sem contexto.
    """
    ensure_schema()
    pref = db.query_one(
        "SELECT workspace_id FROM user_active_workspace WHERE user_id = ?",
        (user["id"],),
    )
    if pref is not None:
        row, _role = _accessible(user["id"], pref["workspace_id"])
        if row is not None and not row["archived_at"]:
            return int(row["id"])
    row = db.query_one(
        "SELECT w.id FROM workspaces w WHERE w.archived_at IS NULL AND"
        " (w.owner_id = ? OR w.id IN (SELECT workspace_id"
        "   FROM workspace_members WHERE user_id = ?))"
        " ORDER BY (w.owner_id = ?) DESC, w.id LIMIT 1",
        (user["id"], user["id"], user["id"]),
    )
    if row is None:
        now = now_iso()
        wid = db.execute(
            "INSERT INTO workspaces (owner_id, name, created_at, updated_at)"
            " VALUES (?, ?, ?, ?)",
            (user["id"], "Meu workspace", now, now),
        )
        db.execute(
            "INSERT OR IGNORE INTO workspace_members"
            " (workspace_id, user_id, role) VALUES (?, ?, 'OWNER')",
            (wid, user["id"]),
        )
        _set_active(user["id"], wid)
        return int(wid)
    _set_active(user["id"], int(row["id"]))
    return int(row["id"])


def _set_active(user_id: int, workspace_id: int) -> None:
    db.execute(
        "INSERT INTO user_active_workspace (user_id, workspace_id, updated_at)"
        " VALUES (?, ?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET workspace_id = excluded.workspace_id,"
        " updated_at = excluded.updated_at",
        (user_id, workspace_id, now_iso()),
    )


def list_workspaces(user, include_archived: bool = False) -> dict:
    ensure_schema()
    active_id = active_workspace_id(user)
    rows = db.query_all(
        "SELECT w.*, CASE WHEN w.owner_id = ? THEN 'OWNER'"
        " ELSE (SELECT role FROM workspace_members m"
        "        WHERE m.workspace_id = w.id AND m.user_id = ?) END AS my_role"
        " FROM workspaces w WHERE w.owner_id = ? OR w.id IN"
        " (SELECT workspace_id FROM workspace_members WHERE user_id = ?)"
        " ORDER BY w.archived_at IS NOT NULL, w.id",
        (user["id"], user["id"], user["id"], user["id"]),
    )
    items = [
        _row_dict(r, active_id, r["my_role"] or "MEMBER")
        for r in rows if include_archived or not r["archived_at"]
    ]
    owned_total = db.query_one(
        "SELECT COUNT(*) AS c FROM workspaces WHERE owner_id = ?",
        (user["id"],),
    )["c"]
    limit = workspace_limit(user)
    return {
        "workspaces": items,
        "active_workspace_id": active_id,
        "quota": {
            "used": int(owned_total), "limit": limit,
            "remaining": max(0, limit - int(owned_total)),
            "plan_id": effective_plan_id(user),
            "note": "A cota conta workspaces próprios, inclusive arquivados.",
        },
    }


def _clean_name(name: str) -> str:
    clean = " ".join((name or "").split())
    if not clean:
        raise WorkspaceError("Dê um nome ao workspace.", 422)
    if len(clean) > MAX_NAME:
        raise WorkspaceError(
            f"Nome do workspace com no máximo {MAX_NAME} caracteres.", 422)
    return clean


def _check_duplicate(user_id: int, name: str, exclude_id: int | None = None):
    rows = db.query_all(
        "SELECT id, name FROM workspaces WHERE owner_id = ?"
        " AND archived_at IS NULL",
        (user_id,),
    )
    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        if row["name"].strip().casefold() == name.casefold():
            raise WorkspaceError(
                "Você já tem um workspace ativo com esse nome.", 409)


def create_workspace(user, name: str, description: str = "",
                     color: str = "", switch: bool = True) -> dict:
    ensure_schema()
    clean = _clean_name(name)
    if len(description or "") > MAX_DESCRIPTION:
        raise WorkspaceError("Descrição muito longa.", 422)
    limit = workspace_limit(user)
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM workspaces WHERE owner_id = ?",
        (user["id"],),
    )["c"]
    if int(total) >= limit:
        raise WorkspaceError(
            f"Limite de workspaces do seu plano atingido ({limit}). "
            "Faça upgrade para criar mais.", 429)
    _check_duplicate(user["id"], clean)
    now = now_iso()
    wid = db.execute(
        "INSERT INTO workspaces"
        " (owner_id, name, description, color, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user["id"], clean, (description or "").strip(),
         (color or "").strip()[:16], now, now),
    )
    db.execute(
        "INSERT OR IGNORE INTO workspace_members"
        " (workspace_id, user_id, role) VALUES (?, ?, 'OWNER')",
        (wid, user["id"]),
    )
    if switch:
        _set_active(user["id"], int(wid))
    row, role = _accessible(user["id"], int(wid))
    return _row_dict(row, active_workspace_id(user), role)


def update_workspace(user, workspace_id: int, name: str | None = None,
                     description: str | None = None,
                     color: str | None = None) -> dict:
    row = _owned(user["id"], workspace_id)
    sets, params = [], []
    if name is not None:
        clean = _clean_name(name)
        _check_duplicate(user["id"], clean, exclude_id=workspace_id)
        sets.append("name = ?")
        params.append(clean)
    if description is not None:
        if len(description) > MAX_DESCRIPTION:
            raise WorkspaceError("Descrição muito longa.", 422)
        sets.append("description = ?")
        params.append(description.strip())
    if color is not None:
        sets.append("color = ?")
        params.append(color.strip()[:16])
    if not sets:
        raise WorkspaceError("Nada para atualizar.", 422)
    sets.append("updated_at = ?")
    params.extend([now_iso(), workspace_id])
    db.execute(
        f"UPDATE workspaces SET {', '.join(sets)} WHERE id = ?", tuple(params))
    fresh, role = _accessible(user["id"], workspace_id)
    return _row_dict(fresh, active_workspace_id(user), role)


def switch_workspace(user, workspace_id: int) -> dict:
    row, role = _accessible(user["id"], workspace_id)
    if row is None:
        raise WorkspaceError("Workspace não encontrado.", 404)
    if row["archived_at"]:
        raise WorkspaceError(
            "Workspace arquivado não pode ficar ativo. Desarquive antes.", 409)
    _set_active(user["id"], workspace_id)
    return _row_dict(row, workspace_id, role)


def archive_workspace(user, workspace_id: int) -> dict:
    row = _owned(user["id"], workspace_id)
    if row["archived_at"]:
        raise WorkspaceError("Este workspace já está arquivado.", 409)
    remaining = db.query_one(
        "SELECT COUNT(*) AS c FROM workspaces WHERE owner_id = ?"
        " AND archived_at IS NULL AND id != ?",
        (user["id"], workspace_id),
    )["c"]
    if int(remaining) == 0:
        raise WorkspaceError(
            "Você precisa de pelo menos um workspace ativo; "
            "crie outro antes de arquivar este.", 409)
    now = now_iso()
    db.execute(
        "UPDATE workspaces SET archived_at = ?, updated_at = ? WHERE id = ?",
        (now, now, workspace_id),
    )
    # Se era o ativo, o ativo passa a ser o próximo não arquivado.
    active_id = active_workspace_id(user)
    fresh, role = _accessible(user["id"], workspace_id)
    return {"workspace": _row_dict(fresh, active_id, role),
            "active_workspace_id": active_id}


def unarchive_workspace(user, workspace_id: int) -> dict:
    row = _owned(user["id"], workspace_id)
    if not row["archived_at"]:
        raise WorkspaceError("Este workspace não está arquivado.", 409)
    _check_duplicate(user["id"], row["name"], exclude_id=workspace_id)
    db.execute(
        "UPDATE workspaces SET archived_at = NULL, updated_at = ? WHERE id = ?",
        (now_iso(), workspace_id),
    )
    fresh, role = _accessible(user["id"], workspace_id)
    return _row_dict(fresh, active_workspace_id(user), role)


def projects_of(user, workspace_id: int) -> list[dict]:
    row, _role = _accessible(user["id"], workspace_id)
    if row is None:
        raise WorkspaceError("Workspace não encontrado.", 404)
    rows = db.query_all(
        "SELECT p.*, (SELECT COUNT(*) FROM project_files f"
        "              WHERE f.project_id = p.id) AS file_count"
        " FROM projects p WHERE p.workspace_id = ? AND p.owner_id = ?"
        " ORDER BY p.updated_at DESC",
        (workspace_id, user["id"]),
    )
    return [{
        "id": r["id"], "name": r["name"], "description": r["description"],
        "workspace_id": r["workspace_id"], "file_count": int(r["file_count"]),
        "created_at": r["created_at"], "updated_at": r["updated_at"],
    } for r in rows]


def move_project(user, workspace_id: int, project_id: int) -> dict:
    """Move um projeto DO usuário para um workspace acessível a ele."""
    row, _role = _accessible(user["id"], workspace_id)
    if row is None:
        raise WorkspaceError("Workspace não encontrado.", 404)
    if row["archived_at"]:
        raise WorkspaceError(
            "Workspace arquivado não recebe projetos. Desarquive antes.", 409)
    project = db.query_one(
        "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
        (project_id, user["id"]),
    )
    if project is None:
        raise WorkspaceError("Projeto não encontrado.", 404)
    db.execute(
        "UPDATE projects SET workspace_id = ?, updated_at = ? WHERE id = ?",
        (workspace_id, now_iso(), project_id),
    )
    return {"project_id": project_id, "workspace_id": workspace_id,
            "previous_workspace_id": project["workspace_id"]}


def search(user, query: str, limit: int = 10) -> dict:
    """Busca projetos/conversas do usuário (command palette, seção 50).

    Só conteúdo do próprio usuário; ``%``/``_`` da consulta são literais.
    """
    ensure_schema()
    q = (query or "").strip()
    if len(q) < 1:
        return {"projects": [], "conversations": [], "workspaces": []}
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%") \
        .replace("_", "\\_") + "%"
    limit = max(1, min(int(limit), 25))
    projects = db.query_all(
        "SELECT id, name, workspace_id, updated_at FROM projects"
        " WHERE owner_id = ? AND (name LIKE ? ESCAPE '\\'"
        "  OR description LIKE ? ESCAPE '\\')"
        " ORDER BY updated_at DESC LIMIT ?",
        (user["id"], like, like, limit),
    )
    conversations = db.query_all(
        "SELECT id, title, workspace_id, project_id, updated_at"
        " FROM conversations WHERE owner_id = ? AND archived = 0"
        " AND title LIKE ? ESCAPE '\\'"
        " ORDER BY updated_at DESC LIMIT ?",
        (user["id"], like, limit),
    )
    workspaces = db.query_all(
        "SELECT id, name FROM workspaces WHERE archived_at IS NULL"
        " AND (owner_id = ? OR id IN (SELECT workspace_id"
        "       FROM workspace_members WHERE user_id = ?))"
        " AND name LIKE ? ESCAPE '\\' ORDER BY id LIMIT ?",
        (user["id"], user["id"], like, limit),
    )
    return {
        "projects": [dict(r) for r in projects],
        "conversations": [dict(r) for r in conversations],
        "workspaces": [dict(r) for r in workspaces],
    }
