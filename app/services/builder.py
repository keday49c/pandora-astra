"""Builder v0.4 inicial: site/programa web, jogo 2D, jogo 3D e documento reais.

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
import shutil
from pathlib import Path

from .. import db
from ..config import Settings
from ..security import now_iso
from . import ai as ai_service
from . import governor
from . import image_gen as image_gen_service
from .quotas import (
    QuotaExceeded,
    plan_for_user,
    record_usage,
    reserve_daily_kind,
    storage_used_bytes,
)

KINDS = ("site", "code", "game", "game3d", "document")
GAME_KINDS = ("game", "game3d")
MAX_FILES = 20
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 1_000_000
ALLOWED_EXTENSIONS = {
    ".html", ".css", ".js", ".json", ".md", ".txt", ".py", ".svg",
}
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9._\-/ ]+$")

_KIND_LABEL = {
    "site": "site", "code": "programa web", "game": "jogo 2D",
    "game3d": "jogo 3D", "document": "documento",
}

# Three.js fixado via CDN (único asset externo permitido no jogo 3D; o
# preview é CSP sandbox sem script-src, então a CDN carrega e o código
# gerado continua sem acesso à origem da plataforma).
THREE_VERSION = "0.160.0"
THREE_CDN_BASE = f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}"
THREE_IMPORTMAP = (
    '{"imports": {"three": "' + THREE_CDN_BASE + '/build/three.module.js", '
    '"three/addons/": "' + THREE_CDN_BASE + '/examples/jsm/"}}'
)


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
    elif kind == "game3d":
        spec = (
            "um jogo 3D jogável no navegador com Three.js/WebGL, nos "
            "arquivos index.html, styles.css e game3d.js. O index.html "
            "DEVE carregar o Three.js exatamente por este importmap: "
            f'<script type="importmap">{THREE_IMPORTMAP}</script> '
            'seguido de <script type="module" src="game3d.js"></script>, '
            'e o game3d.js deve começar com '
            '\'import * as THREE from "three";\'. Cena 3D real: '
            "WebGLRenderer com sombras, câmera perspectiva que segue o "
            "jogador, iluminação (ambiente/hemisférica + direcional), "
            "chão, cenário e personagens/objetos procedurais feitos com "
            "geometrias do Three.js (sem modelos/imagens/sons externos — "
            "o único recurso externo permitido é a CDN do Three.js "
            "acima). Gênero conforme o pedido (corrida, plataforma, "
            "arena/tiro, exploração ou o que o usuário pediu), com "
            "objetivo claro, pontuação, HUD visível (pontos/tempo ou "
            "vidas), telas de início, fim de jogo e botão de reiniciar. "
            "Controles completos: teclado (WASD/setas + ação), mouse "
            "(arrastar gira a câmera; roda do mouse dá zoom) e toque "
            "(joystick virtual ou botões na tela). Som opcional gerado "
            "com WebAudio (osciladores, sem arquivos de áudio) com botão "
            "de ligar/desligar. Responsivo (redimensiona com a janela), "
            "requestAnimationFrame com delta de tempo, e mensagem "
            "honesta na tela se o WebGL ou a CDN não carregarem"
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
    # Teto ultra (16k tokens de saída, inclui reasoning): "pro" (8k)
    # truncava o JSON de apps maiores e caía no template. Effort xhigh
    # (decisão 2026-12-23): max gastava o teto raciocinando e truncava o
    # JSON; xhigh mantém qualidade com espaço p/ os arquivos. Modos do
    # chat intactos (ultra do chat segue effort max). Se truncar, uma
    # segunda tentativa pedindo arquivos mais enxutos antes do fallback.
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
            mode="ultra", reasoning_effort="xhigh",
        )
        try:
            data = _parse_ai_json(text)
            break
        except Exception as exc:
            last_exc = exc
    else:
        raise last_exc  # type: ignore[misc]
    files = validate_generated_files(data.get("files"))
    if kind in ("site", "code", "game", "game3d") and not any(
            f["path"] == "index.html" for f in files):
        raise ValueError("A IA não gerou index.html (preview impossível).")
    if kind == "game3d":
        # Sem Three.js/WebGL de verdade não é jogo 3D: cai para o template
        # 3D jogável (rotulado) em vez de entregar um falso 3D.
        joined = "\n".join(f["content"] for f in files)
        if "three" not in joined.lower() or "WebGLRenderer" not in joined:
            raise ValueError(
                "A IA não gerou um jogo 3D com Three.js/WebGLRenderer.")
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


_GAME3D_CSS = """:root {
  --accent: __ACCENT__;
  --panel: rgba(10, 14, 30, 0.82);
  --text: #f4f6fc;
  --muted: #aebadd;
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; overflow: hidden; }
body {
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  background: #070b1e; color: var(--text);
  -webkit-user-select: none; user-select: none;
  touch-action: none;
}
#scene-container { position: fixed; inset: 0; }
#scene-container canvas { display: block; cursor: grab; }
#scene-container canvas:active { cursor: grabbing; }

#hud {
  position: fixed; top: 12px; left: 12px; z-index: 10;
  display: flex; flex-wrap: wrap; gap: 8px; max-width: calc(100vw - 24px);
  pointer-events: none;
}
.pill {
  background: var(--panel); border: 1px solid rgba(255,255,255,.16);
  border-radius: 999px; padding: 7px 14px; font-size: 15px;
  backdrop-filter: blur(6px); box-shadow: 0 4px 18px rgba(0,0,0,.35);
}
.pill strong { color: var(--accent); }
#hud-lives { color: #ff647c; letter-spacing: 2px; }
#hud-time.danger { color: #ff647c; animation: pulse 1s infinite; }
@keyframes pulse { 50% { opacity: .45; } }

#top-actions {
  position: fixed; top: 12px; right: 12px; z-index: 10;
  display: flex; gap: 8px;
}
button {
  font: inherit; font-weight: 700; cursor: pointer;
  background: var(--panel); color: var(--text);
  border: 1px solid rgba(255,255,255,.2); border-radius: 999px;
  padding: 8px 16px; backdrop-filter: blur(6px);
}
button:hover { border-color: var(--accent); color: var(--accent); }
button.big {
  background: var(--accent); color: #0b0e16; border: 0;
  font-size: 20px; padding: 14px 42px; border-radius: 14px;
  box-shadow: 0 8px 30px rgba(0,0,0,.45);
}
button.big:hover { filter: brightness(1.12); color: #0b0e16; }

.overlay {
  position: fixed; inset: 0; z-index: 20;
  display: flex; align-items: center; justify-content: center;
  padding: 16px; pointer-events: none;
  background: radial-gradient(ellipse at center, transparent 30%, rgba(3,5,14,.55) 100%);
}
.overlay[hidden] { display: none; }
.panel {
  pointer-events: auto; text-align: center;
  background: var(--panel); border: 1px solid rgba(255,255,255,.16);
  border-radius: 22px; padding: 28px 34px; max-width: 560px; width: 100%;
  backdrop-filter: blur(10px); box-shadow: 0 18px 60px rgba(0,0,0,.55);
  max-height: calc(100vh - 32px); overflow-y: auto;
}
.panel.small { max-width: 320px; }
.badge {
  display: inline-block; margin: 0 0 8px; padding: 4px 12px;
  border: 1px solid var(--accent); border-radius: 999px;
  color: var(--accent); font-size: 12px; font-weight: 800; letter-spacing: 2px;
}
.panel h1 { margin: 4px 0 10px; font-size: clamp(28px, 6vw, 44px); line-height: 1.1; }
.objective { font-size: 17px; line-height: 1.55; margin: 0 0 10px; }
.pedido { color: var(--muted); font-size: 13px; margin: 0 0 16px; }
.controls-grid {
  display: grid; grid-template-columns: 1fr 1fr; gap: 8px 18px;
  text-align: left; font-size: 14px; color: var(--muted); margin: 0 0 20px;
}
kbd {
  background: rgba(255,255,255,.12); border: 1px solid rgba(255,255,255,.25);
  border-bottom-width: 3px; border-radius: 6px; padding: 1px 7px;
  font-family: inherit; font-size: 12px; color: var(--text); white-space: nowrap;
}
.best { color: var(--muted); font-size: 14px; min-height: 18px; margin: 12px 0 0; }
.final-score { font-size: 22px; margin: 6px 0 20px; }
.final-score strong { color: var(--accent); }
.load-error {
  color: #ffb547; background: rgba(255,181,71,.12);
  border: 1px solid rgba(255,181,71,.5); border-radius: 12px;
  padding: 10px 14px; font-size: 14px; line-height: 1.5;
}

#touch-controls { display: none; }
body.touch #touch-controls { display: block; }
@media (pointer: coarse) { #touch-controls { display: block; } }
#joystick {
  position: fixed; left: 22px; bottom: 34px; z-index: 15;
  width: 124px; height: 124px; border-radius: 50%;
  background: rgba(255,255,255,.08); border: 2px solid rgba(255,255,255,.25);
  backdrop-filter: blur(4px); touch-action: none;
}
#joystick-knob {
  position: absolute; left: 50%; top: 50%;
  width: 54px; height: 54px; border-radius: 50%;
  background: var(--accent); opacity: .9;
  transform: translate(-50%, -50%);
  box-shadow: 0 6px 20px rgba(0,0,0,.45);
}
#btn-jump {
  position: fixed; right: 26px; bottom: 52px; z-index: 15;
  width: 96px; height: 96px; border-radius: 50%;
  background: var(--accent); color: #0b0e16; border: 0;
  font-size: 16px; font-weight: 900; letter-spacing: 1px;
  box-shadow: 0 8px 26px rgba(0,0,0,.45); touch-action: none;
}
#btn-jump:active { filter: brightness(1.2); }

