"""Builder v0.4 inicial: site/programa web, jogo 2D e documento reais.

Geração via IA real (GPT-6.3 Astra/Azure) quando configurada: o modelo
devolve JSON {name, files:[{path, content}]} validado (caminhos seguros,
extensões permitidas, tetos de tamanho). Se a IA estiver indisponível ou
devolver algo inválido, cai para template estruturado ROTULADO
(generation_source="template_fallback" + motivo) — nunca finge ser IA.

Os arquivos gerados são reais: ficam em project_files, abrem no editor,
rodam no preview isolado (CSP sandbox) e baixam em ZIP.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path

from .. import db
from ..config import Settings
from ..security import now_iso
from . import ai as ai_service

KINDS = ("site", "code", "game", "document")
MAX_FILES = 20
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 1_000_000
ALLOWED_EXTENSIONS = {
    ".html", ".css", ".js", ".json", ".md", ".txt", ".py", ".svg",
}
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9._\-/ ]+$")

_KIND_LABEL = {
    "site": "site", "code": "programa web", "game": "jogo 2D",
    "document": "documento",
}


class GenerationError(Exception):
    pass


def validate_generated_files(files) -> list[dict]:
    """Valida a lista de arquivos (da IA ou do template). ValueError se ruim."""
    if not isinstance(files, list) or not files:
        raise ValueError("Nenhum arquivo gerado.")
    if len(files) > MAX_FILES:
        raise ValueError(f"Muitos arquivos (máx. {MAX_FILES}).")
    seen: set[str] = set()
    total = 0
    clean: list[dict] = []
    for item in files:
        if not isinstance(item, dict):
            raise ValueError("Arquivo gerado em formato inválido.")
        path = str(item.get("path", "")).strip().lstrip("/")
        content = item.get("content", "")
        if not isinstance(content, str):
            raise ValueError(f"Conteúdo inválido em {path!r}.")
        if (not path or ".." in path.split("/") or path.startswith(".")
                or not SAFE_PATH_RE.match(path)):
            raise ValueError(f"Caminho inválido: {path!r}.")
        if Path(path).suffix.lower() not in ALLOWED_EXTENSIONS:
            raise ValueError(f"Extensão não permitida: {path!r}.")
        if path in seen:
            raise ValueError(f"Arquivo duplicado: {path!r}.")
        seen.add(path)
        size = len(content.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise ValueError(f"Arquivo grande demais: {path!r}.")
        total += size
        clean.append({"path": path, "content": content})
    if total > MAX_TOTAL_BYTES:
        raise ValueError("Projeto gerado grande demais.")
    return clean


def _parse_ai_json(text: str) -> dict:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("A IA não devolveu JSON.")
    data = json.loads(cleaned[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("A IA devolveu JSON inválido.")
    return data


async def _generate_with_ai(settings: Settings, kind: str, prompt: str,
                            name: str, current_files: list[dict] | None = None,
                            ) -> tuple[str, list[dict], dict | None]:
    label = _KIND_LABEL[kind]
    if kind == "document":
        spec = (
            "um único arquivo documento.md em Markdown bem estruturado "
            "(título, seções, listas), pronto para editar e exportar"
        )
    elif kind == "game":
        spec = (
            "um jogo 2D jogável no navegador: index.html, styles.css e "
            "game.js com Canvas 2D, teclado (setas/WASD), botões de toque, "
            "pontuação, fim de jogo e reiniciar. Sem bibliotecas externas"
        )
    else:
        spec = (
            "um site/programa web completo e funcional: index.html, "
            "styles.css e app.js (JavaScript puro, sem bibliotecas "
            "externas, sem CDN), responsivo, com interatividade real "
            "ligada ao pedido"
        )
    system = (
        f"{ai_service.IDENTITY_PROMPT}\n\n"
        "Você é o Builder da Pandora Astra. Gere arquivos REAIS e "
        "funcionais a partir do pedido do usuário. Responda SOMENTE com "
        'JSON válido, sem markdown em volta, no formato: '
        '{"name": "nome curto do projeto", "files": '
        '[{"path": "index.html", "content": "..."}]}. '
        f"Para este pedido gere {spec}, mais um README.md curto explicando "
        "como abrir/editar. Caminhos simples, sem pastas ocultas. "
        "Conteúdo em português brasileiro, salvo pedido contrário."
    )
    user_content = f"Pedido ({label}): {prompt}"
    if name:
        user_content += f"\nNome desejado: {name}"
    if current_files:
        listing = "\n\n".join(
            f"--- {f['path']} ---\n{f['content'][:6000]}"
            for f in current_files
        )
        user_content += (
            "\n\nEste é um projeto EXISTENTE. Aplique a alteração pedida e "
            "devolva TODOS os arquivos atualizados (não só os alterados). "
            f"Arquivos atuais:\n{listing}"
        )
    # Ultra (16k tokens de saída): "pro" (8k) truncava o JSON de apps
    # maiores e caía no template. Se ainda truncar, uma segunda tentativa
    # pedindo arquivos mais enxutos antes de desistir para o fallback.
    last_exc: Exception | None = None
    for attempt in range(2):
        extra = ""
        if attempt:
            extra = ("\n\nATENÇÃO: a resposta anterior foi cortada. Gere "
                     "arquivos mais enxutos e diretos, mantendo tudo "
                     "funcional, para o JSON caber inteiro.")
        text, usage = await ai_service.complete_chat(
            settings,
            [{"role": "system", "content": system},
             {"role": "user", "content": user_content + extra}],
            mode="ultra",
        )
        try:
            data = _parse_ai_json(text)
            break
        except Exception as exc:
            last_exc = exc
    else:
        raise last_exc  # type: ignore[misc]
    files = validate_generated_files(data.get("files"))
    if kind in ("site", "code", "game") and not any(
            f["path"] == "index.html" for f in files):
        raise ValueError("A IA não gerou index.html (preview impossível).")
    return str(data.get("name") or name or prompt[:60]).strip()[:120], files, usage


# ---------------------------------------------------------------------------
# Templates estruturados (fallback honesto e rotulado)
# ---------------------------------------------------------------------------

def _title_from(prompt: str, name: str) -> str:
    if name.strip():
        return name.strip()[:80]
    words = re.findall(r"[A-Za-zÀ-ÿ0-9]+", prompt)
    title = " ".join(words[:6]).strip()
    return (title[:1].upper() + title[1:]) if title else "Meu projeto"


def _accent(prompt: str) -> str:
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    palette = ["#8366ff", "#32d5ff", "#32d6a0", "#ffb547", "#ff647c", "#ad8bff"]
    return palette[int(digest[:2], 16) % len(palette)]


def _template_site(kind: str, prompt: str, name: str) -> list[dict]:
    title = _title_from(prompt, name)
    accent = _accent(prompt)
    esc_title, esc_prompt = html.escape(title), html.escape(prompt)
    index = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc_title}</title>
<link rel="stylesheet" href="styles.css">
</head>
<body>
<header class="topo">
  <span class="logo">◈</span>
  <nav><a href="#inicio">Início</a><a href="#sobre">Sobre</a><a href="#painel">Painel</a></nav>
</header>
<main>
  <section id="inicio" class="hero">
    <h1>{esc_title}</h1>
    <p class="pedido">{esc_prompt}</p>
    <button id="cta" type="button">Começar agora</button>
    <p id="cta-msg" class="msg" role="status"></p>
  </section>
  <section id="sobre" class="cards">
    <article><h2>Feito para você</h2><p>Projeto gerado pela Pandora Astra a partir do seu pedido. Edite os arquivos no editor ou peça uma alteração por prompt.</p></article>
    <article><h2>Funciona de verdade</h2><p>HTML, CSS e JavaScript reais: abra o preview, baixe o ZIP e publique onde quiser.</p></article>
    <article><h2>Seu, sem trava</h2><p>Os arquivos são seus. Checkpoints guardam cada versão para voltar quando precisar.</p></article>
  </section>
  <section id="painel" class="painel">
    <h2>Painel interativo</h2>
    <p>Lista de tarefas funcional (demonstra a lógica do app):</p>
    <form id="task-form">
      <input id="task-input" type="text" placeholder="Nova tarefa..." maxlength="120" required>
      <button type="submit">Adicionar</button>
    </form>
    <ul id="task-list"></ul>
    <p class="contador">Concluídas: <strong id="done-count">0</strong> de <strong id="total-count">0</strong></p>
  </section>
</main>
<footer>Gerado pela Pandora Astra · template estruturado (IA indisponível nesta geração)</footer>
<script src="app.js"></script>
</body>
</html>
"""
    styles = f""":root{{--accent:{accent};--bg:#080a10;--panel:#151925;--text:#f4f6fc;--muted:#a1acc2}}
*{{box-sizing:border-box}}body{{margin:0;font-family:system-ui,sans-serif;background:var(--bg);color:var(--text)}}
.topo{{display:flex;justify-content:space-between;align-items:center;padding:16px 24px;border-bottom:1px solid #232a3d}}
.logo{{color:var(--accent);font-size:24px}}nav a{{color:var(--muted);margin-left:18px;text-decoration:none}}
nav a:hover{{color:var(--text)}}main{{max-width:960px;margin:0 auto;padding:24px}}
.hero{{text-align:center;padding:64px 16px}}.hero h1{{font-size:clamp(32px,6vw,56px);margin:0 0 12px}}
.pedido{{color:var(--muted);max-width:640px;margin:0 auto 24px;line-height:1.6}}
button{{background:var(--accent);color:#0b0e16;border:0;border-radius:10px;padding:12px 22px;font-weight:700;cursor:pointer}}
button:hover{{filter:brightness(1.12)}}.msg{{color:var(--accent);min-height:20px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}}
.cards article,.painel{{background:var(--panel);border:1px solid #232a3d;border-radius:16px;padding:20px}}
.painel{{margin-top:16px}}#task-form{{display:flex;gap:10px;flex-wrap:wrap}}
#task-input{{flex:1;min-width:200px;padding:12px;border-radius:10px;border:1px solid #2b3350;background:#0e111b;color:var(--text)}}
#task-list{{list-style:none;padding:0}}#task-list li{{display:flex;gap:10px;align-items:center;padding:10px 0;border-bottom:1px solid #232a3d}}
#task-list li.done span{{text-decoration:line-through;color:var(--muted)}}
#task-list button{{margin-left:auto;padding:6px 12px}}footer{{text-align:center;color:var(--muted);padding:32px 16px;font-size:13px}}
"""
    app_js = """"use strict";
const cta = document.getElementById("cta");
const ctaMsg = document.getElementById("cta-msg");
let cliques = 0;
cta.addEventListener("click", () => {
  cliques += 1;
  ctaMsg.textContent = cliques === 1
    ? "Funcionando! Agora personalize este projeto no editor da Pandora Astra."
    : "Você clicou " + cliques + " vezes. A lógica está viva.";
  document.getElementById("painel").scrollIntoView({ behavior: "smooth" });
});

const form = document.getElementById("task-form");
const input = document.getElementById("task-input");
const list = document.getElementById("task-list");
const doneCount = document.getElementById("done-count");
const totalCount = document.getElementById("total-count");
let tasks = [];
try { tasks = JSON.parse(localStorage.getItem("tarefas") || "[]"); } catch (e) { tasks = []; }

function render() {
  list.innerHTML = "";
  tasks.forEach((task, i) => {
    const li = document.createElement("li");
    if (task.done) li.className = "done";
    const check = document.createElement("input");
    check.type = "checkbox"; check.checked = task.done;
    check.addEventListener("change", () => { task.done = check.checked; save(); render(); });
    const span = document.createElement("span"); span.textContent = task.text;
    const del = document.createElement("button"); del.type = "button"; del.textContent = "Excluir";
    del.addEventListener("click", () => { tasks.splice(i, 1); save(); render(); });
    li.append(check, span, del); list.appendChild(li);
  });
  doneCount.textContent = tasks.filter(t => t.done).length;
  totalCount.textContent = tasks.length;
}
function save() { try { localStorage.setItem("tarefas", JSON.stringify(tasks)); } catch (e) {} }
form.addEventListener("submit", (ev) => {
  ev.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  tasks.push({ text, done: false }); input.value = ""; save(); render();
});
render();
"""
    readme = f"""# {title}

{prompt}

Gerado pela **Pandora Astra** (template estruturado — a IA estava
indisponível nesta geração; peça uma edição por prompt com a IA ativa
para personalizar de verdade).

## Arquivos
- `index.html` — página principal
- `styles.css` — visual
- `app.js` — lógica interativa

Abra `index.html` no navegador ou use o preview da Pandora Astra.
"""
    return [
        {"path": "index.html", "content": index},
        {"path": "styles.css", "content": styles},
        {"path": "app.js", "content": app_js},
        {"path": "README.md", "content": readme},
    ]


