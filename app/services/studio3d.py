"""Estúdio 3D (seção 19) + colaboração base (seção 66).

Estúdio 3D: cena JSON validada/normalizada no backend (primitivas,
transformações, materiais, luzes, câmera), salva por usuário com
isolamento, e exportação GLTF 2.0 / OBJ gerada por código (geometria
das primitivas calculada aqui, sem dependência externa). A página
standalone é ``frontend/assets/estudio-3d.html`` (Three.js via CDN).

Colaboração base: convites por e-mail para workspace ou projeto com
papel ``viewer``/``editor``, aceitar/recusar, listar membros, revogar
convite/membro. Mora neste módulo porque esta frente só pode criar os
arquivos listados na tarefa; na integração o coordenador pode mover
para ``app/services/collaboration.py`` sem mudar comportamento.

Permissões (aplicadas nas rotas novas de música e estúdio 3D):
- ``owner``: dono do workspace/projeto — tudo, inclusive convidar/revogar
  e excluir itens.
- ``editor``: lê/baixa/exporta e edita conteúdo (salvar cena, renomear
  faixa); não convida, não revoga, não exclui item do dono.
- ``viewer``: só leitura/download/exportação.
- sem papel: 404 (não vaza existência) nas rotas de item; 403 ao tentar
  escrever com papel insuficiente.

Integração de leitura compartilhada nas rotas existentes (outra frente):
``access_role(user_id, workspace_id, project_id)`` devolve
owner/editor/viewer/None; basta, nas rotas de projetos/artefatos,
trocar o filtro ``owner_id = ?`` por essa checagem (viewer=GET,
editor=GET+PUT/PATCH, owner=tudo). Convite de workspace também grava
em ``workspace_members`` (role VIEWER/EDITOR) para o restante do
sistema enxergar o vínculo; convite de projeto fica em
``collab_members`` com ``project_id > 0`` (0 = workspace inteiro).

Tabelas aditivas/idempotentes criadas por este módulo (padrão
prompt_library/billing), sem tocar app/db.py nesta frente.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import secrets
import struct
from datetime import datetime, timedelta, timezone

from .. import db
from ..security import now_iso
from .quotas import plan_for_user, storage_used_bytes, effective_plan_id

# ---------------------------------------------------------------------------
# Constantes / limites por plano (cota do plano, sem trava global)
# ---------------------------------------------------------------------------

SCENE_LIMITS_BY_PLAN = {"free": 10, "starter": 50, "creator": 200,
                        "pro": 500, "ultra": 2000, "business": 10000}
MEMBER_LIMITS_BY_PLAN = {"free": 3, "starter": 10, "creator": 25,
                         "pro": 50, "ultra": 100, "business": 250}
MAX_OBJECTS = 200
MAX_LIGHTS = 8
MAX_SCENE_BYTES = 512 * 1024
INVITE_TTL_DAYS = 7
ROLES = ("viewer", "editor")
PRIMITIVES = ("box", "sphere", "cylinder", "cone", "torus", "plane")
LIGHT_TYPES = ("ambient", "directional", "point")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS studio3d_scenes ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " owner_id INTEGER NOT NULL REFERENCES users(id),"
    " project_id INTEGER NOT NULL DEFAULT 0,"
    " name TEXT NOT NULL, scene_json TEXT NOT NULL,"
    " size_bytes INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_studio3d_scenes_owner"
    " ON studio3d_scenes(owner_id, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_studio3d_scenes_workspace"
    " ON studio3d_scenes(workspace_id, id)",
    # project_id=0 significa "workspace inteiro" (NULL quebraria o UNIQUE).
    "CREATE TABLE IF NOT EXISTS collab_invites ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " inviter_id INTEGER NOT NULL REFERENCES users(id),"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " project_id INTEGER NOT NULL DEFAULT 0,"
    " email TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'viewer',"
    " token_hash TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',"
    " email_status TEXT NOT NULL DEFAULT 'pending',"
    " accepted_user_id INTEGER, expires_at TEXT NOT NULL,"
    " created_at TEXT NOT NULL, responded_at TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_collab_invites_email"
    " ON collab_invites(email, status)",
    "CREATE INDEX IF NOT EXISTS idx_collab_invites_workspace"
    " ON collab_invites(workspace_id, project_id, status)",
    "CREATE TABLE IF NOT EXISTS collab_members ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " project_id INTEGER NOT NULL DEFAULT 0,"
    " user_id INTEGER NOT NULL REFERENCES users(id),"
    " role TEXT NOT NULL DEFAULT 'viewer',"
    " invited_by INTEGER NOT NULL REFERENCES users(id),"
    " created_at TEXT NOT NULL,"
    " UNIQUE (workspace_id, project_id, user_id))",
    "CREATE INDEX IF NOT EXISTS idx_collab_members_user"
    " ON collab_members(user_id, workspace_id)",
)


def ensure_schema() -> None:
    for statement in _SCHEMA:
        db.execute(statement)


class CollabError(Exception):
    """Erro de colaboração com status HTTP sugerido."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