footer {
  position: fixed; left: 0; right: 0; bottom: 8px; z-index: 5;
  text-align: center; color: rgba(220,228,250,.55);
  font-size: 12px; pointer-events: none; padding: 0 12px;
}
@media (max-width: 560px) {
  .controls-grid { grid-template-columns: 1fr; }
  .panel { padding: 20px; }
  .pill { font-size: 13px; padding: 6px 10px; }
  .pill-wide { display: none; }
}
"""


_GAME3D_JS = """// Jogo 3D jogável (Three.js/WebGL): arena procedural — colete os itens
// luminosos antes do tempo acabar, desviando dos drones. Sem assets
// externos além do Three.js (CDN via importmap no index.html).
import * as THREE from "three";

const CONFIG = __CONFIG_JSON__;
const ARENA_RADIUS = 28;
const $ = (id) => document.getElementById(id);

// RNG com semente: o layout da arena nasce do pedido (determinístico).
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const rand = mulberry32(CONFIG.seed);

// ------------------------------------------------------------------ som
let audioCtx = null;
let soundOn = true;
function ensureAudio() {
  if (!audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) audioCtx = new AC();
  }
  if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
}
function beep(freq, dur, type, volume, delay) {
  if (!soundOn || !audioCtx) return;
  const t0 = audioCtx.currentTime + (delay || 0);
  const osc = audioCtx.createOscillator();
  const gain = audioCtx.createGain();
  osc.type = type || "sine";
  osc.frequency.setValueAtTime(freq, t0);
  gain.gain.setValueAtTime(volume || 0.12, t0);
  gain.gain.exponentialRampToValueAtTime(0.001, t0 + dur);
  osc.connect(gain).connect(audioCtx.destination);
  osc.start(t0); osc.stop(t0 + dur + 0.02);
}
const sfx = {
  collect() { beep(880, 0.12, "sine", 0.14); beep(1318, 0.18, "sine", 0.12, 0.07); },
  hit() { beep(160, 0.3, "sawtooth", 0.16); beep(90, 0.35, "square", 0.1, 0.05); },
  jump() { beep(420, 0.14, "triangle", 0.1); },
  click() { beep(660, 0.07, "triangle", 0.1); },
  win() { [523, 659, 784, 1046].forEach((f, i) => beep(f, 0.28, "triangle", 0.14, i * 0.13)); },
  lose() { [392, 330, 262, 196].forEach((f, i) => beep(f, 0.32, "triangle", 0.13, i * 0.16)); },
};

// ------------------------------------------------------------------ cena
const container = $("scene-container");
let renderer;
try {
  renderer = new THREE.WebGLRenderer({ antialias: true });
} catch (err) {
  const el = $("load-error");
  if (el) el.hidden = false;
  throw err;
}
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.12;
container.appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(CONFIG.sky);
scene.fog = new THREE.Fog(CONFIG.sky, 55, 140);
const camera = new THREE.PerspectiveCamera(
  58, window.innerWidth / window.innerHeight, 0.1, 300);

const accent = new THREE.Color(CONFIG.accent);
scene.add(new THREE.HemisphereLight(0xbdd2ff, 0x1a2038, 0.85));
const sun = new THREE.DirectionalLight(0xfff2dd, 2.1);
sun.position.set(26, 38, 14);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
sun.shadow.camera.left = -36; sun.shadow.camera.right = 36;
sun.shadow.camera.top = 36; sun.shadow.camera.bottom = -36;
sun.shadow.camera.far = 110;
scene.add(sun);
const accentGlow = new THREE.PointLight(accent, 60, 60, 1.6);
accentGlow.position.set(0, 9, 0);
scene.add(accentGlow);

// Céu: estrelas, lua e montanhas procedurais.
(function buildSky() {
  const starGeo = new THREE.BufferGeometry();
  const pos = [];
  for (let i = 0; i < 900; i++) {
    const theta = rand() * Math.PI * 2;
    const phi = Math.acos(rand() * 0.92);
    const r = 150;
    pos.push(r * Math.sin(phi) * Math.cos(theta), r * Math.cos(phi) + 4,
             r * Math.sin(phi) * Math.sin(theta));
  }
  starGeo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  scene.add(new THREE.Points(starGeo, new THREE.PointsMaterial({
    color: 0xdfe8ff, size: 1.5, sizeAttenuation: false, fog: false })));
  const moon = new THREE.Mesh(
    new THREE.SphereGeometry(7, 32, 32),
    new THREE.MeshBasicMaterial({ color: 0xf5efdc, fog: false }));
  moon.position.set(-62, 52, -95);
  scene.add(moon);
  const halo = new THREE.Mesh(
    new THREE.SphereGeometry(9.5, 32, 32),
    new THREE.MeshBasicMaterial({ color: 0xf5efdc, transparent: true,
      opacity: 0.14, fog: false }));
  halo.position.copy(moon.position);
  scene.add(halo);
  const mountainMat = new THREE.MeshStandardMaterial({
    color: 0x111a33, roughness: 1, flatShading: true });
  for (let i = 0; i < 16; i++) {
    const angle = (i / 16) * Math.PI * 2 + rand() * 0.25;
    const dist = 78 + rand() * 26;
    const h = 14 + rand() * 22;
    const peak = new THREE.Mesh(
      new THREE.ConeGeometry(13 + rand() * 12, h, 5), mountainMat);
    peak.position.set(Math.cos(angle) * dist, h / 2 - 1, Math.sin(angle) * dist);
    peak.rotation.y = rand() * Math.PI;
    scene.add(peak);
  }
})();

// Arena: chão, grade polar, anéis luminosos, parede de energia, pilares.
const colliders = []; // {x, z, r}
(function buildArena() {
  const ground = new THREE.Mesh(
    new THREE.CircleGeometry(ARENA_RADIUS + 14, 64),
    new THREE.MeshStandardMaterial({ color: CONFIG.ground, roughness: 0.95 }));
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  scene.add(ground);
  const grid = new THREE.PolarGridHelper(ARENA_RADIUS, 16, 7, 64,
    accent.getHex(), 0x2a3560);
  grid.position.y = 0.02;
  grid.material.transparent = true;
  grid.material.opacity = 0.35;
  scene.add(grid);
  [10, 19, ARENA_RADIUS - 0.4].forEach((radius, i) => {
    const ring = new THREE.Mesh(
      new THREE.RingGeometry(radius - 0.14, radius + 0.14, 80),
      new THREE.MeshBasicMaterial({ color: accent, transparent: true,
        opacity: i === 2 ? 0.95 : 0.4, side: THREE.DoubleSide }));
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = 0.04;
    scene.add(ring);
  });
  const wall = new THREE.Mesh(
    new THREE.CylinderGeometry(ARENA_RADIUS, ARENA_RADIUS, 3.4, 64, 1, true),
    new THREE.MeshBasicMaterial({ color: accent, transparent: true,
      opacity: 0.13, side: THREE.DoubleSide, depthWrite: false }));
  wall.position.y = 1.7;
  scene.add(wall);
  const rim = new THREE.Mesh(
    new THREE.TorusGeometry(ARENA_RADIUS, 0.09, 10, 90),
    new THREE.MeshBasicMaterial({ color: accent }));
  rim.rotation.x = Math.PI / 2;
  rim.position.y = 3.4;
  scene.add(rim);

  const pillarMat = new THREE.MeshStandardMaterial({
    color: 0x27335c, roughness: 0.65, metalness: 0.25, flatShading: true });
  const capMat = new THREE.MeshStandardMaterial({
    color: 0x111111, emissive: accent, emissiveIntensity: 1.6 });
  for (let i = 0; i < 11; i++) {
    const angle = (i / 11) * Math.PI * 2 + 0.35 + rand() * 0.3;
    const dist = 13 + rand() * 11;
    const x = Math.cos(angle) * dist, z = Math.sin(angle) * dist;
    const h = 2.2 + rand() * 3.4;
    const pillar = new THREE.Mesh(
      new THREE.CylinderGeometry(0.85, 1.1, h, 7), pillarMat);
    pillar.position.set(x, h / 2, z);
    pillar.castShadow = true; pillar.receiveShadow = true;
    scene.add(pillar);
    const cap = new THREE.Mesh(new THREE.OctahedronGeometry(0.42), capMat);
    cap.position.set(x, h + 0.55, z);
    cap.name = "cap";
    scene.add(cap);
    colliders.push({ x, z, r: 1.35 });
  }
  // Rochas flutuantes decorativas fora da arena.
  const rockMat = new THREE.MeshStandardMaterial({
    color: 0x2c3a68, roughness: 0.9, flatShading: true });
  for (let i = 0; i < 9; i++) {
    const angle = rand() * Math.PI * 2;
    const dist = 38 + rand() * 22;
    const rock = new THREE.Mesh(
      new THREE.DodecahedronGeometry(1 + rand() * 2.2), rockMat);
    rock.position.set(Math.cos(angle) * dist, 4 + rand() * 9,
                      Math.sin(angle) * dist);
    rock.rotation.set(rand() * 3, rand() * 3, rand() * 3);
    rock.name = "rock";
    rock.userData.baseY = rock.position.y;
    rock.userData.phase = rand() * Math.PI * 2;
    scene.add(rock);
  }
})();

