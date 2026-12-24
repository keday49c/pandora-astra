"""Biblioteca de prompts do usuário (v0.8): CRUD isolado por dono.

Categorias livres, tags, favoritos e contador de uso. A tabela é criada
de forma aditiva e idempotente por este módulo (CREATE TABLE IF NOT
EXISTS) para não exigir alteração em app/db.py nesta frente; o
coordenador pode mover o DDL para o SCHEMA de db.py na integração —
o comportamento é o mesmo.

Cotas (backend, por plano, sem trava global):
- itens: teto por plano (ITEM_LIMITS_BY_PLAN);
- armazenamento: bytes dos prompts contam junto do uso já medido por
  services.quotas.storage_used_bytes contra plans.storage_bytes.
Estourar qualquer uma levanta PromptQuotaExceeded (HTTP 429 no router).
"""
from __future__ import annotations

import json

from .. import db
from ..security import now_iso
from .quotas import plan_for_user, storage_used_bytes, effective_plan_id

MAX_TITLE_CHARS = 160
MAX_CONTENT_CHARS = 20_000
MAX_CATEGORY_CHARS = 60
MAX_TAGS = 10
MAX_TAG_CHARS = 40
DEFAULT_CATEGORY = "geral"

ITEM_LIMITS_BY_PLAN = {
    "free": 50,
    "starter": 200,
    "creator": 1_000,
    "pro": 2_500,
    "ultra": 5_000,
    "business": 10_000,
}
DEFAULT_ITEM_LIMIT = 50

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS prompt_library ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " owner_id INTEGER NOT NULL REFERENCES users(id),"
    " title TEXT NOT NULL,"
    " content TEXT NOT NULL,"
    " category TEXT NOT NULL DEFAULT 'geral',"
    " tags TEXT NOT NULL DEFAULT '[]',"
    " favorite INTEGER NOT NULL DEFAULT 0,"
    " use_count INTEGER NOT NULL DEFAULT 0,"
    " size_bytes INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL,"
    " updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_prompt_library_owner"
    " ON prompt_library(owner_id, favorite, updated_at)",
)


class PromptNotFound(Exception):
    pass


class PromptQuotaExceeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def ensure_schema() -> None:
    for statement in _SCHEMA:
        db.execute(statement)


def _clean_title(title: str) -> str:
    clean = (title or "").strip()
    if not clean:
        raise ValueError("Título do prompt é obrigatório.")
    if len(clean) > MAX_TITLE_CHARS:
        raise ValueError(f"Título acima de {MAX_TITLE_CHARS} caracteres.")
    return clean


def _clean_content(content: str) -> str:
    clean = (content or "").strip()
    if not clean:
        raise ValueError("Conteúdo do prompt é obrigatório.")
    if len(clean) > MAX_CONTENT_CHARS:
        raise ValueError(
            f"Prompt acima de {MAX_CONTENT_CHARS} caracteres.")
    return clean


def _clean_category(category: str | None) -> str:
    clean = (category or "").strip().lower() or DEFAULT_CATEGORY
    if len(clean) > MAX_CATEGORY_CHARS:
        raise ValueError(
            f"Categoria acima de {MAX_CATEGORY_CHARS} caracteres.")
    return clean


def _clean_tags(tags) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = [t for t in tags.split(",")]
    cleaned: list[str] = []
    for tag in tags:
        value = str(tag).strip().lower()
        if value and value not in cleaned:
            if len(value) > MAX_TAG_CHARS:
                raise ValueError(
                    f"Tag acima de {MAX_TAG_CHARS} caracteres.")
            cleaned.append(value)
    if len(cleaned) > MAX_TAGS:
        raise ValueError(f"Máximo de {MAX_TAGS} tags por prompt.")
    return cleaned


def _size_bytes(title: str, content: str, category: str,
                tags: list[str]) -> int:
    return len((title + content + category
                + json.dumps(tags, ensure_ascii=False)).encode("utf-8"))


def item_limit_for(user) -> int:
    return ITEM_LIMITS_BY_PLAN.get(effective_plan_id(user), DEFAULT_ITEM_LIMIT)


def prompts_bytes(user_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT COALESCE(SUM(size_bytes), 0) AS total"
        " FROM prompt_library WHERE owner_id = ?", (user_id,))
    return int(row["total"])


def usage(user) -> dict:
    ensure_schema()
    plan = plan_for_user(user)
    row = db.query_one(
        "SELECT COUNT(*) AS items,"
        " COALESCE(SUM(size_bytes), 0) AS bytes,"
        " COALESCE(SUM(favorite), 0) AS favorites"
        " FROM prompt_library WHERE owner_id = ?", (user["id"],))
    return {
        "plan_id": effective_plan_id(user),
        "items": int(row["items"]),
        "favorites": int(row["favorites"]),
        "item_limit": item_limit_for(user),
        "prompts_bytes": int(row["bytes"]),
        "storage_used_bytes": storage_used_bytes(user["id"])
        + int(row["bytes"]),
        "storage_limit_bytes": int(plan["storage_bytes"]),
    }