def capabilities() -> dict:
    return {
        "primitives": list(PRIMITIVES),
        "light_types": list(LIGHT_TYPES),
        "export_formats": ["gltf", "obj"],
        "max_objects": MAX_OBJECTS, "max_lights": MAX_LIGHTS,
        "editor_url": "/assets/estudio-3d.html",
        "collaboration": {
            "roles": list(ROLES),
            "invite_ttl_days": INVITE_TTL_DAYS,
            "targets": ["workspace", "project"],
        },
    }


# ---------------------------------------------------------------------------
# Colaboração: papéis e acesso
# ---------------------------------------------------------------------------

def access_role(user_id: int, workspace_id: int,
                project_id: int = 0) -> str | None:
    """owner/editor/viewer/None para (workspace, projeto opcional)."""
    ensure_schema()
    workspace = db.query_one("SELECT owner_id FROM workspaces WHERE id = ?",
                             (workspace_id,))
    if workspace is None:
        return None
    if workspace["owner_id"] == user_id:
        return "owner"
    if project_id:
        project = db.query_one(
            "SELECT owner_id FROM projects WHERE id = ?", (project_id,))
        if project is not None and project["owner_id"] == user_id:
            return "owner"
    rows = db.query_all(
        "SELECT role FROM collab_members WHERE user_id = ?"
        " AND workspace_id = ? AND (project_id = 0 OR project_id = ?)",
        (user_id, workspace_id, int(project_id or 0)))
    roles = {row["role"] for row in rows}
    if "editor" in roles:
        return "editor"
    if "viewer" in roles:
        return "viewer"
    return None


def can_read(role: str | None) -> bool:
    return role in ("owner", "editor", "viewer")


def can_write(role: str | None) -> bool:
    return role in ("owner", "editor")


def _owned_target(user, workspace_id: int | None,
                  project_id: int | None) -> tuple[int, int]:
    """Resolve e valida alvo do convite; só o dono convida/revoga/lista."""
    if project_id:
        project = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
        if project is None or project["owner_id"] != user["id"]:
            raise CollabError("Projeto não encontrado ou sem permissão "
                              "para gerenciar colaboradores.", 404)
        return int(project["workspace_id"]), int(project["id"])
    if workspace_id:
        workspace = db.query_one("SELECT * FROM workspaces WHERE id = ?",
                                 (workspace_id,))
        if workspace is None or workspace["owner_id"] != user["id"]:
            raise CollabError("Workspace não encontrado ou sem permissão "
                              "para gerenciar colaboradores.", 404)
        return int(workspace["id"]), 0
    row = db.query_one(
        "SELECT id FROM workspaces WHERE owner_id = ? ORDER BY id LIMIT 1",
        (user["id"],))
    return int(row["id"]), 0


def _expire_stale_invites() -> None:
    db.execute(
        "UPDATE collab_invites SET status = 'expired'"
        " WHERE status = 'pending' AND expires_at <= ?", (now_iso(),))


def _invite_dict(row, include_token: str | None = None) -> dict:
    data = {
        "id": row["id"], "email": row["email"], "role": row["role"],
        "status": row["status"], "email_status": row["email_status"],
        "workspace_id": row["workspace_id"],
        "project_id": row["project_id"] or None,
        "inviter_id": row["inviter_id"],
        "expires_at": row["expires_at"], "created_at": row["created_at"],
        "responded_at": row["responded_at"],
    }
    if include_token:
        data["token"] = include_token
    return data


def create_invite(user, email: str, role: str = "viewer",
                  workspace_id: int | None = None,
                  project_id: int | None = None) -> tuple[dict, str]:
    """Cria convite pendente; devolve (convite, token puro p/ link/e-mail).

    O token puro NUNCA é gravado (só o SHA-256) e só aparece nesta
    resposta, para o dono compartilhar o link se o e-mail não sair.
    """
    ensure_schema()
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise CollabError("E-mail do convidado inválido.")
    if role not in ROLES:
        raise CollabError(f"Papel inválido: use {' ou '.join(ROLES)}.")
    if email == user["email"].lower():
        raise CollabError("Você já é o dono; não precisa se convidar.", 409)
    ws_id, proj_id = _owned_target(user, workspace_id, project_id)
    _expire_stale_invites()
    invitee = db.query_one("SELECT id FROM users WHERE email = ?", (email,))
    if invitee is not None and access_role(invitee["id"], ws_id, proj_id):
        raise CollabError("Esta pessoa já tem acesso.", 409)
    pending = db.query_one(
        "SELECT id FROM collab_invites WHERE workspace_id = ?"
        " AND project_id = ? AND email = ? AND status = 'pending'",
        (ws_id, proj_id, email))
    if pending is not None:
        raise CollabError("Já existe convite pendente para este e-mail.", 409)
    plan = plan_for_user(user)
    limit = MEMBER_LIMITS_BY_PLAN.get(effective_plan_id(user), 3)
    members = db.query_one(
        "SELECT COUNT(*) AS c FROM collab_members WHERE workspace_id = ?"
        " AND project_id = ?", (ws_id, proj_id))["c"]
    pendings = db.query_one(
        "SELECT COUNT(*) AS c FROM collab_invites WHERE workspace_id = ?"
        " AND project_id = ? AND status = 'pending'",
        (ws_id, proj_id))["c"]
    if members + pendings >= limit:
        raise CollabError(
            f"Limite de colaboradores do plano {plan['name']} atingido "
            f"({limit} por workspace/projeto).", 429)
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    invite_id = db.execute(
        "INSERT INTO collab_invites (inviter_id, workspace_id, project_id,"
        " email, role, token_hash, status, email_status, expires_at,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', 'pending', ?, ?)",
        (user["id"], ws_id, proj_id, email, role,
         hashlib.sha256(token.encode()).hexdigest(),
         (now + timedelta(days=INVITE_TTL_DAYS)).isoformat(),
         now.isoformat()))
    row = db.query_one("SELECT * FROM collab_invites WHERE id = ?",
                       (invite_id,))
    return _invite_dict(row, include_token=token), token