// ---------------------------------------------------------------- jogador
function buildPlayer() {
  const group = new THREE.Group();
  const bodyMat = new THREE.MeshStandardMaterial({
    color: accent, roughness: 0.35, metalness: 0.15 });
  const darkMat = new THREE.MeshStandardMaterial({
    color: 0x141a2e, roughness: 0.4, metalness: 0.4 });
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.52, 0.62, 8, 20), bodyMat);
  body.position.y = 1.02; body.castShadow = true;
  group.add(body);
  const belly = new THREE.Mesh(new THREE.SphereGeometry(0.4, 24, 24),
    new THREE.MeshStandardMaterial({ color: 0xf4f6fc, roughness: 0.5 }));
  belly.position.set(0, 0.88, 0.3); belly.scale.set(0.85, 1, 0.55);
  group.add(belly);
  const visor = new THREE.Mesh(new THREE.SphereGeometry(0.42, 24, 24), darkMat);
  visor.position.set(0, 1.52, 0.16); visor.scale.set(1, 0.82, 0.78);
  visor.castShadow = true;
  group.add(visor);
  const eyeMat = new THREE.MeshBasicMaterial({ color: 0x9ff3ff });
  [-0.15, 0.15].forEach((x) => {
    const eye = new THREE.Mesh(new THREE.SphereGeometry(0.065, 12, 12), eyeMat);
    eye.position.set(x, 1.56, 0.5);
    group.add(eye);
  });
  const antenna = new THREE.Mesh(
    new THREE.CylinderGeometry(0.03, 0.03, 0.5, 8), darkMat);
  antenna.position.set(0, 2.02, 0);
  group.add(antenna);
  const antennaBall = new THREE.Mesh(new THREE.SphereGeometry(0.11, 14, 14),
    new THREE.MeshStandardMaterial({ color: 0x111111, emissive: 0xffb547,
      emissiveIntensity: 2.2 }));
  antennaBall.position.set(0, 2.32, 0);
  antennaBall.name = "antennaBall";
  group.add(antennaBall);
  const arms = [];
  [-0.62, 0.62].forEach((x) => {
    const arm = new THREE.Group();
    arm.position.set(x, 1.28, 0);
    const limb = new THREE.Mesh(new THREE.CapsuleGeometry(0.15, 0.42, 6, 12), bodyMat);
    limb.position.y = -0.32; limb.castShadow = true;
    arm.add(limb);
    group.add(arm);
    arms.push(arm);
  });
  [-0.26, 0.26].forEach((x) => {
    const foot = new THREE.Mesh(new THREE.SphereGeometry(0.21, 16, 16), darkMat);
    foot.position.set(x, 0.14, 0.08); foot.scale.set(1, 0.6, 1.35);
    foot.castShadow = true;
    group.add(foot);
  });
  const light = new THREE.PointLight(accent, 14, 11, 1.8);
  light.position.set(0, 2.2, 0);
  group.add(light);
  group.userData.arms = arms;
  return group;
}
const player = buildPlayer();
scene.add(player);

// ------------------------------------------------------- itens e drones
const crystalMat = new THREE.MeshStandardMaterial({
  color: 0x222222, emissive: accent, emissiveIntensity: 1.9,
  roughness: 0.2, metalness: 0.1, flatShading: true });
const crystalCoreMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
let crystals = [];
function spawnCrystals() {
  crystals.forEach((c) => scene.remove(c.group));
  crystals = [];
  for (let i = 0; i < CONFIG.totalCrystals; i++) {
    const angle = rand() * Math.PI * 2;
    const dist = 5 + rand() * (ARENA_RADIUS - 8);
    const high = i % 3 === 2; // 1/3 exige pulo
    const y = high ? 2.15 : 1.15;
    const group = new THREE.Group();
    const gem = new THREE.Mesh(new THREE.OctahedronGeometry(0.55), crystalMat);
    gem.scale.y = 1.55; gem.castShadow = true;
    group.add(gem);
    const core = new THREE.Mesh(new THREE.OctahedronGeometry(0.2), crystalCoreMat);
    core.scale.y = 1.55;
    group.add(core);
    const haloRing = new THREE.Mesh(
      new THREE.TorusGeometry(0.85, 0.035, 8, 40),
      new THREE.MeshBasicMaterial({ color: accent, transparent: true, opacity: 0.75 }));
    haloRing.rotation.x = Math.PI / 2;
    group.add(haloRing);
    group.position.set(Math.cos(angle) * dist, y, Math.sin(angle) * dist);
    scene.add(group);
    crystals.push({ group, gem, haloRing, baseY: y,
                    phase: rand() * Math.PI * 2, taken: false });
  }
}
// Feixe de luz no item mais próximo (guia visual do objetivo).
const beacon = new THREE.Mesh(
  new THREE.CylinderGeometry(0.32, 0.55, 16, 20, 1, true),
  new THREE.MeshBasicMaterial({ color: accent, transparent: true,
    opacity: 0.22, side: THREE.DoubleSide, depthWrite: false }));
beacon.position.y = 8;
scene.add(beacon);

function buildDrone() {
  const group = new THREE.Group();
  const shellMat = new THREE.MeshStandardMaterial({
    color: 0x39415e, roughness: 0.35, metalness: 0.65, flatShading: true });
  const body = new THREE.Mesh(new THREE.SphereGeometry(0.52, 20, 16), shellMat);
  body.scale.y = 0.78; body.castShadow = true;
  group.add(body);
  const eye = new THREE.Mesh(new THREE.SphereGeometry(0.17, 16, 16),
    new THREE.MeshStandardMaterial({ color: 0x220000, emissive: 0xff2e4d,
      emissiveIntensity: 3 }));
  eye.position.set(0, 0.02, 0.46);
  group.add(eye);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(0.78, 0.06, 10, 36),
    new THREE.MeshStandardMaterial({ color: 0x141a2e, roughness: 0.4,
      metalness: 0.6 }));
  ring.rotation.x = Math.PI / 2;
  ring.name = "rotor";
  group.add(ring);
  [-0.78, 0.78].forEach((x) => {
    const blade = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.03, 0.12), shellMat);
    blade.position.set(x, 0.16, 0);
    blade.name = "blade";
    group.add(blade);
  });
  const light = new THREE.PointLight(0xff2e4d, 6, 7, 1.8);
  group.add(light);
  return group;
}
let drones = [];
function spawnDrones() {
  drones.forEach((d) => scene.remove(d.group));
  drones = [];
  for (let i = 0; i < 4; i++) {
    const group = buildDrone();
    const angle = (i / 4) * Math.PI * 2 + 0.6;
    group.position.set(Math.cos(angle) * 20, 1.7, Math.sin(angle) * 20);
    scene.add(group);
    drones.push({ group, vel: new THREE.Vector3(),
                  phase: rand() * Math.PI * 2, orbitAngle: angle });
  }
}

