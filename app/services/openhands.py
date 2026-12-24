"""OpenHands da Pandora Astra (Frente C) — experiência, não motor novo.

O motor de geração/edição continua sendo o Builder existente
(``services/builder.py``: IA real ou template rotulado, arquivos reais,
preview isolado, checkpoints, ZIP) e o executável continua sendo
``services/executable.py`` (seletor .exe/.apk/.app). Este módulo só
organiza a experiência OpenHands por cima deles:

- sessões próprias com chat próprio (tabelas ``openhands_*``),
  separadas das conversas do chat principal;
- árvore de arquivos do projeto da sessão;
- log de eventos da sessão (etapas reais dos jobs);
- terminal SEGURO: comandos de leitura interpretados aqui, sem
  shell, sem subprocesso e sem executar código do usuário no
  servidor — ``help``, ``ls``/``tree``, ``status``, ``cota``,
  ``checkpoints``, ``preview``, ``zip``. Qualquer outra coisa é
  recusada com explicação, nunca executada;
- visão honesta do arsenal da VM (CPU/RAM/GPU medidos pelo governor)
  sem trava global: os tetos adaptativos organizam a fila e as
  cotas por usuário/plano continuam no backend (services/quotas.py).
"""
from __future__ import annotations

from .. import db
from ..security import now_iso
from . import builder as builder_service

KINDS = builder_service.KINDS
KIND_LABELS = {
    "code": "Programa / sistema",
    "site": "Site",
    "game": "Jogo 2D",
    "game3d": "Jogo 3D",
    "document": "Documento",
}
MAX_EVENTS_PER_SESSION = 500
TERMINAL_COMMANDS = ("help", "ls", "tree", "status", "cota",
                     "checkpoints", "preview", "zip")


def session_dict(row) -> dict:
    project = None
    if row["project_id"]:
        prow = db.query_one(
            "SELECT id, name, kind FROM projects WHERE id = ?",
            (row["project_id"],))
        if prow is not None:
            project = {"id": prow["id"], "name": prow["name"],
                       "kind": prow["kind"]}
    counts = db.query_one(
        "SELECT (SELECT COUNT(*) FROM openhands_messages"
        "         WHERE session_id = ?) AS messages,"
        "       (SELECT COUNT(*) FROM project_files"
        "         WHERE project_id = ?) AS files",
        (row["id"], row["project_id"] or -1))
    return {
        "id": row["id"],
        "title": row["title"],
        "kind": row["kind"],
        "kind_label": KIND_LABELS.get(row["kind"], row["kind"]),
        "status": row["status"],
        "project_id": row["project_id"],
        "project": project,
        "last_job_id": row["last_job_id"],
        "message_count": int(counts["messages"]) if counts else 0,
        "file_count": int(counts["files"]) if counts else 0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "preview_url": (f"/api/v1/projects/{row['project_id']}/preview/"
                        if row["project_id"] else None),
        "download_url": (f"/api/v1/projects/{row['project_id']}/download.zip"
                         if row["project_id"] else None),
        "editor_url": (f"/api/v1/projects/{row['project_id']}"
                       if row["project_id"] else None),
    }