def set_invite_email_status(invite_id: int, status: str) -> None:
    db.execute("UPDATE collab_invites SET email_status = ? WHERE id = ?",
               (status, invite_id))


def list_invites(user, workspace_id: int | None = None,
                 project_id: int | None = None) -> list[dict]:
    ensure_schema()
    ws_id, proj_id = _owned_target(user, workspace_id, project_id)
    _expire_stale_invites()
    rows = db.query_all(
        "SELECT * FROM collab_invites WHERE workspace_id = ?"
        " AND project_id = ? ORDER BY id DESC", (ws_id, proj_id))
    return [_invite_dict(r) for r in rows]


def list_members(user, workspace_id: int | None = None,
                 project_id: int | None = None) -> dict:
    ensure_schema()
    ws_id, proj_id = _owned_target(user, workspace_id, project_id)
    owner = db.query_one(
        "SELECT u.id, u.email, u.name FROM workspaces w"
        " JOIN users u ON u.id = w.owner_id WHERE w.id = ?", (ws_id,))
    rows = db.query_all(
        "SELECT m.id, m.user_id, m.role, m.created_at, u.email, u.name"
        " FROM collab_members m JOIN users u ON u.id = m.user_id"
        " WHERE m.workspace_id = ? AND m.project_id = ? ORDER BY m.id",
        (ws_id, proj_id))
    return {
        "workspace_id": ws_id, "project_id": proj_id or None,
        "owner": {"user_id": owner["id"], "email": owner["email"],
                  "name": owner["name"], "role": "owner"},
        "members": [dict(r) for r in rows],
    }


def my_pending_invites(user) -> list[dict]:
    ensure_schema()
    _expire_stale_invites()
    rows = db.query_all(
        "SELECT i.*, u.name AS inviter_name, u.email AS inviter_email,"
        " w.name AS workspace_name, p.name AS project_name"
        " FROM collab_invites i"
        " JOIN users u ON u.id = i.inviter_id"
        " JOIN workspaces w ON w.id = i.workspace_id"
        " LEFT JOIN projects p ON p.id = i.project_id"
        " WHERE i.email = ? AND i.status = 'pending' ORDER BY i.id DESC",
        (user["email"].lower(),))
    result = []
    for row in rows:
        data = _invite_dict(row)
        data.update({"inviter_name": row["inviter_name"],
                     "inviter_email": row["inviter_email"],
                     "workspace_name": row["workspace_name"],
                     "project_name": row["project_name"]})
        result.append(data)
    return result


def _pending_invite_for(user, invite_id: int | None,
                        token: str | None):
    _expire_stale_invites()
    if token:
        row = db.query_one(
            "SELECT * FROM collab_invites WHERE token_hash = ?",
            (hashlib.sha256(token.encode()).hexdigest(),))
    else:
        row = db.query_one("SELECT * FROM collab_invites WHERE id = ?",
                           (invite_id,))
    if row is None:
        raise CollabError("Convite não encontrado.", 404)
    if row["email"] != user["email"].lower():
        raise CollabError(
            "Este convite foi enviado para outro e-mail. Entre com a "
            "conta desse e-mail para responder.", 403)
    if row["status"] == "expired":
        raise CollabError("Convite expirado. Peça um novo convite.", 410)
    if row["status"] != "pending":
        raise CollabError(f"Convite já está '{row['status']}'.", 409)
    return row