// Partículas de coleta/dano (pool simples de explosões).
const bursts = [];
function burst(position, color, count) {
  const geo = new THREE.BufferGeometry();
  const pos = new Float32Array(count * 3);
  const vel = [];
  for (let i = 0; i < count; i++) {
    pos.set([position.x, position.y, position.z], i * 3);
    vel.push(new THREE.Vector3(
      (Math.random() - 0.5) * 7, Math.random() * 6 + 1, (Math.random() - 0.5) * 7));
  }
  geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  const points = new THREE.Points(geo, new THREE.PointsMaterial({
    color, size: 0.22, transparent: true, opacity: 1 }));
  scene.add(points);
  bursts.push({ points, vel, life: 0.8 });
}
function updateBursts(dt) {
  for (let i = bursts.length - 1; i >= 0; i--) {
    const b = bursts[i];
    b.life -= dt;
    const attr = b.points.geometry.getAttribute("position");
    for (let j = 0; j < b.vel.length; j++) {
      b.vel[j].y -= 9 * dt;
      attr.setXYZ(j,
        attr.getX(j) + b.vel[j].x * dt,
        Math.max(0.1, attr.getY(j) + b.vel[j].y * dt),
        attr.getZ(j) + b.vel[j].z * dt);
    }
    attr.needsUpdate = true;
    b.points.material.opacity = Math.max(0, b.life / 0.8);
    if (b.life <= 0) {
      scene.remove(b.points);
      b.points.geometry.dispose();
      b.points.material.dispose();
      bursts.splice(i, 1);
    }
  }
}

// ----------------------------------------------------------------- estado
let state = "menu"; // menu | playing | paused | ended
let score = 0, collected = 0, lives = CONFIG.lives;
let timeLeft = CONFIG.timeLimit, invulnerable = 0, elapsed = 0;
const playerVel = new THREE.Vector3();
let playerY = 0, velY = 0, grounded = true, facing = 0, walkCycle = 0;
let camYaw = 0.6, camPitch = 0.42, camDist = 15;
const camTarget = new THREE.Vector3();
let best = 0;
try { best = Number(localStorage.getItem("pandora-game3d-best") || 0); } catch (e) { best = 0; }
if (best > 0) $("best-score").textContent = "🏆 Recorde: " + best + " pontos";

function formatTime(seconds) {
  const s = Math.max(0, Math.ceil(seconds));
  return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
}
function updateHud() {
  $("hud-score").textContent = score;
  $("hud-crystals").textContent = collected + "/" + CONFIG.totalCrystals +
    " " + CONFIG.collectible;
  const timeEl = $("hud-time");
  timeEl.textContent = formatTime(timeLeft);
  timeEl.classList.toggle("danger", state === "playing" && timeLeft <= 15);
  $("hud-lives").textContent =
    "♥".repeat(Math.max(0, lives)) + "♡".repeat(Math.max(0, CONFIG.lives - lives));
}
function resetGame() {
  score = 0; collected = 0; lives = CONFIG.lives;
  timeLeft = CONFIG.timeLimit; invulnerable = 0; elapsed = 0;
  player.position.set(0, 0, 6);
  playerVel.set(0, 0, 0); playerY = 0; velY = 0; facing = Math.PI;
  camYaw = 0; camPitch = 0.42; camDist = 15;
  camTarget.copy(player.position);
  player.visible = true;
  spawnCrystals();
  spawnDrones();
  updateHud();
}
function startGame() {
  ensureAudio();
  resetGame();
  state = "playing";
  $("start-screen").hidden = true;
  $("end-screen").hidden = true;
  $("pause-screen").hidden = true;
  sfx.click();
}
function endGame(won, message) {
  state = "ended";
  if (won) {
    const bonus = Math.ceil(timeLeft) * 10;
    score += bonus;
    message += " Bônus de tempo: +" + bonus + " pontos.";
    sfx.win();
    burst(player.position.clone().add(new THREE.Vector3(0, 2, 0)),
          accent.getHex(), 90);
  } else {
    sfx.lose();
  }
  if (score > best) {
    best = score;
    try { localStorage.setItem("pandora-game3d-best", String(best)); } catch (e) {}
  }
  $("end-badge").textContent = won ? "🏆 VITÓRIA" : "FIM DE JOGO";
  $("end-title").textContent = won ? "Você venceu!" : "Fim de jogo";
  $("end-message").textContent = message;
  $("end-score").textContent = score;
  $("end-screen").hidden = false;
  updateHud();
}
function togglePause(force) {
  if (state !== "playing" && state !== "paused") return;
  const pause = force !== undefined ? force : state === "playing";
  state = pause ? "paused" : "playing";
  $("pause-screen").hidden = !pause;
  $("btn-pause").textContent = pause ? "▶ Continuar" : "⏸ Pausar";
}
$("btn-start").addEventListener("click", startGame);
$("btn-restart").addEventListener("click", startGame);
$("btn-resume").addEventListener("click", () => togglePause(false));
$("btn-pause").addEventListener("click", () => { ensureAudio(); togglePause(); });
$("btn-sound").addEventListener("click", () => {
  soundOn = !soundOn;
  $("btn-sound").textContent = soundOn ? "🔊 Som ligado" : "🔇 Som desligado";
  if (soundOn) { ensureAudio(); sfx.click(); }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden && state === "playing") togglePause(true);
});

// ------------------------------------------------------------------ input
const keys = new Set();
document.addEventListener("keydown", (ev) => {
  const key = ev.key.toLowerCase();
  if (["arrowup", "arrowdown", "arrowleft", "arrowright", " "].includes(key)) {
    ev.preventDefault();
  }
  keys.add(key);
  if (key === " " && state === "playing") jump();
  if (key === "p" || key === "escape") togglePause();
  if (key === "enter" && state !== "playing") startGame();
});
document.addEventListener("keyup", (ev) => keys.delete(ev.key.toLowerCase()));

function jump() {
  if (!grounded) return;
  grounded = false;
  velY = 8.6;
  ensureAudio();
  sfx.jump();
}

// Mouse/toque na cena: arrastar gira a câmera; roda do mouse dá zoom.
let dragging = null;
renderer.domElement.addEventListener("pointerdown", (ev) => {
  dragging = { id: ev.pointerId, x: ev.clientX, y: ev.clientY };
  renderer.domElement.setPointerCapture(ev.pointerId);
});
renderer.domElement.addEventListener("pointermove", (ev) => {
  if (!dragging || ev.pointerId !== dragging.id) return;
  camYaw -= (ev.clientX - dragging.x) * 0.0055;
  camPitch = THREE.MathUtils.clamp(
    camPitch + (ev.clientY - dragging.y) * 0.004, 0.08, 1.25);
  dragging.x = ev.clientX; dragging.y = ev.clientY;
});
["pointerup", "pointercancel"].forEach((name) =>
  renderer.domElement.addEventListener(name, () => { dragging = null; }));
renderer.domElement.addEventListener("wheel", (ev) => {
  ev.preventDefault();
  camDist = THREE.MathUtils.clamp(camDist + ev.deltaY * 0.02, 8, 26);
}, { passive: false });

// Joystick virtual + botão de pular (toque).
const joy = { x: 0, y: 0, id: null };
const joystickEl = $("joystick");
const knobEl = $("joystick-knob");
function joyMove(ev) {
  const rect = joystickEl.getBoundingClientRect();
  let dx = ev.clientX - (rect.left + rect.width / 2);
  let dy = ev.clientY - (rect.top + rect.height / 2);
  const max = rect.width / 2 - 8;
  const len = Math.hypot(dx, dy);
  if (len > max) { dx = (dx / len) * max; dy = (dy / len) * max; }
  joy.x = dx / max; joy.y = -dy / max;
  knobEl.style.transform =
    "translate(calc(-50% + " + dx + "px), calc(-50% + " + dy + "px))";
}
joystickEl.addEventListener("pointerdown", (ev) => {
  document.body.classList.add("touch");
  joy.id = ev.pointerId;
  joystickEl.setPointerCapture(ev.pointerId);
  joyMove(ev);
  ev.preventDefault();
});
joystickEl.addEventListener("pointermove", (ev) => {
  if (ev.pointerId === joy.id) joyMove(ev);
});
["pointerup", "pointercancel"].forEach((name) =>
  joystickEl.addEventListener(name, () => {
    joy.id = null; joy.x = 0; joy.y = 0;
    knobEl.style.transform = "translate(-50%, -50%)";
  }));
$("btn-jump").addEventListener("pointerdown", (ev) => {
  document.body.classList.add("touch");
  ev.preventDefault();
  if (state === "playing") jump();
});
window.addEventListener("touchstart", () =>
  document.body.classList.add("touch"), { once: true, passive: true });