def _check_quotas(user, additional_bytes: int, *, new_item: bool) -> None:
    ensure_schema()
    plan = plan_for_user(user)
    if new_item:
        row = db.query_one(
            "SELECT COUNT(*) AS total FROM prompt_library"
            " WHERE owner_id = ?", (user["id"],))
        limit = item_limit_for(user)
        if int(row["total"]) >= limit:
            raise PromptQuotaExceeded(
                f"Limite de {limit} prompts do plano {plan['name']} "
                "atingido. Exclua um prompt ou faça upgrade.")
    used = storage_used_bytes(user["id"]) + prompts_bytes(user["id"])
    if used + additional_bytes > int(plan["storage_bytes"]):
        raise PromptQuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido.")


def _to_dict(row) -> dict:
    try:
        tags = json.loads(row["tags"] or "[]")
    except ValueError:
        tags = []
    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"],
        "category": row["category"],
        "tags": tags,
        "favorite": bool(row["favorite"]),
        "use_count": row["use_count"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _own(user_id: int, prompt_id: int):
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM prompt_library WHERE id = ? AND owner_id = ?",
        (prompt_id, user_id))
    if row is None:
        raise PromptNotFound("Prompt não encontrado.")
    return row


def create_prompt(user, workspace_id: int, *, title: str, content: str,
                  category: str | None = None, tags=None,
                  favorite: bool = False) -> dict:
    title = _clean_title(title)
    content = _clean_content(content)
    category = _clean_category(category)
    tags = _clean_tags(tags)
    size = _size_bytes(title, content, category, tags)
    _check_quotas(user, size, new_item=True)
    now = now_iso()
    prompt_id = db.execute(
        "INSERT INTO prompt_library"
        " (workspace_id, owner_id, title, content, category, tags,"
        "  favorite, use_count, size_bytes, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
        (workspace_id, user["id"], title, content, category,
         json.dumps(tags, ensure_ascii=False), 1 if favorite else 0,
         size, now, now))
    return _to_dict(_own(user["id"], prompt_id))


def list_prompts(user_id: int, *, category: str | None = None,
                 favorite: bool | None = None,
                 q: str | None = None) -> list[dict]:
    ensure_schema()
    sql = "SELECT * FROM prompt_library WHERE owner_id = ?"
    params: list = [user_id]
    if category:
        sql += " AND category = ?"
        params.append(category.strip().lower())
    if favorite is not None:
        sql += " AND favorite = ?"
        params.append(1 if favorite else 0)
    if q:
        sql += " AND (title LIKE ? OR content LIKE ? OR tags LIKE ?)"
        like = f"%{q.strip()}%"
        params.extend([like, like, like])
    sql += " ORDER BY favorite DESC, updated_at DESC, id DESC"
    return [_to_dict(r) for r in db.query_all(sql, tuple(params))]


def get_prompt(user_id: int, prompt_id: int) -> dict:
    return _to_dict(_own(user_id, prompt_id))


def update_prompt(user, prompt_id: int, *, title=None, content=None,
                  category=None, tags=None, favorite=None) -> dict:
    row = _own(user["id"], prompt_id)
    new_title = _clean_title(title) if title is not None else row["title"]
    new_content = (_clean_content(content) if content is not None
                   else row["content"])
    new_category = (_clean_category(category) if category is not None
                    else row["category"])
    new_tags = (_clean_tags(tags) if tags is not None
                else json.loads(row["tags"] or "[]"))
    new_favorite = (row["favorite"] if favorite is None
                    else (1 if favorite else 0))
    new_size = _size_bytes(new_title, new_content, new_category, new_tags)
    _check_quotas(user, new_size - int(row["size_bytes"]), new_item=False)
    db.execute(
        "UPDATE prompt_library SET title = ?, content = ?, category = ?,"
        " tags = ?, favorite = ?, size_bytes = ?, updated_at = ?"
        " WHERE id = ? AND owner_id = ?",
        (new_title, new_content, new_category,
         json.dumps(new_tags, ensure_ascii=False), new_favorite, new_size,
         now_iso(), prompt_id, user["id"]))
    return _to_dict(_own(user["id"], prompt_id))


def delete_prompt(user_id: int, prompt_id: int) -> None:
    _own(user_id, prompt_id)
    db.execute(
        "DELETE FROM prompt_library WHERE id = ? AND owner_id = ?",
        (prompt_id, user_id))


def toggle_favorite(user_id: int, prompt_id: int) -> dict:
    row = _own(user_id, prompt_id)
    db.execute(
        "UPDATE prompt_library SET favorite = ?, updated_at = ?"
        " WHERE id = ? AND owner_id = ?",
        (0 if row["favorite"] else 1, now_iso(), prompt_id, user_id))
    return _to_dict(_own(user_id, prompt_id))


def record_use(user_id: int, prompt_id: int) -> dict:
    """Marca uso (contador real) e devolve o prompt p/ inserir no chat."""
    _own(user_id, prompt_id)
    db.execute(
        "UPDATE prompt_library SET use_count = use_count + 1,"
        " updated_at = ? WHERE id = ? AND owner_id = ?",
        (now_iso(), prompt_id, user_id))
    return _to_dict(_own(user_id, prompt_id))


def categories(user_id: int) -> list[dict]:
    ensure_schema()
    rows = db.query_all(
        "SELECT category, COUNT(*) AS items FROM prompt_library"
        " WHERE owner_id = ? GROUP BY category ORDER BY items DESC, category",
        (user_id,))
    return [{"category": r["category"], "items": int(r["items"])}
            for r in rows]