def respond_invite(user, accept: bool, invite_id: int | None = None,
                   token: str | None = None) -> dict:
    """Aceitar cria o vínculo (e workspace_members se for workspace)."""
    ensure_schema()
    row = _pending_invite_for(user, invite_id, token)
    now = now_iso()
    if not accept:
        db.execute(
            "UPDATE collab_invites SET status = 'declined',"
            " responded_at = ? WHERE id = ?", (now, row["id"]))
        return {"status": "declined", "invite_id": row["id"]}
    db.execute(
        "INSERT INTO collab_members (workspace_id, project_id, user_id,"
        " role, invited_by, created_at) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (workspace_id, project_id, user_id)"
        " DO UPDATE SET role = excluded.role",
        (row["workspace_id"], row["project_id"], user["id"], row["role"],
         row["inviter_id"], now))
    if row["project_id"] == 0:
        db.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role)"
            " VALUES (?, ?, ?)"
            " ON CONFLICT (workspace_id, user_id)"
            " DO UPDATE SET role = excluded.role",
            (row["workspace_id"], user["id"], row["role"].upper()))
    db.execute(
        "UPDATE collab_invites SET status = 'accepted',"
        " accepted_user_id = ?, responded_at = ? WHERE id = ?",
        (user["id"], now, row["id"]))
    return {"status": "accepted", "invite_id": row["id"],
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"] or None, "role": row["role"]}


def revoke_invite(user, invite_id: int) -> dict:
    ensure_schema()
    row = db.query_one("SELECT * FROM collab_invites WHERE id = ?",
                       (invite_id,))
    if row is None or row["inviter_id"] != user["id"]:
        raise CollabError("Convite não encontrado.", 404)
    if row["status"] != "pending":
        raise CollabError(f"Convite já está '{row['status']}'.", 409)
    db.execute("UPDATE collab_invites SET status = 'revoked',"
               " responded_at = ? WHERE id = ?", (now_iso(), invite_id))
    return {"status": "revoked", "invite_id": invite_id}


def revoke_member(user, member_id: int) -> dict:
    ensure_schema()
    row = db.query_one("SELECT * FROM collab_members WHERE id = ?",
                       (member_id,))
    if row is None:
        raise CollabError("Membro não encontrado.", 404)
    # Só o dono do alvo revoga (valida posse; levanta 404 se não for).
    _owned_target(user, row["workspace_id"], row["project_id"] or None)
    db.execute("DELETE FROM collab_members WHERE id = ?", (member_id,))
    if row["project_id"] == 0:
        db.execute(
            "DELETE FROM workspace_members WHERE workspace_id = ?"
            " AND user_id = ? AND role != 'OWNER'",
            (row["workspace_id"], row["user_id"]))
    return {"status": "revoked", "member_id": member_id}


def shared_with_me(user) -> dict:
    ensure_schema()
    rows = db.query_all(
        "SELECT m.workspace_id, m.project_id, m.role, w.name AS"
        " workspace_name, p.name AS project_name, u.email AS owner_email"
        " FROM collab_members m"
        " JOIN workspaces w ON w.id = m.workspace_id"
        " JOIN users u ON u.id = w.owner_id"
        " LEFT JOIN projects p ON p.id = m.project_id"
        " WHERE m.user_id = ? ORDER BY m.id", (user["id"],))
    return {"shared": [{
        "workspace_id": r["workspace_id"],
        "project_id": r["project_id"] or None, "role": r["role"],
        "workspace_name": r["workspace_name"],
        "project_name": r["project_name"],
        "owner_email": r["owner_email"]} for r in rows]}


# ---------------------------------------------------------------------------
# Cena 3D: validação/normalização
# ---------------------------------------------------------------------------

def _num(value, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def _vec3(value, default=(0.0, 0.0, 0.0), low=-100.0, high=100.0):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        value = default
    return [_num(value[i], default[i], low, high) for i in range(3)]


def _color(value, default: str = "#8366ff") -> str:
    text = str(value or "").strip().lower()
    return text if COLOR_RE.match(text) else default


def normalize_scene(raw) -> dict:
    """Valida e normaliza a cena; ValueError com mensagem PT-BR se inválida."""
    if not isinstance(raw, dict):
        raise ValueError("Cena deve ser um objeto JSON.")
    objects_raw = raw.get("objects") or []
    lights_raw = raw.get("lights") or []
    if not isinstance(objects_raw, list) or not isinstance(lights_raw, list):
        raise ValueError("objects e lights devem ser listas.")
    if len(objects_raw) > MAX_OBJECTS:
        raise ValueError(f"Cena acima de {MAX_OBJECTS} objetos.")
    if len(lights_raw) > MAX_LIGHTS:
        raise ValueError(f"Cena acima de {MAX_LIGHTS} luzes.")
    objects = []
    seen_ids = set()
    for index, item in enumerate(objects_raw):
        if not isinstance(item, dict):
            raise ValueError(f"Objeto {index + 1} inválido.")
        kind = str(item.get("type") or "box").lower()
        if kind not in PRIMITIVES:
            raise ValueError(
                f"Tipo de objeto inválido: {kind}. "
                f"Opções: {', '.join(PRIMITIVES)}.")
        obj_id = re.sub(r"[^A-Za-z0-9_-]", "",
                        str(item.get("id") or f"obj-{index + 1}"))[:40]
        if not obj_id or obj_id in seen_ids:
            obj_id = f"obj-{index + 1}"
        seen_ids.add(obj_id)
        material = item.get("material") or {}
        if not isinstance(material, dict):
            material = {}
        objects.append({
            "id": obj_id,
            "type": kind,
            "name": str(item.get("name") or kind)[:80],
            "position": _vec3(item.get("position")),
            "rotation": _vec3(item.get("rotation"), low=-360, high=360),
            "scale": _vec3(item.get("scale"), default=(1, 1, 1),
                           low=0.01, high=50),
            "material": {
                "color": _color(material.get("color")),
                "roughness": _num(material.get("roughness"), 0.55, 0, 1),
                "metalness": _num(material.get("metalness"), 0.1, 0, 1),
                "opacity": _num(material.get("opacity"), 1.0, 0.05, 1),
                "wireframe": bool(material.get("wireframe")),
            },
        })
    lights = []
    for index, item in enumerate(lights_raw):
        if not isinstance(item, dict):
            raise ValueError(f"Luz {index + 1} inválida.")
        kind = str(item.get("type") or "directional").lower()
        if kind not in LIGHT_TYPES:
            raise ValueError(f"Tipo de luz inválido: {kind}.")
        lights.append({
            "id": f"luz-{index + 1}", "type": kind,
            "color": _color(item.get("color"), "#ffffff"),
            "intensity": _num(item.get("intensity"), 1.0, 0, 10),
            "position": _vec3(item.get("position"), default=(5, 8, 5)),
        })
    camera = raw.get("camera") or {}
    if not isinstance(camera, dict):
        camera = {}
    scene = {
        "name": str(raw.get("name") or "Minha cena 3D")[:120],
        "background": _color(raw.get("background"), "#080a10"),
        "objects": objects, "lights": lights,
        "camera": {
            "position": _vec3(camera.get("position"), default=(6, 5, 8)),
            "target": _vec3(camera.get("target")),
        },
    }
    if len(json.dumps(scene).encode()) > MAX_SCENE_BYTES:
        raise ValueError("Cena grande demais para salvar.")
    return scene


def default_scene() -> dict:
    return normalize_scene({
        "name": "Minha cena 3D", "background": "#080a10",
        "objects": [
            {"id": "chao", "type": "plane", "name": "Chão",
             "position": [0, 0, 0], "rotation": [-90, 0, 0],
             "scale": [12, 12, 1],
             "material": {"color": "#141a2e", "roughness": 0.9}},
            {"id": "cubo", "type": "box", "name": "Cubo",
             "position": [0, 0.75, 0], "rotation": [0, 30, 0],
             "scale": [1.5, 1.5, 1.5],
             "material": {"color": "#8366ff", "roughness": 0.35,
                          "metalness": 0.2}},
            {"id": "esfera", "type": "sphere", "name": "Esfera",
             "position": [2.2, 0.7, 0.6], "scale": [1.4, 1.4, 1.4],
             "material": {"color": "#32d5ff", "roughness": 0.2,
                          "metalness": 0.4}},
        ],
        "lights": [
            {"type": "ambient", "color": "#ffffff", "intensity": 0.55},
            {"type": "directional", "color": "#ffffff", "intensity": 1.6,
             "position": [6, 10, 4]},
        ],
        "camera": {"position": [6, 5, 8], "target": [0, 0.7, 0]},
    })


# ---------------------------------------------------------------------------
# Geometria das primitivas (vértices, normais, índices) — tamanho unitário
# ---------------------------------------------------------------------------

def _primitive_geometry(kind: str):
    """(positions, normals, indices) da primitiva centrada na origem."""
    if kind == "box":
        faces = [  # (normal, 4 cantos CCW vistos de fora)
            ((0, 0, 1), [(-.5, -.5, .5), (.5, -.5, .5), (.5, .5, .5), (-.5, .5, .5)]),
            ((0, 0, -1), [(.5, -.5, -.5), (-.5, -.5, -.5), (-.5, .5, -.5), (.5, .5, -.5)]),
            ((1, 0, 0), [(.5, -.5, .5), (.5, -.5, -.5), (.5, .5, -.5), (.5, .5, .5)]),
            ((-1, 0, 0), [(-.5, -.5, -.5), (-.5, -.5, .5), (-.5, .5, .5), (-.5, .5, -.5)]),
            ((0, 1, 0), [(-.5, .5, .5), (.5, .5, .5), (.5, .5, -.5), (-.5, .5, -.5)]),
            ((0, -1, 0), [(-.5, -.5, -.5), (.5, -.5, -.5), (.5, -.5, .5), (-.5, -.5, .5)]),
        ]
        positions, normals, indices = [], [], []
        for normal, corners in faces:
            base = len(positions)
            positions.extend(corners)
            normals.extend([normal] * 4)
            indices.extend([base, base + 1, base + 2,
                            base, base + 2, base + 3])
        return positions, normals, indices
    if kind == "plane":
        positions = [(-.5, -.5, 0), (.5, -.5, 0), (.5, .5, 0), (-.5, .5, 0)]
        return positions, [(0, 0, 1)] * 4, [0, 1, 2, 0, 2, 3]
    if kind == "sphere":
        return _lathe(lambda v: (0.5 * math.sin(math.pi * v),
                                 0.5 * math.cos(math.pi * v)), 18, 24)
    if kind == "cylinder":
        return _cylinder(top_radius=0.5, bottom_radius=0.5)
    if kind == "cone":
        return _cylinder(top_radius=0.0, bottom_radius=0.5)
    if kind == "torus":
        return _torus()
    raise ValueError(f"Primitiva desconhecida: {kind}")


def _lathe(profile, rows: int, cols: int):
    positions, normals, indices = [], [], []
    for i in range(rows + 1):
        v = i / rows
        radius, y = profile(v)
        for j in range(cols + 1):
            theta = 2 * math.pi * j / cols
            x, z = radius * math.cos(theta), radius * math.sin(theta)
            positions.append((x, y, z))
            length = math.sqrt(x * x + y * y + z * z) or 1.0
            normals.append((x / length, y / length, z / length))
    for i in range(rows):
        for j in range(cols):
            a = i * (cols + 1) + j
            b = a + cols + 1
            indices.extend([a, b, a + 1, b, b + 1, a + 1])
    return positions, normals, indices


def _cylinder(top_radius: float, bottom_radius: float, cols: int = 24):
    positions, normals, indices = [], [], []
    slope = bottom_radius - top_radius  # inclinação da lateral (cone)
    for j in range(cols + 1):
        theta = 2 * math.pi * j / cols
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        positions.append((bottom_radius * cos_t, -0.5,
                          bottom_radius * sin_t))
        positions.append((top_radius * cos_t, 0.5, top_radius * sin_t))
        nx, ny, nz = cos_t, slope, sin_t
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        normals.extend([(nx / length, ny / length, nz / length)] * 2)
    for j in range(cols):
        a = j * 2
        indices.extend([a, a + 2, a + 1, a + 1, a + 2, a + 3])
    # Tampas (leque) quando há raio.
    for radius, y, sign in ((bottom_radius, -0.5, -1), (top_radius, 0.5, 1)):
        if radius <= 0:
            continue
        center = len(positions)
        positions.append((0, y, 0))
        normals.append((0, sign, 0))
        ring = []
        for j in range(cols):
            theta = 2 * math.pi * j / cols
            ring.append(len(positions))
            positions.append((radius * math.cos(theta), y,
                              radius * math.sin(theta)))
            normals.append((0, sign, 0))
        for j in range(cols):
            a, b = ring[j], ring[(j + 1) % cols]
            indices.extend([center, a, b] if sign > 0 else [center, b, a])
    return positions, normals, indices


def _torus(rows: int = 14, cols: int = 28, ring: float = 0.34,
           tube: float = 0.16):
    positions, normals, indices = [], [], []
    for i in range(rows + 1):
        phi = 2 * math.pi * i / rows
        for j in range(cols + 1):
            theta = 2 * math.pi * j / cols
            cx, cz = ring * math.cos(theta), ring * math.sin(theta)
            x = cx + tube * math.cos(phi) * math.cos(theta)
            y = tube * math.sin(phi)
            z = cz + tube * math.cos(phi) * math.sin(theta)
            positions.append((x, y, z))
            normals.append(((x - cx) / tube, y / tube, (z - cz) / tube))
    for i in range(rows):
        for j in range(cols):
            a = i * (cols + 1) + j
            b = a + cols + 1
            indices.extend([a, b, a + 1, b, b + 1, a + 1])
    return positions, normals, indices


def _rotation_matrix(rotation_deg):
    rx, ry, rz = (math.radians(v) for v in rotation_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # R = Rz * Ry * Rx (ordem XYZ intrínseca, igual ao Three.js 'XYZ'
    # para fins práticos de exportação; documentado no relatório).
    return (
        (cy * cz, cz * sx * sy - cx * sz, cx * cz * sy + sx * sz),
        (cy * sz, cx * cz + sx * sy * sz, cx * sy * sz - cz * sx),
        (-sy, cy * sx, cx * cy),
    )


def _apply(matrix, vec):
    return tuple(sum(matrix[r][c] * vec[c] for c in range(3))
                 for r in range(3))


def _transformed(obj):
    """Posições/normais no espaço da cena (escala -> rotação -> translação)."""
    positions, normals, indices = _primitive_geometry(obj["type"])
    matrix = _rotation_matrix(obj["rotation"])
    scale, pos = obj["scale"], obj["position"]
    world_pos, world_norm = [], []
    for vertex, normal in zip(positions, normals):
        scaled = tuple(vertex[i] * scale[i] for i in range(3))
        rotated = _apply(matrix, scaled)
        world_pos.append(tuple(rotated[i] + pos[i] for i in range(3)))
        # Normal: inversa-transposta da escala, depois rotação.
        n_scaled = tuple(normal[i] / scale[i] for i in range(3))
        n_rotated = _apply(matrix, n_scaled)
        length = math.sqrt(sum(c * c for c in n_rotated)) or 1.0
        world_norm.append(tuple(c / length for c in n_rotated))
    return world_pos, world_norm, indices


def _hex_to_rgb(color: str):
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


# ---------------------------------------------------------------------------
# Exportação OBJ e GLTF (por código)
# ---------------------------------------------------------------------------

def export_obj(scene: dict) -> str:
    scene = normalize_scene(scene)
    lines = [f"# Pandora Astra — Estúdio 3D: {scene['name']}",
             "# Exportado por código (OBJ, Y-up). Cores nos comentários"
             " de material; OBJ não carrega cor sem arquivo .mtl."]
    offset = 1
    for obj in scene["objects"]:
        positions, normals, indices = _transformed(obj)
        material = obj["material"]
        lines.append(f"o {obj['id']}")
        lines.append(f"# material color={material['color']}"
                     f" roughness={material['roughness']}"
                     f" metalness={material['metalness']}"
                     f" opacity={material['opacity']}")
        lines.extend(f"v {x:.6f} {y:.6f} {z:.6f}" for x, y, z in positions)
        lines.extend(f"vn {x:.6f} {y:.6f} {z:.6f}" for x, y, z in normals)
        for i in range(0, len(indices), 3):
            a, b, c = (indices[i + k] + offset for k in range(3))
            lines.append(f"f {a}//{a} {b}//{b} {c}//{c}")
        offset += len(positions)
    return "\n".join(lines) + "\n"


def _euler_to_quaternion(rotation_deg):
    rx, ry, rz = (math.radians(v) / 2 for v in rotation_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # q = qz * qy * qx (mesma ordem de _rotation_matrix)
    return [
        sx * cy * cz - cx * sy * sz,
        cx * sy * cz + sx * cy * sz,
        cx * cy * sz - sx * sy * cz,
        cx * cy * cz + sx * sy * sz,
    ]


def export_gltf(scene: dict) -> dict:
    """glTF 2.0 JSON com buffer embutido (data URI), nós com TRS."""
    scene = normalize_scene(scene)
    buffer = bytearray()
    buffer_views, accessors, meshes, materials, nodes = [], [], [], [], []

    def add_view(data: bytes, target: int) -> int:
        while len(buffer) % 4:
            buffer.append(0)
        offset = len(buffer)
        buffer.extend(data)
        buffer_views.append({"buffer": 0, "byteOffset": offset,
                             "byteLength": len(data), "target": target})
        return len(buffer_views) - 1

    for obj in scene["objects"]:
        positions, normals, indices = _primitive_geometry(obj["type"])
        pos_data = b"".join(struct.pack("<3f", *p) for p in positions)
        norm_data = b"".join(struct.pack("<3f", *n) for n in normals)
        idx_data = b"".join(struct.pack("<I", i) for i in indices)
        pos_view = add_view(pos_data, 34962)
        norm_view = add_view(norm_data, 34962)
        idx_view = add_view(idx_data, 34963)
        mins = [min(p[i] for p in positions) for i in range(3)]
        maxs = [max(p[i] for p in positions) for i in range(3)]
        accessors.append({"bufferView": pos_view, "componentType": 5126,
                          "count": len(positions), "type": "VEC3",
                          "min": mins, "max": maxs})
        accessors.append({"bufferView": norm_view, "componentType": 5126,
                          "count": len(normals), "type": "VEC3"})
        accessors.append({"bufferView": idx_view, "componentType": 5125,
                          "count": len(indices), "type": "SCALAR"})
        material = obj["material"]
        red, green, blue = _hex_to_rgb(material["color"])
        gltf_material = {
            "name": obj["id"],
            "pbrMetallicRoughness": {
                "baseColorFactor": [red, green, blue, material["opacity"]],
                "metallicFactor": material["metalness"],
                "roughnessFactor": material["roughness"],
            },
            "doubleSided": obj["type"] == "plane",
        }
        if material["opacity"] < 1:
            gltf_material["alphaMode"] = "BLEND"
        materials.append(gltf_material)
        meshes.append({"name": obj["name"], "primitives": [{
            "attributes": {"POSITION": len(accessors) - 3,
                           "NORMAL": len(accessors) - 2},
            "indices": len(accessors) - 1,
            "material": len(materials) - 1,
            "mode": 4,
        }]})
        nodes.append({
            "name": obj["name"], "mesh": len(meshes) - 1,
            "translation": obj["position"],
            "rotation": _euler_to_quaternion(obj["rotation"]),
            "scale": obj["scale"],
        })

    extensions = {}
    punctual = []
    for light in scene["lights"]:
        if light["type"] == "ambient":
            continue  # glTF não tem luz ambiente; fica só no editor
        punctual.append({
            "name": light["id"], "type": light["type"],
            "color": list(_hex_to_rgb(light["color"])),
            "intensity": light["intensity"],
        })
        node = {"name": light["id"],
                "extensions": {"KHR_lights_punctual":
                               {"light": len(punctual) - 1}}}
        if light["type"] == "point":
            node["translation"] = light["position"]
        nodes.append(node)
    if punctual:
        extensions["KHR_lights_punctual"] = {"lights": punctual}

    gltf = {
        "asset": {"version": "2.0",
                  "generator": "Pandora Astra Estúdio 3D (export por código)"},
        "scene": 0,
        "scenes": [{"name": scene["name"],
                    "nodes": list(range(len(nodes)))}],
        "nodes": nodes, "meshes": meshes, "materials": materials,
        "accessors": accessors, "bufferViews": buffer_views,
        "buffers": [{
            "byteLength": len(buffer),
            "uri": "data:application/octet-stream;base64,"
                   + base64.b64encode(bytes(buffer)).decode(),
        }],
    }
    if extensions:
        gltf["extensionsUsed"] = list(extensions)
        gltf["extensions"] = extensions
    return gltf


# ---------------------------------------------------------------------------
# Persistência de cenas (isolamento + colaboração)
# ---------------------------------------------------------------------------

def scenes_used_bytes(owner_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM studio3d_scenes"
        " WHERE owner_id = ?", (owner_id,))
    return int(row["total"])


def scene_dict(row, access: str | None = None,
               include_scene: bool = True) -> dict:
    data = {
        "id": row["id"], "name": row["name"], "owner_id": row["owner_id"],
        "workspace_id": row["workspace_id"],
        "project_id": row["project_id"] or None,
        "size_bytes": row["size_bytes"], "access_role": access,
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if include_scene:
        data["scene"] = json.loads(row["scene_json"])
    return data


def get_scene_row(scene_id: int):
    ensure_schema()
    return db.query_one("SELECT * FROM studio3d_scenes WHERE id = ?",
                        (scene_id,))


def create_scene(user, workspace_id: int, raw_scene,
                 project_id: int = 0) -> dict:
    ensure_schema()
    scene = normalize_scene(raw_scene)
    if project_id:
        project = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
        if project is None or not can_write(
                access_role(user["id"], project["workspace_id"], project_id)):
            raise CollabError("Projeto não encontrado ou sem permissão "
                              "de edição.", 404)
        workspace_id = int(project["workspace_id"])
    plan = plan_for_user(user)
    limit = SCENE_LIMITS_BY_PLAN.get(effective_plan_id(user), 10)
    count = db.query_one(
        "SELECT COUNT(*) AS c FROM studio3d_scenes WHERE owner_id = ?",
        (user["id"],))["c"]
    if count >= limit:
        raise CollabError(
            f"Limite de cenas 3D do plano {plan['name']} atingido "
            f"({limit} cenas).", 429)
    encoded = json.dumps(scene, ensure_ascii=False)
    if (storage_used_bytes(user["id"]) + scenes_used_bytes(user["id"])
            + len(encoded.encode()) > plan["storage_bytes"]):
        raise CollabError(
            f"Limite de armazenamento do plano {plan['name']} atingido.",
            429)
    now = now_iso()
    scene_id = db.execute(
        "INSERT INTO studio3d_scenes (workspace_id, owner_id, project_id,"
        " name, scene_json, size_bytes, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, user["id"], int(project_id or 0), scene["name"],
         encoded, len(encoded.encode()), now, now))
    return scene_dict(get_scene_row(scene_id), access="owner")


def update_scene(user, scene_id: int, raw_scene) -> dict:
    row = get_scene_row(scene_id)
    if row is None:
        raise CollabError("Cena não encontrada.", 404)
    role = access_role(user["id"], row["workspace_id"], row["project_id"])
    if not can_read(role):
        raise CollabError("Cena não encontrada.", 404)
    if not can_write(role):
        raise CollabError("Seu papel é viewer: só leitura nesta cena.", 403)
    scene = normalize_scene(raw_scene)
    encoded = json.dumps(scene, ensure_ascii=False)
    db.execute(
        "UPDATE studio3d_scenes SET name = ?, scene_json = ?,"
        " size_bytes = ?, updated_at = ? WHERE id = ?",
        (scene["name"], encoded, len(encoded.encode()), now_iso(), scene_id))
    return scene_dict(get_scene_row(scene_id), access=role)


def delete_scene(user, scene_id: int) -> None:
    row = get_scene_row(scene_id)
    if row is None or row["owner_id"] != user["id"]:
        # Editor/viewer não exclui item do dono; sem acesso nem confirma.
        if row is not None and can_read(access_role(
                user["id"], row["workspace_id"], row["project_id"])):
            raise CollabError("Só o dono pode excluir esta cena.", 403)
        raise CollabError("Cena não encontrada.", 404)
    db.execute("DELETE FROM studio3d_scenes WHERE id = ?", (scene_id,))


def list_scenes(user) -> dict:
    """Cenas próprias + compartilhadas comigo (workspace/projeto)."""
    ensure_schema()
    own = db.query_all(
        "SELECT * FROM studio3d_scenes WHERE owner_id = ?"
        " ORDER BY updated_at DESC", (user["id"],))
    shared = db.query_all(
        "SELECT s.* FROM studio3d_scenes s"
        " JOIN collab_members m ON m.user_id = ?"
        "  AND m.workspace_id = s.workspace_id"
        "  AND (m.project_id = 0 OR m.project_id = s.project_id)"
        " WHERE s.owner_id != ? GROUP BY s.id ORDER BY s.updated_at DESC",
        (user["id"], user["id"]))
    return {
        "scenes": [scene_dict(r, "owner", include_scene=False)
                   for r in own],
        "shared_scenes": [
            scene_dict(r, access_role(user["id"], r["workspace_id"],
                                      r["project_id"]),
                       include_scene=False) for r in shared],
    }