window.addEventListener("resize", () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// ------------------------------------------------------------------ loop
function inputVector() {
  let x = joy.x, y = joy.y;
  if (keys.has("w") || keys.has("arrowup")) y += 1;
  if (keys.has("s") || keys.has("arrowdown")) y -= 1;
  if (keys.has("d") || keys.has("arrowright")) x += 1;
  if (keys.has("a") || keys.has("arrowleft")) x -= 1;
  const len = Math.hypot(x, y);
  if (len > 1) { x /= len; y /= len; }
  return { x, y };
}
function nearestCrystal() {
  let bestCrystal = null, bestDist = Infinity;
  crystals.forEach((c) => {
    if (c.taken) return;
    const d = c.group.position.distanceTo(player.position);
    if (d < bestDist) { bestDist = d; bestCrystal = c; }
  });
  return { crystal: bestCrystal, dist: bestDist };
}

function updatePlaying(dt) {
  elapsed += dt;
  timeLeft -= dt;
  invulnerable = Math.max(0, invulnerable - dt);
  if (timeLeft <= 0) {
    timeLeft = 0;
    updateHud();
    endGame(false, "O tempo acabou com " + collected + " de " +
      CONFIG.totalCrystals + " " + CONFIG.collectible + " coletados.");
    return;
  }
  // Movimento relativo à câmera.
  const input = inputVector();
  const sprint = keys.has("shift") ? 1.5 : 1;
  const speed = 9 * sprint;
  const forward = new THREE.Vector3(-Math.sin(camYaw), 0, -Math.cos(camYaw));
  const right = new THREE.Vector3(Math.cos(camYaw), 0, -Math.sin(camYaw));
  const wish = forward.multiplyScalar(input.y).add(right.multiplyScalar(input.x));
  const moving = wish.lengthSq() > 0.001;
  if (moving) wish.normalize().multiplyScalar(speed);
  playerVel.lerp(wish, 1 - Math.exp(-10 * dt));
  player.position.addScaledVector(playerVel, dt);
  // Limites da arena + colisão com pilares.
  const radial = Math.hypot(player.position.x, player.position.z);
  if (radial > ARENA_RADIUS - 1) {
    const scale = (ARENA_RADIUS - 1) / radial;
    player.position.x *= scale; player.position.z *= scale;
  }
  colliders.forEach((c) => {
    const dx = player.position.x - c.x, dz = player.position.z - c.z;
    const d = Math.hypot(dx, dz);
    if (d > 0.001 && d < c.r) {
      player.position.x = c.x + (dx / d) * c.r;
      player.position.z = c.z + (dz / d) * c.r;
    }
  });
  // Pulo/gravidade.
  if (!grounded) {
    velY -= 23 * dt;
    playerY += velY * dt;
    if (playerY <= 0) { playerY = 0; velY = 0; grounded = true; }
  }
  const speedNow = playerVel.length();
  walkCycle += dt * (4 + speedNow * 1.1);
  const bob = grounded && speedNow > 0.6
    ? Math.abs(Math.sin(walkCycle)) * 0.13 : Math.sin(elapsed * 2.2) * 0.04;
  player.position.y = playerY + bob;
  if (speedNow > 0.6) {
    const targetFacing = Math.atan2(playerVel.x, playerVel.z);
    let diff = targetFacing - facing;
    while (diff > Math.PI) diff -= Math.PI * 2;
    while (diff < -Math.PI) diff += Math.PI * 2;
    facing += diff * Math.min(1, 12 * dt);
  }
  player.rotation.y = facing;
  player.rotation.x = THREE.MathUtils.clamp(speedNow * 0.012, 0, 0.16);
  const swing = grounded ? Math.sin(walkCycle) * Math.min(1, speedNow / 8) * 0.8 : -0.7;
  player.userData.arms[0].rotation.x = swing;
  player.userData.arms[1].rotation.x = -swing;
  player.visible = invulnerable <= 0 || Math.floor(elapsed * 10) % 2 === 0;

  // Coleta.
  crystals.forEach((c) => {
    if (c.taken) return;
    const dx = c.group.position.x - player.position.x;
    const dz = c.group.position.z - player.position.z;
    const dy = c.group.position.y - (playerY + 1.1);
    if (Math.hypot(dx, dz) < 1.8 && Math.abs(dy) < 1.75) {
      c.taken = true;
      c.group.visible = false;
      collected += 1;
      score += 100;
      sfx.collect();
      burst(c.group.position.clone(), accent.getHex(), 34);
      if (collected >= CONFIG.totalCrystals) {
        endGame(true, "Todos os " + CONFIG.collectible +
          " foram coletados. A arena é sua!");
        return;
      }
      updateHud();
    }
  });
  if (state !== "playing") return;

  // Drones perseguem (e aceleram conforme você coleta).
  const droneSpeed = Math.min(6.4, 3.4 + collected * 0.28);
  drones.forEach((d) => {
    const toPlayer = player.position.clone()
      .add(new THREE.Vector3(0, 1.3, 0)).sub(d.group.position);
    const dist = toPlayer.length();
    const desired = toPlayer.normalize().multiplyScalar(droneSpeed);
    drones.forEach((other) => {
      if (other === d) return;
      const away = d.group.position.clone().sub(other.group.position);
      const awayDist = away.length();
      if (awayDist > 0.01 && awayDist < 3.4) {
        desired.add(away.normalize().multiplyScalar(2.2));
      }
    });
    d.vel.lerp(desired, 1 - Math.exp(-1.7 * dt));
    d.group.position.addScaledVector(d.vel, dt);
    d.group.position.y = 1.65 + Math.sin(elapsed * 3 + d.phase) * 0.28 +
      Math.max(0, playerY - 0.4) * 0.55;
    const droneRadial = Math.hypot(d.group.position.x, d.group.position.z);
    if (droneRadial > ARENA_RADIUS - 0.8) {
      const scale = (ARENA_RADIUS - 0.8) / droneRadial;
      d.group.position.x *= scale; d.group.position.z *= scale;
    }
    d.group.rotation.y = Math.atan2(
      player.position.x - d.group.position.x,
      player.position.z - d.group.position.z);
    d.group.rotation.x = THREE.MathUtils.clamp(d.vel.length() * 0.045, 0, 0.3);
    if (dist < 1.55 && invulnerable <= 0) {
      lives -= 1;
      invulnerable = 2;
      sfx.hit();
      burst(player.position.clone().add(new THREE.Vector3(0, 1.3, 0)),
            0xff2e4d, 40);
      const knock = player.position.clone().sub(d.group.position);
      knock.y = 0;
      if (knock.lengthSq() > 0.01) {
        playerVel.add(knock.normalize().multiplyScalar(11));
      }
      updateHud();
      if (lives <= 0) {
        endGame(false, "Os " + CONFIG.enemy + " derrubaram você com " +
          collected + " de " + CONFIG.totalCrystals + " " +
          CONFIG.collectible + " coletados.");
      }
    }
  });
  updateHud();
}

function updateAmbient(dt, t) {
  crystals.forEach((c) => {
    if (c.taken) return;
    c.gem.rotation.y += dt * 2.4;
    c.haloRing.rotation.z += dt * 1.4;
    c.group.position.y = c.baseY + Math.sin(t * 2.1 + c.phase) * 0.22;
  });
  const near = nearestCrystal();
  if (near.crystal && state !== "ended") {
    beacon.visible = true;
    beacon.position.x = near.crystal.group.position.x;
    beacon.position.z = near.crystal.group.position.z;
    beacon.material.opacity = 0.16 + Math.sin(t * 4) * 0.07;
    $("hud-distance").textContent = "Próximo " + CONFIG.singular + ": " +
      Math.max(0, Math.round(near.dist)) + "m";
  } else {
    beacon.visible = false;
    $("hud-distance").textContent = CONFIG.objective;
  }
  drones.forEach((d) => {
    d.group.traverse((child) => {
      if (child.name === "rotor") child.rotation.z += dt * 9;
      if (child.name === "blade") child.rotation.y += dt * 26;
    });
    if (state === "menu" || state === "ended") {
      d.orbitAngle += dt * 0.22;
      d.group.position.set(
        Math.cos(d.orbitAngle) * 19,
        2.4 + Math.sin(t * 1.6 + d.phase) * 0.5,
        Math.sin(d.orbitAngle) * 19);
      d.group.rotation.y = -d.orbitAngle;
    }
  });
  scene.traverse((child) => {
    if (child.name === "cap") {
      child.rotation.y += dt * 1.8;
      child.position.y += Math.sin(t * 2 + child.position.x) * dt * 0.12;
    } else if (child.name === "rock") {
      child.rotation.y += dt * 0.16;
      child.position.y = child.userData.baseY +
        Math.sin(t * 0.7 + child.userData.phase) * 0.7;
    }
  });
  const ball = player.getObjectByName("antennaBall");
  if (ball) ball.scale.setScalar(1 + Math.sin(t * 5) * 0.18);
}

const clock = new THREE.Clock();
function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.05);
  const t = clock.elapsedTime;
  if (state === "playing") updatePlaying(dt);
  if (state !== "paused") {
    updateAmbient(dt, t);
    updateBursts(dt);
    if (state === "menu" || state === "ended") {
      camYaw += dt * 0.14; // órbita lenta: a cena vende o jogo no menu
      player.position.y = Math.sin(t * 2.2) * 0.05;
      player.rotation.y = Math.sin(t * 0.5) * 0.5 + Math.PI;
    }
  }
  camTarget.lerp(
    player.position.clone().add(new THREE.Vector3(0, 1.6, 0)),
    1 - Math.exp(-6 * dt));
  camera.position.set(
    camTarget.x + Math.sin(camYaw) * Math.cos(camPitch) * camDist,
    camTarget.y + Math.sin(camPitch) * camDist,
    camTarget.z + Math.cos(camYaw) * Math.cos(camPitch) * camDist);
  camera.lookAt(camTarget);
  renderer.render(scene, camera);
}