def _template_game(prompt: str, name: str) -> list[dict]:
    title = _title_from(prompt, name)
    accent = _accent(prompt)
    esc_title, esc_prompt = html.escape(title), html.escape(prompt)
    index = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc_title}</title>
<link rel="stylesheet" href="styles.css">
</head>
<body>
<main>
  <h1>{esc_title}</h1>
  <p class="pedido">{esc_prompt}</p>
  <p class="hud">Pontos: <strong id="score">0</strong> · Recorde: <strong id="best">0</strong>
     · <span id="status">Use setas/WASD ou os botões para coletar as estrelas ★</span></p>
  <canvas id="game" width="480" height="360"></canvas>
  <div class="controles">
    <button data-dir="up" type="button">▲</button>
    <div><button data-dir="left" type="button">◀</button>
    <button data-dir="down" type="button">▼</button>
    <button data-dir="right" type="button">▶</button></div>
  </div>
  <button id="restart" type="button">Reiniciar</button>
</main>
<footer>Gerado pela Pandora Astra · template estruturado (IA indisponível nesta geração)</footer>
<script src="game.js"></script>
</body>
</html>
"""
    styles = f"""body{{margin:0;font-family:system-ui,sans-serif;background:#080a10;color:#f4f6fc;text-align:center}}
main{{max-width:560px;margin:0 auto;padding:20px 16px}}h1{{margin:8px 0}}
.pedido,.hud{{color:#a1acc2}}canvas{{background:#0e111b;border:2px solid {accent};border-radius:12px;max-width:100%;height:auto}}
button{{background:{accent};color:#0b0e16;border:0;border-radius:10px;padding:10px 18px;font-weight:700;cursor:pointer;margin:4px}}
.controles{{margin:10px 0}}.controles button{{width:56px;height:48px;font-size:18px}}
footer{{color:#a1acc2;font-size:13px;padding:16px}}
"""
    game_js = f""""use strict";
// Jogo 2D jogável: colete as estrelas, desvie das paredes (borda = fim).
const canvas = document.getElementById("game");
const ctx = canvas.getContext("2d");
const scoreEl = document.getElementById("score");
const bestEl = document.getElementById("best");
const statusEl = document.getElementById("status");
const CELL = 24, COLS = canvas.width / CELL, ROWS = canvas.height / CELL;
const ACCENT = "{accent}";
let snake, dir, nextDir, star, score, best = 0, timer = null, alive = false;

function placeStar() {{
  do {{
    star = {{ x: Math.floor(Math.random() * COLS), y: Math.floor(Math.random() * ROWS) }};
  }} while (snake.some(s => s.x === star.x && s.y === star.y));
}}
function reset() {{
  snake = [{{ x: 10, y: 7 }}, {{ x: 9, y: 7 }}, {{ x: 8, y: 7 }}];
  dir = {{ x: 1, y: 0 }}; nextDir = dir; score = 0; alive = true;
  scoreEl.textContent = "0";
  statusEl.textContent = "Valendo! Colete as estrelas ★";
  placeStar(); draw();
  clearInterval(timer);
  timer = setInterval(tick, 140);
}}
function draw() {{
  ctx.fillStyle = "#0e111b"; ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#ffb547";
  ctx.font = "20px system-ui"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillText("★", star.x * CELL + CELL / 2, star.y * CELL + CELL / 2);
  snake.forEach((s, i) => {{
    ctx.fillStyle = i === 0 ? ACCENT : "#3a4468";
    ctx.fillRect(s.x * CELL + 2, s.y * CELL + 2, CELL - 4, CELL - 4);
  }});
}}
function tick() {{
  if (!alive) return;
  dir = nextDir;
  const head = {{ x: snake[0].x + dir.x, y: snake[0].y + dir.y }};
  const hitWall = head.x < 0 || head.y < 0 || head.x >= COLS || head.y >= ROWS;
  const hitSelf = snake.some(s => s.x === head.x && s.y === head.y);
  if (hitWall || hitSelf) {{
    alive = false; clearInterval(timer);
    best = Math.max(best, score); bestEl.textContent = best;
    statusEl.textContent = "Fim de jogo! Pontos: " + score + ". Toque em Reiniciar.";
    return;
  }}
  snake.unshift(head);
  if (head.x === star.x && head.y === star.y) {{
    score += 10; scoreEl.textContent = score; placeStar();
  }} else {{
    snake.pop();
  }}
  draw();
}}
const DIRS = {{
  up: {{ x: 0, y: -1 }}, down: {{ x: 0, y: 1 }},
  left: {{ x: -1, y: 0 }}, right: {{ x: 1, y: 0 }},
}};
function setDir(name) {{
  const d = DIRS[name];
  if (d && !(d.x === -dir.x && d.y === -dir.y)) nextDir = d;
}}
document.addEventListener("keydown", (ev) => {{
  const map = {{ ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
                 w: "up", s: "down", a: "left", d: "right" }};
  if (map[ev.key]) {{ ev.preventDefault(); setDir(map[ev.key]); }}
}});
document.querySelectorAll("[data-dir]").forEach(btn =>
  btn.addEventListener("click", () => setDir(btn.dataset.dir)));
document.getElementById("restart").addEventListener("click", reset);
reset();
"""
    readme = f"""# {title}

{prompt}

Jogo 2D jogável gerado pela **Pandora Astra** (template estruturado —
a IA estava indisponível nesta geração).

## Como jogar
Abra `index.html` (ou o preview) e use setas/WASD ou os botões de
toque para coletar as estrelas sem bater nas paredes nem em si mesmo.

## Arquivos
- `index.html`, `styles.css`, `game.js` (Canvas 2D, sem bibliotecas)
"""
    return [
        {"path": "index.html", "content": index},
        {"path": "styles.css", "content": styles},
        {"path": "game.js", "content": game_js},
        {"path": "README.md", "content": readme},
    ]


def _template_document(prompt: str, name: str) -> list[dict]:
    title = _title_from(prompt, name)
    doc = f"""# {title}

> Documento gerado pela Pandora Astra (template estruturado — a IA
> estava indisponível nesta geração). Edite livremente: ele é seu.

## Pedido original

{prompt}

## Objetivo

Descreva aqui, em uma ou duas frases, o resultado que este documento
deve alcançar.

## Contexto

- Situação atual:
- Público envolvido:
- Prazo ou marco importante:

## Pontos principais

1. Primeiro ponto a desenvolver.
2. Segundo ponto a desenvolver.
3. Terceiro ponto a desenvolver.

## Detalhamento

Escreva o conteúdo principal nesta seção. Peça uma edição por prompt
com a IA ativa para a Pandora Astra redigir esta parte por você.

## Próximos passos

- [ ] Revisar o objetivo
- [ ] Preencher o contexto
- [ ] Desenvolver os pontos principais
- [ ] Exportar (Markdown, texto ou HTML) e compartilhar
"""
    return [{"path": "documento.md", "content": doc}]


def template_files(kind: str, prompt: str, name: str) -> list[dict]:
    if kind == "game":
        return _template_game(prompt, name)
    if kind == "document":
        return _template_document(prompt, name)
    return _template_site(kind, prompt, name)


async def generate(settings: Settings, kind: str, prompt: str, name: str = "",
                   current_files: list[dict] | None = None) -> dict:
    """Gera arquivos: IA real se configurada; senão template rotulado.

    Retorna {name, files, source, fallback_reason, usage}.
    """
    if kind not in KINDS:
        raise GenerationError(f"Tipo inválido: {kind!r}. Use {', '.join(KINDS)}.")
    if settings.ai_configured:
        try:
            gen_name, files, usage = await _generate_with_ai(
                settings, kind, prompt, name, current_files)
            return {"name": gen_name, "files": files, "source": "ai",
                    "fallback_reason": None, "usage": usage}
        except Exception as exc:  # IA indisponível/inválida -> fallback honesto
            reason = f"IA indisponível ou resposta inválida: {exc}"[:300]
    else:
        reason = "IA não configurada neste ambiente."
    if current_files:
        files = _fallback_edit(current_files, prompt)
    else:
        files = template_files(kind, prompt, name)
    return {"name": _title_from(prompt, name),
            "files": validate_generated_files(files),
            "source": "template_fallback", "fallback_reason": reason,
            "usage": None}


def _fallback_edit(current_files: list[dict], prompt: str) -> list[dict]:
    """Edição sem IA: aplica mudança visível e registrada (nunca finge)."""
    files = [dict(f) for f in current_files]
    note = (
        f"\n\n## Alteração pedida (template, sem IA)\n\n{prompt}\n\n"
        "_Aplicada como registro + aviso no preview porque a IA estava "
        "indisponível. Edite manualmente ou repita com a IA ativa._\n"
    )
    readme = next((f for f in files if f["path"] == "README.md"), None)
    if readme is None:
        files.append({"path": "README.md", "content": "# Projeto\n" + note})
    else:
        readme["content"] += note
    index = next((f for f in files if f["path"] == "index.html"), None)
    if index is not None and "</body>" in index["content"]:
        banner = (
            '<div style="background:#ffb547;color:#0b0e16;padding:12px;'
            'text-align:center;font-family:system-ui,sans-serif">'
            f"Alteração pedida: {html.escape(prompt)} "
            "(registrada sem IA — edite no editor ou repita com a IA ativa)"
            "</div>"
        )
        index["content"] = index["content"].replace(
            "</body>", banner + "</body>", 1)
    doc = next((f for f in files if f["path"].endswith(".md")
                and f["path"] != "README.md"), None)
    if index is None and doc is not None:
        doc["content"] += note
    return files


# ---------------------------------------------------------------------------
# Persistência dos arquivos gerados (com histórico de versão)
# ---------------------------------------------------------------------------

def write_project_files(settings: Settings, project_id: int,
                        files: list[dict]) -> list[dict]:
    """Grava arquivos no projeto; versão anterior vai para file_versions."""
    now = now_iso()
    written = []
    for item in files:
        path, content = item["path"], item["content"]
        size = len(content.encode("utf-8"))
        existing = db.query_one(
            "SELECT * FROM project_files WHERE project_id = ? AND path = ?",
            (project_id, path),
        )
        if existing:
            db.execute(
                "INSERT INTO file_versions"
                " (project_id, file_id, path, content, storage_path,"
                "  size_bytes, created_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (project_id, existing["id"], path, existing["content"],
                 existing["size_bytes"], now),
            )
            if existing["storage_path"]:
                (settings.storage_dir / existing["storage_path"]).unlink(
                    missing_ok=True)
            db.execute(
                "UPDATE project_files SET content = ?, storage_path = NULL,"
                " size_bytes = ?, updated_at = ? WHERE id = ?",
                (content, size, now, existing["id"]),
            )
            file_id = existing["id"]
        else:
            file_id = db.execute(
                "INSERT INTO project_files"
                " (project_id, path, content, storage_path, size_bytes,"
                "  created_at, updated_at) VALUES (?, ?, ?, NULL, ?, ?, ?)",
                (project_id, path, content, size, now, now),
            )
        written.append({"id": file_id, "path": path, "size_bytes": size})
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?",
               (now, project_id))
    return written


def current_text_files(project_id: int) -> list[dict]:
    rows = db.query_all(
        "SELECT path, content FROM project_files WHERE project_id = ?"
        " AND content IS NOT NULL ORDER BY path",
        (project_id,),
    )
    return [{"path": r["path"], "content": r["content"] or ""} for r in rows]