def add_message(session_id: int, role: str, content: str,
                job_id: int | None = None) -> int:
    now = now_iso()
    message_id = db.execute(
        "INSERT INTO openhands_messages"
        " (session_id, role, content, job_id, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (session_id, role, content[:8000], job_id, now))
    db.execute(
        "UPDATE openhands_sessions SET updated_at = ? WHERE id = ?",
        (now, session_id))
    return message_id


def add_event(session_id: int, message: str, *, level: str = "info",
              job_id: int | None = None) -> int:
    event_id = db.execute(
        "INSERT INTO openhands_events"
        " (session_id, job_id, level, message, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (session_id, job_id, level, message[:1000], now_iso()))
    # Log limitado por sessão (não é trava de uso: só poda o histórico
    # antigo para a tabela não crescer sem fim com comandos repetidos).
    db.execute(
        "DELETE FROM openhands_events WHERE session_id = ? AND id NOT IN"
        " (SELECT id FROM openhands_events WHERE session_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (session_id, session_id, MAX_EVENTS_PER_SESSION))
    return event_id


def file_tree(project_id: int | None) -> dict:
    """Árvore de arquivos do projeto (pastas a partir dos caminhos)."""
    if not project_id:
        return {"files": [], "tree": [], "total_bytes": 0}
    rows = db.query_all(
        "SELECT id, path, size_bytes,"
        " storage_path IS NOT NULL AS is_upload, updated_at"
        " FROM project_files WHERE project_id = ? ORDER BY path",
        (project_id,))
    files = [dict(r) for r in rows]
    root: dict = {"name": "", "type": "folder", "children": []}
    folders: dict[str, dict] = {"": root}
    for f in files:
        parts = f["path"].split("/")
        parent_path = ""
        for part in parts[:-1]:
            path = f"{parent_path}/{part}" if parent_path else part
            if path not in folders:
                node = {"name": part, "type": "folder", "path": path,
                        "children": []}
                folders[parent_path]["children"].append(node)
                folders[path] = node
            parent_path = path
        folders[parent_path]["children"].append({
            "name": parts[-1], "type": "file", "path": f["path"],
            "id": f["id"], "size_bytes": f["size_bytes"],
            "is_upload": bool(f["is_upload"]),
        })

    def sort_nodes(nodes):
        nodes.sort(key=lambda n: (n["type"] != "folder",
                                  n["name"].lower()))
        for n in nodes:
            if n["type"] == "folder":
                sort_nodes(n["children"])
    sort_nodes(root["children"])
    return {
        "files": files,
        "tree": root["children"],
        "total_bytes": sum(f["size_bytes"] for f in files),
    }


def machine_overview(settings) -> dict:
    """Arsenal real da VM medido pelo governor (sem caminho/segredo)."""
    from . import governor
    measured = governor.measure(settings.data_dir)
    gpu = measured.get("gpu")
    return {
        "cpu_logical": measured["cpu_logical"],
        "ram_total_bytes": measured["ram_total_bytes"],
        "ram_free_bytes": measured["ram_free_bytes"],
        "ram_free_ratio": measured["ram_free_ratio"],
        "pressure": measured["pressure"],
        "concurrency_limits": measured["concurrency_limits"],
        "queues": measured["queues"],
        "gpu": ({"name": gpu["name"],
                 "vram_total_mb": gpu["vram_total_mb"],
                 "vram_used_mb": gpu["vram_used_mb"],
                 "util_percent": gpu["util_percent"]} if gpu else None),
        "note": ("Geração usa a IA da Pandora Astra e a fila adaptativa "
                 "de CPU/RAM da VM; builds de executável rodam na CPU "
                 "da VM e a GPU atende os módulos de imagem/vídeo. "
                 "Sem trava global: a fila organiza, a cota é a do "
                 "seu plano."),
    }


def run_terminal(session_row, command: str, *, quota: dict) -> dict:
    """Terminal seguro: só leitura, interpretado, sem shell/subprocesso.

    Retorna {command, output, ok}. Comando fora da lista é recusado
    (ok=False) e NADA é executado no servidor.
    """
    raw = (command or "").strip()
    verb = raw.split()[0].lower() if raw else ""
    project_id = session_row["project_id"]
    tree = file_tree(project_id)

    if verb in ("help", "ajuda", "?"):
        output = (
            "Comandos seguros do terminal OpenHands (somente leitura, "
            "nada roda no servidor):\n"
            "  help         esta ajuda\n"
            "  ls / tree    árvore de arquivos do projeto\n"
            "  status       estado da sessão e do projeto\n"
            "  cota         gerações usadas hoje x limite do plano\n"
            "  checkpoints  pontos de restauração do projeto\n"
            "  preview      endereço do preview isolado\n"
            "  zip          endereço para baixar o ZIP\n"
            "Para criar/alterar código, descreva no chat da sessão.")
        return {"command": raw, "output": output, "ok": True}

    if verb in ("ls", "tree", "arquivos"):
        if not project_id:
            output = ("Sessão ainda sem projeto. Descreva o que quer "
                      "criar no chat e os arquivos aparecem aqui.")
        elif not tree["files"]:
            output = "Projeto sem arquivos ainda."
        else:
            lines = [f"{f['path']}  ({f['size_bytes']} bytes)"
                     for f in tree["files"]]
            output = "\n".join(lines) + (
                f"\n{len(lines)} arquivo(s), "
                f"{tree['total_bytes']} bytes no total.")
        return {"command": raw, "output": output, "ok": True}

    if verb == "status":
        last = None
        if session_row["last_job_id"]:
            job = db.query_one(
                "SELECT status, progress, stage FROM jobs WHERE id = ?",
                (session_row["last_job_id"],))
            if job is not None:
                last = (f"job #{session_row['last_job_id']}: "
                        f"{job['status']} · {job['progress']}% · "
                        f"{job['stage']}")
        output = "\n".join(filter(None, [
            f"Sessão: {session_row['title']} "
            f"({KIND_LABELS.get(session_row['kind'], session_row['kind'])})",
            f"Estado: {session_row['status']}",
            (f"Projeto: #{project_id} · {len(tree['files'])} arquivo(s)"
             if project_id else "Projeto: ainda não criado"),
            last,
        ]))
        return {"command": raw, "output": output, "ok": True}

    if verb in ("cota", "quota"):
        output = (
            f"Gerações OpenHands/Builder hoje: {quota['used_today']} de "
            f"{quota['daily_limit']} (plano {quota['plan_id']}). "
            "A cota renova à meia-noite (UTC); falha reembolsa.")
        return {"command": raw, "output": output, "ok": True}

    if verb in ("checkpoints", "checkpoint"):
        if not project_id:
            output = "Sessão ainda sem projeto: nenhum checkpoint."
        else:
            rows = db.query_all(
                "SELECT id, name, file_count, created_at"
                " FROM project_checkpoints WHERE project_id = ?"
                " ORDER BY id DESC LIMIT 20", (project_id,))
            output = ("\n".join(
                f"#{r['id']} {r['name']} · {r['file_count']} arquivo(s)"
                f" · {r['created_at']}" for r in rows)
                or "Nenhum checkpoint ainda. Editar por prompt cria um "
                   "automaticamente antes da alteração.")
        return {"command": raw, "output": output, "ok": True}

    if verb == "preview":
        output = (f"Preview isolado: /api/v1/projects/{project_id}/preview/"
                  if project_id else
                  "Sem projeto ainda: gere algo no chat primeiro.")
        return {"command": raw, "output": output, "ok": True}

    if verb == "zip":
        output = (f"ZIP do projeto: /api/v1/projects/{project_id}/download.zip"
                  if project_id else
                  "Sem projeto ainda: gere algo no chat primeiro.")
        return {"command": raw, "output": output, "ok": True}

    return {
        "command": raw,
        "ok": False,
        "output": (
            f"Comando '{verb or raw}' não é executado aqui. O terminal "
            "OpenHands é somente leitura por segurança (sem shell no "
            "servidor). Digite 'help' para ver os comandos seguros; "
            "para criar ou alterar código, descreva no chat da sessão."),
    }