resetGame();
state = "menu";
updateHud();
animate();
window.__pandoraGame3dReady = true;
"""
def _game3d_theme(prompt: str) -> dict:
    """Tema do template 3D a partir das palavras do pedido (título/cor/
    objetivo mudam; a mecânica arena/coletar/desviar é a mesma)."""
    text = prompt.lower()
    themes = [
        (("corrida", "carro", "racing", "velocidade", "pista"),
         "anéis de energia", "anel de energia", "drones rivais",
         "#0a1024", "#131c38"),
        (("espaço", "espaco", "nave", "planeta", "galáxia", "galaxia",
          "astronauta", "lua"),
         "cristais estelares", "cristal estelar", "drones sentinelas",
         "#05071a", "#101736"),
        (("oceano", "mar ", "praia", "submarino", "água", "agua"),
         "pérolas luminosas", "pérola luminosa", "drones aquáticos",
         "#04202b", "#0a3542"),
        (("floresta", "natureza", "árvore", "arvore", "jardim"),
         "sementes de luz", "semente de luz", "vespas robóticas",
         "#071a10", "#12301e"),
        (("castelo", "medieval", "dragão", "dragao", "reino", "cavaleiro"),
         "gemas do reino", "gema do reino", "guardiões voadores",
         "#160a2b", "#241243"),
        (("cidade", "urbano", "rua", "prédio", "predio"),
         "núcleos de energia", "núcleo de energia", "drones de patrulha",
         "#0b0f1e", "#1a2138"),
        (("plataforma", "pulo", "pular", "salto"),
         "estrelas cadentes", "estrela cadente", "drones guardiões",
         "#0a0d26", "#181d42"),
        (("tiro", "arena", "combate", "batalha", "guerra"),
         "núcleos de plasma", "núcleo de plasma", "drones de combate",
         "#1a0812", "#2e1220"),
    ]
    for keywords, collectible, singular, enemy, sky, ground in themes:
        if any(word in text for word in keywords):
            break
    else:
        collectible, singular, enemy = "cristais", "cristal", "drones"
        sky, ground = "#070b1e", "#141b36"
    return {
        "collectible": collectible, "singular": singular, "enemy": enemy,
        "sky": sky, "ground": ground,
        "objective": (
            f"Colete todos os {collectible} antes do tempo acabar, "
            f"desviando dos {enemy}. Pule para alcançar os mais altos!"
        ),
    }


def _template_game3d(prompt: str, name: str) -> list[dict]:
    """Fallback FORTE do jogo 3D: arena Three.js completa e jogável
    (coletar cristais fugindo de drones), procedural, sem assets além
    da CDN do Three.js. Rotulado como template no README e no rodapé."""
    title = _title_from(prompt, name)
    accent = _accent(prompt)
    theme = _game3d_theme(prompt)
    esc_title, esc_prompt = html.escape(title), html.escape(prompt)
    esc_objective = html.escape(theme["objective"])
    seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8], 16)
    config = {
        "title": title, "accent": accent, "sky": theme["sky"],
        "ground": theme["ground"], "collectible": theme["collectible"],
        "singular": theme["singular"], "enemy": theme["enemy"],
        "objective": theme["objective"], "seed": seed,
        "totalCrystals": 12, "timeLimit": 90, "lives": 3,
    }
    index = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>{esc_title} — jogo 3D</title>
<link rel="stylesheet" href="styles.css">
<script type="importmap">{THREE_IMPORTMAP}</script>
</head>
<body>
<div id="scene-container" aria-label="Cena 3D do jogo"></div>

<div id="hud" aria-live="polite">
  <div class="pill">⭐ Pontos <strong id="hud-score">0</strong></div>
  <div class="pill">💎 <span id="hud-crystals">0/12</span></div>
  <div class="pill">⏱ <strong id="hud-time">1:30</strong></div>
  <div class="pill" id="hud-lives" title="Vidas">♥♥♥</div>
  <div class="pill pill-wide">🎯 <span id="hud-distance">—</span></div>
</div>

<div id="top-actions">
  <button id="btn-sound" type="button" title="Ligar/desligar o som">🔊 Som ligado</button>
  <button id="btn-pause" type="button" title="Pausar (P)">⏸ Pausar</button>
</div>

<section id="start-screen" class="overlay">
  <div class="panel">
    <p class="badge">JOGO 3D · THREE.JS</p>
    <h1>{esc_title}</h1>
    <p class="objective">{esc_objective}</p>
    <p class="pedido">Pedido: “{esc_prompt}”</p>
    <div class="controls-grid">
      <span><kbd>W A S D</kbd> / <kbd>←↑↓→</kbd> mover</span>
      <span><kbd>Espaço</kbd> pular</span>
      <span><kbd>Shift</kbd> correr</span>
      <span>🖱 arrastar gira a câmera · roda = zoom</span>
      <span>📱 joystick + botão PULAR no toque</span>
      <span><kbd>P</kbd> pausar</span>
    </div>
    <button id="btn-start" class="big" type="button">▶ Jogar</button>
    <p class="best" id="best-score"></p>
    <p class="load-error" id="load-error" hidden>Não foi possível carregar o
    Three.js da CDN ou o WebGL não está disponível neste navegador.
    Verifique a conexão e recarregue a página.</p>
  </div>
</section>

<section id="end-screen" class="overlay" hidden>
  <div class="panel">
    <p class="badge" id="end-badge">FIM DE JOGO</p>
    <h1 id="end-title">Fim de jogo</h1>
    <p class="objective" id="end-message"></p>
    <p class="final-score">Pontuação: <strong id="end-score">0</strong></p>
    <button id="btn-restart" class="big" type="button">↻ Jogar de novo</button>
  </div>
</section>

<section id="pause-screen" class="overlay" hidden>
  <div class="panel small">
    <h1>Pausado</h1>
    <button id="btn-resume" class="big" type="button">▶ Continuar</button>
  </div>
</section>

<div id="touch-controls">
  <div id="joystick" aria-label="Joystick de movimento"><div id="joystick-knob"></div></div>
  <button id="btn-jump" type="button">PULAR</button>
</div>

<footer>Gerado pela Pandora Astra · template estruturado 3D (IA indisponível nesta geração)</footer>
<script>
  // Se o módulo 3D não subir (CDN fora do ar / sem WebGL), avisa na tela.
  setTimeout(function () {{
    if (!window.__pandoraGame3dReady) {{
      var el = document.getElementById("load-error");
      if (el) el.hidden = false;
    }}
  }}, 9000);
</script>
<script type="module" src="game3d.js"></script>
</body>
</html>
"""
    styles = _GAME3D_CSS.replace("__ACCENT__", accent)
    game_js = _GAME3D_JS.replace(
        "__CONFIG_JSON__", json.dumps(config, ensure_ascii=False))
    readme = f"""# {title} — jogo 3D

{prompt}

Jogo 3D jogável gerado pela **Pandora Astra** (template estruturado —
a IA estava indisponível nesta geração; peça uma edição por prompt com
a IA ativa para transformar tema/mecânica do seu jeito).

## Objetivo
{theme["objective"]}

## Como jogar
Abra `index.html` (ou o preview da Pandora Astra) e clique em **Jogar**.
Precisa de internet para carregar o Three.js da CDN (único recurso
externo; todo o resto é procedural, sem imagens/modelos/sons externos).

- **WASD / setas** — mover · **Espaço** — pular · **Shift** — correr
- **Mouse** — arrastar gira a câmera, roda do mouse dá zoom
- **Toque** — joystick virtual + botão PULAR
- **P** — pausar · botão de som liga/desliga os efeitos (WebAudio)

Colete os {theme["collectible"]} (100 pontos cada), desvie dos
{theme["enemy"]} (cada toque custa 1 vida; você tem 3) e termine antes
do tempo para ganhar bônus. O feixe de luz marca o item mais próximo.

## Arquivos
- `index.html` — página, HUD e telas (início/fim/pausa) + importmap do Three.js {THREE_VERSION}
- `styles.css` — visual do HUD/painéis/controles de toque
- `game3d.js` — cena Three.js/WebGL, física simples, drones, partículas e som
"""
    return [
        {"path": "index.html", "content": index},
        {"path": "styles.css", "content": styles},
        {"path": "game3d.js", "content": game_js},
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
    if kind == "game3d":
        return _template_game3d(prompt, name)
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


# ---------------------------------------------------------------------------
# Capa do jogo gerada na GPU A10 (SDXL local via services/image_gen.py)
#
# Ao criar jogo 2D/3D, o Builder tenta gerar assets/capa.png (1216x832)
# com o SDXL local, na MESMA fila única da GPU dos jobs de imagem e
# cobrando a cota diária de imagens do plano (kind 'image_generation',
# reserva atômica; reembolso se reservou e falhou). Qualquer problema —
# GPU/modelo indisponível, fila ocupada além do teto, timeout, cota de
# imagem estourada ou storage sem espaço — vira fallback procedural
# HONESTO registrado em gpu_asset {status: "fallback", reason}: o jogo
# é entregue do mesmo jeito (visual procedural do código/template),
# nunca trava/falha o job e nunca cobra a cota de imagem.
#
# Sucesso: o PNG binário entra em project_files com storage_path (o
# mesmo mecanismo dos uploads), então preview, ZIP, checkpoint e
# executável já o incluem; o index.html ganha um overlay de capa
# clicável "clique para jogar" injetado deterministicamente (IA e
# template), salvo se o código já referenciar assets/capa.png.
# ---------------------------------------------------------------------------

COVER_PATH = "assets/capa.png"
COVER_WIDTH, COVER_HEIGHT = 1216, 832

# Gênero (palavras do pedido em PT) -> cena da capa em inglês (o SDXL
# base responde bem melhor a prompt em inglês; o pedido original entra
# junto para o tema específico do usuário não se perder).
_COVER_GENRES = [
    (("corrida", "carro", "racing", "velocidade", "pista", "moto"),
     "high-speed racing game, futuristic race track, motion blur, "
     "neon lights"),
    (("espaço", "espaco", "nave", "planeta", "galáxia", "galaxia",
      "astronauta", "lua", "estrela"),
     "space adventure game, astronaut hero, colorful nebula, planets "
     "and stars"),
    (("oceano", "mar ", "praia", "submarino", "água", "agua", "pirata"),
     "ocean adventure game, turquoise waves, treasure island, "
     "sunlight through water"),
    (("floresta", "natureza", "árvore", "arvore", "jardim", "selva"),
     "enchanted forest game, glowing plants, magical light rays "
     "between giant trees"),
    (("castelo", "medieval", "dragão", "dragao", "reino", "cavaleiro",
      "fantasia", "mago"),
     "epic fantasy game, majestic castle, dragon flying over a "
     "kingdom at sunset"),
    (("cidade", "urbano", "rua", "prédio", "predio", "neon", "cyberpunk"),
     "neon cyberpunk city game, rainy streets, glowing signs, "
     "futuristic skyline"),
    (("plataforma", "pulo", "pular", "salto"),
     "colorful platformer game, floating islands, cheerful hero "
     "jumping between platforms"),
    (("tiro", "arena", "combate", "batalha", "guerra", "zumbi"),
     "action arena game, heroic character facing robotic enemies, "
     "dramatic lighting"),
    (("futebol", "bola", "esporte", "basquete"),
     "sports game, packed stadium under floodlights, dynamic action"),
    (("terror", "medo", "assombrado", "fantasma"),
     "spooky horror game, haunted mansion, fog and moonlight"),
]


def cover_image_prompt(kind: str, prompt: str, name: str) -> tuple[str, str]:
    """(prompt, negative_prompt) da capa SDXL a partir do pedido/gênero."""
    text = prompt.lower()
    genre = next(
        (scene for keywords, scene in _COVER_GENRES
         if any(word in text for word in keywords)),
        "colorful adventure game world, heroic main character, "
        "magical landscape")
    dimension = "3D game" if kind == "game3d" else "2D game"
    title = _title_from(prompt, name)
    image_prompt = (
        f"vibrant {dimension} cover art, {genre}, "
        f"inspired by the game \"{title}\": {prompt.strip()[:300]}, "
        "dynamic composition, rich detail, digital painting, "
        "cinematic lighting, no text, no letters, no logo, no watermark"
    )
    negative = (image_gen_service.DEFAULT_NEGATIVE
                + ", text, letters, words, logo, signature, frame, border")
    return image_prompt, negative


def _cover_fallback(reason_code: str, reason: str, progress_cb) -> tuple[dict, None]:
    progress_cb(88, "Sem capa GPU — seguindo com o visual procedural "
                    "do jogo")
    return {"status": "fallback", "reason_code": reason_code,
            "reason": reason, "path": None}, None


def attempt_game_cover(settings: Settings, user, workspace_id: int,
                       job_id: int, kind: str, prompt: str, name: str,
                       *, text_total_bytes: int,
                       existing_cover_bytes: int = 0,
                       progress_cb) -> tuple[dict, Path | None]:
    """Tenta gerar a capa na GPU. NUNCA levanta: devolve (gpu_asset,
    caminho temporário do PNG ou None em fallback).

    Ordem pensada p/ não cobrar à toa: disponibilidade, storage e cota
    são pré-checados antes de esperar a fila; a reserva atômica da cota
    de imagem acontece já com a GPU ocupada, e qualquer falha depois
    dela reembolsa uma vez. O chamador move o PNG p/ o projeto
    (write_binary_project_file) ou apaga o temporário; se o job falhar
    depois do sucesso aqui sem persistir a capa, o chamador reembolsa
    a cota de imagem (o asset não foi entregue).
    """
    progress_cb(82, "Gerando capa na GPU A10")
    state = image_gen_service.availability(settings)
    if not state["available"]:
        return _cover_fallback(
            "gpu_unavailable",
            "GPU/modelo de imagem indisponível neste ambiente: "
            f"{state['reason']} O jogo foi gerado com o visual "
            "procedural do próprio código, sem capa gerada por IA.",
            progress_cb)
    # Storage: a capa conta na cota do plano. Pré-checagem com a
    # estimativa do PNG; o tamanho real é conferido depois da geração.
    plan = plan_for_user(user)
    headroom = (plan["storage_bytes"] - storage_used_bytes(user["id"])
                - text_total_bytes + existing_cover_bytes)
    if headroom < image_gen_service.ESTIMATED_PNG_BYTES:
        return _cover_fallback(
            "storage",
            f"Sem espaço de armazenamento no plano {plan['name']} para "
            "a capa gerada na GPU. O jogo foi gerado com o visual "
            "procedural do próprio código, sem capa gerada por IA.",
            progress_cb)
    try:
        image_gen_service.check_image_quota(settings, user)
    except QuotaExceeded as exc:
        return _cover_fallback(
            "image_quota",
            f"{exc.message} O jogo foi gerado com o visual procedural "
            "do próprio código, sem capa gerada por IA (a cota de "
            "geração do Builder segue valendo normalmente).",
            progress_cb)

    image_prompt, negative = cover_image_prompt(kind, prompt, name)
    request = {
        "prompt": image_prompt,
        "negative_prompt": negative,
        "width": COVER_WIDTH,
        "height": COVER_HEIGHT,
        "steps": 28,
        "guidance_scale": 7.0,
        "seed": image_gen_service.new_seed(),
    }
    output = (settings.storage_dir / "game-assets-tmp"
              / f"job-{job_id}-capa.png")
    reserved = False

    def _refund(reason: str) -> None:
        if reserved:
            record_usage(
                user["id"], workspace_id,
                f"{image_gen_service.KIND}_refund", -1,
                {"job_id": job_id, "source": "builder_game_cover",
                 "reason": reason[:200]})

    def _image_progress(progress: int, stage: str) -> None:
        # Progresso real do SDXL (20 carregando → 25..90 nos steps)
        # mapeado p/ a faixa 82..88 do job do Builder, com os steps.
        mapped = 82 + round(6 * max(0, min(70, progress - 20)) / 70)
        progress_cb(mapped, f"Gerando capa na GPU A10 — {stage}")

    try:
        progress_cb(82, "Gerando capa na GPU A10 (aguardando a fila "
                        "da GPU)")
        with image_gen_service.gpu_slot(
                image_gen_service.gpu_wait_timeout_seconds()):
            # Governor 'render' p/ contabilidade, igual ao job de
            # imagem (timeout segue sem slot: quem serializa é a fila
            # única da GPU acima; sem trava global).
            with governor.slot("render", settings.data_dir, timeout=10,
                               caller="builder_game_cover", ceiling=2):
                reserve_daily_kind(
                    settings, user, workspace_id,
                    image_gen_service.KIND, "imagens",
                    {"reserved": True, "source": "builder_game_cover",
                     "job_id": job_id, "kind": kind,
                     "width": COVER_WIDTH, "height": COVER_HEIGHT},
                    limit=image_gen_service.image_daily_limit(
                        settings, user))
                reserved = True
                outcome = image_gen_service.generate_image(
                    settings, request, output, _image_progress)
    except image_gen_service.GpuBusy as exc:
        _refund(str(exc))
        return _cover_fallback(
            "gpu_busy",
            f"{exc} O jogo foi gerado com o visual procedural do "
            "próprio código, sem capa gerada por IA e sem cobrar a "
            "cota de imagem.", progress_cb)
    except QuotaExceeded as exc:  # corrida: cota acabou na espera
        return _cover_fallback(
            "image_quota",
            f"{exc.message} O jogo foi gerado com o visual procedural "
            "do próprio código, sem capa gerada por IA.", progress_cb)
    except TimeoutError as exc:
        _refund(str(exc))
        output.unlink(missing_ok=True)
        return _cover_fallback(
            "timeout",
            f"A geração da capa na GPU excedeu o tempo limite ({exc}). "
            "O jogo foi gerado com o visual procedural do próprio "
            "código, sem capa gerada por IA e com a cota de imagem "
            "reembolsada.", progress_cb)
    except Exception as exc:  # ImageUnavailable, falha do worker etc.
        _refund(str(exc))
        output.unlink(missing_ok=True)
        return _cover_fallback(
            "generation_failed",
            f"A geração da capa na GPU falhou: {str(exc)[:300]} O jogo "
            "foi gerado com o visual procedural do próprio código, sem "
            "capa gerada por IA e com a cota de imagem reembolsada.",
            progress_cb)

    size = output.stat().st_size if output.is_file() else 0
    valid_png = (size > 0
                 and output.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n")
    if not valid_png or size > headroom:
        _refund("capa inválida ou acima do storage do plano")
        output.unlink(missing_ok=True)
        reason = (
            "A capa gerada não coube no armazenamento do plano "
            f"{plan['name']}." if valid_png else
            "A GPU não produziu um PNG válido para a capa.")
        return _cover_fallback(
            "storage" if valid_png else "generation_failed",
            f"{reason} O jogo foi gerado com o visual procedural do "
            "próprio código, sem capa gerada por IA e com a cota de "
            "imagem reembolsada.", progress_cb)

    progress_cb(88, "Capa gerada na GPU A10")
    gpu_asset = {
        "status": "generated",
        "source": outcome.get("source") or "sdxl-local",
        "model": outcome.get("model") or image_gen_service.MODEL_NAME,
        "vram_peak_mb": outcome.get("vram_peak_mb"),
        "duration_seconds": outcome.get("duration_seconds"),
        "path": COVER_PATH,
        "size_bytes": size,
        "seed": outcome.get("seed") or request["seed"],
        "width": outcome.get("width") or COVER_WIDTH,
        "height": outcome.get("height") or COVER_HEIGHT,
    }
    return gpu_asset, output


def inject_cover_overlay(files: list[dict], title: str) -> list[dict]:
    """Referencia assets/capa.png no index.html com overlay clicável.

    Determinístico e idempotente: se o código (IA ou template) já
    referencia a capa, nada é injetado. O clique remove o overlay e
    aciona o botão de iniciar/reiniciar do jogo quando existe
    (#btn-start/#start/#restart), p/ o jogo começar fresco. Só é
    chamado quando a capa foi realmente gerada — em fallback o
    index.html fica intacto, sem referência quebrada.
    """
    files = [dict(f) for f in files]
    index = next((f for f in files if f["path"] == "index.html"), None)
    if index is None or COVER_PATH in index["content"]:
        return files
    esc_title = html.escape(title or "Meu jogo")
    overlay = f"""<div id="pandora-capa-overlay" role="button" tabindex="0" aria-label="Clique para jogar" style="position:fixed;inset:0;z-index:9999;cursor:pointer;background:#070b1e;font-family:system-ui,-apple-system,'Segoe UI',sans-serif">
<img src="{COVER_PATH}" alt="Capa do jogo {esc_title}" style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover">
<div style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;padding:32px 16px;background:linear-gradient(transparent 42%,rgba(3,5,14,.85));color:#f4f6fc;text-align:center">
<h1 style="margin:0 0 14px;font-size:clamp(28px,6vw,52px);line-height:1.1;text-shadow:0 4px 24px rgba(0,0,0,.7)">{esc_title}</h1>
<button type="button" style="font:inherit;font-size:20px;font-weight:800;cursor:pointer;background:#8366ff;color:#fff;border:0;border-radius:14px;padding:14px 42px;box-shadow:0 8px 30px rgba(0,0,0,.5)">▶ Clique para jogar</button>
<p style="margin:14px 0 0;font-size:13px;color:rgba(244,246,252,.75)">Capa gerada na GPU A10 (SDXL local) · {COVER_PATH}</p>
</div>
</div>
<script>(function(){{var o=document.getElementById("pandora-capa-overlay");if(!o)return;function start(){{o.remove();var b=document.querySelector("#btn-start,#start,#restart,[data-action='start']");if(b)b.click();}}o.addEventListener("click",start);o.addEventListener("keydown",function(e){{if(e.key==="Enter"||e.key===" "){{e.preventDefault();start();}}}});}})();</script>
"""
    body = re.search(r"<body[^>]*>", index["content"], re.IGNORECASE)
    if body:
        index["content"] = (index["content"][:body.end()] + "\n" + overlay
                            + index["content"][body.end():])
    else:
        index["content"] = overlay + index["content"]
    readme = next((f for f in files if f["path"] == "README.md"), None)
    if readme is not None and COVER_PATH not in readme["content"]:
        readme["content"] += (
            f"\n\n## Capa do jogo\n\n`{COVER_PATH}` foi gerada na GPU "
            "A10 (SDXL local) e aparece como tela inicial clicável "
            "(\"clique para jogar\") ao abrir o `index.html`.\n")
    return files


def write_binary_project_file(settings: Settings, project_id: int,
                              path: str, source: Path) -> dict:
    """Grava arquivo binário no projeto (content NULL + storage_path,
    mesmo mecanismo dos uploads): preview/ZIP/checkpoint/executável o
    incluem pelo storage_path e o size_bytes conta na cota de storage.
    A versão anterior, se houver, vai p/ file_versions (cópia binária).
    Move ``source`` p/ o storage (o temporário deixa de existir)."""
    now = now_iso()
    size = source.stat().st_size
    existing = db.query_one(
        "SELECT * FROM project_files WHERE project_id = ? AND path = ?",
        (project_id, path))
    if existing:
        file_id = existing["id"]
        version_id = db.execute(
            "INSERT INTO file_versions"
            " (project_id, file_id, path, content, storage_path,"
            "  size_bytes, created_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
            (project_id, file_id, path, existing["content"],
             existing["size_bytes"], now))
        if existing["storage_path"]:
            old = settings.storage_dir / existing["storage_path"]
            if old.is_file():
                relative = (f"file_versions/{project_id}/"
                            f"{version_id}_{Path(path).name}")
                target = settings.storage_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(old, target)
                db.execute(
                    "UPDATE file_versions SET storage_path = ?"
                    " WHERE id = ?", (relative, version_id))
    else:
        file_id = db.execute(
            "INSERT INTO project_files"
            " (project_id, path, content, storage_path, size_bytes,"
            "  created_at, updated_at) VALUES (?, ?, NULL, '', ?, ?, ?)",
            (project_id, path, size, now, now))
    relative = f"projects/{project_id}/{file_id}_{Path(path).name}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    if existing and existing["storage_path"] \
            and existing["storage_path"] != relative:
        (settings.storage_dir / existing["storage_path"]).unlink(
            missing_ok=True)
    db.execute(
        "UPDATE project_files SET content = NULL, storage_path = ?,"
        " size_bytes = ?, updated_at = ? WHERE id = ?",
        (relative, size, now, file_id))
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?",
               (now, project_id))
    return {"id": file_id, "path": path, "size_bytes": size}
