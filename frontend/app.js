"use strict";
/* Pandora Astra SPA (vanilla, sem build step). Tudo ligado à API real. */

const $ = (sel) => document.querySelector(sel);
const state = {
  user: null, workspace: null, provider: null,
  view: "home", conversationId: null, projectId: null, fileId: null,
  projects: [], conversations: [], authMode: "login",
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtDate(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
}
function fmtBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1024 ** 2) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 ** 3) return (n / 1024 ** 2).toFixed(1) + " MB";
  return (n / 1024 ** 3).toFixed(2) + " GB";
}
let toastTimer = null;
function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 5200);
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    signal: options.signal || AbortSignal.timeout(20000),
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try { data = await resp.json(); } catch { /* sem corpo JSON */ }
  if (!resp.ok) {
    const message = data?.error?.message || `Erro HTTP ${resp.status}`;
    const err = new Error(message);
    err.status = resp.status;
    throw err;
  }
  return data;
}

/* ---------- Tema ---------- */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("pandora-theme", theme);
}
applyTheme(localStorage.getItem("pandora-theme") || "dark");
$("#theme-toggle").addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
});

/* ---------- Autenticação: login, cadastro e recuperação são telas separadas ---------- */
const AUTH_VIEWS = ["#login-view", "#register-view", "#reset-view", "#recovery-view"];
function showOnly(viewSel) {
  for (const sel of AUTH_VIEWS) { const el = $(sel); if (el) el.hidden = sel !== viewSel; }
  $("#shell").hidden = viewSel !== null;
}
function bindShowPassword(checkboxSel, inputSels) {
  $(checkboxSel).addEventListener("change", (ev) => {
    const type = ev.target.checked ? "text" : "password";
    for (const sel of inputSels) $(sel).type = type;
  });
}
bindShowPassword("#login-show-password", ["#login-password"]);
bindShowPassword("#register-show-password", ["#register-password", "#register-password-confirm"]);

let loginSubmitting = false;
$("#login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (loginSubmitting) return;
  const errEl = $("#login-error"), okEl = $("#login-ok"), btn = $("#login-submit");
  errEl.hidden = true; okEl.hidden = true;
  loginSubmitting = true; btn.disabled = true; btn.textContent = "Entrando…";
  try {
    await api("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email: $("#login-email").value.trim(), password: $("#login-password").value }),
    });
    okEl.textContent = "Entrando…"; okEl.hidden = false;
    history.replaceState(null, "", "/");
    if (!(await boot())) {
      errEl.textContent = "Login aceito, mas a sessão não foi mantida neste navegador. Tente entrar de novo; se continuar, peça um link de redefinição ao suporte.";
      errEl.hidden = false; okEl.hidden = true;
    }
  } catch (err) {
    errEl.textContent = err.message; errEl.hidden = false;
  } finally {
    loginSubmitting = false; btn.disabled = false; btn.textContent = "Entrar";
  }
});

let registerSubmitting = false;
$("#register-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (registerSubmitting) return; // duplo clique/Enter não reenvia
  const errEl = $("#register-error"), okEl = $("#register-ok"), btn = $("#register-submit");
  errEl.hidden = true; okEl.hidden = true;
  const password = $("#register-password").value;
  if (password !== $("#register-password-confirm").value) {
    errEl.textContent = "As senhas não conferem. Digite a mesma senha nos dois campos.";
    errEl.hidden = false; return;
  }
  registerSubmitting = true; btn.disabled = true; btn.textContent = "Criando conta…";
  try {
    await api("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify({ name: $("#register-name").value.trim(), email: $("#register-email").value.trim(), password }),
    });
    okEl.textContent = "Conta criada. Entrando…"; okEl.hidden = false;
    history.replaceState(null, "", "/");
    if (!(await boot())) {
      errEl.textContent = "Sua conta foi criada, mas a sessão não foi mantida neste navegador. Entre pela tela de login com o e-mail e a senha que você acabou de cadastrar.";
      errEl.hidden = false; okEl.hidden = true;
    }
  } catch (err) {
    if (err.status === 409 && (await boot())) return; // já logado: entra direto
    errEl.textContent = err.status === 409
      ? "Já existe conta com este e-mail. Entre pela tela de login — ou peça um link de redefinição ao suporte."
      : err.message;
    errEl.hidden = false;
  } finally {
    registerSubmitting = false; btn.disabled = false; btn.textContent = "Criar conta";
  }
});

$("#btn-logout").addEventListener("click", async () => {
  await api("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
  location.href = "/entrar";
});

/* ---------- Navegação ---------- */
function navigate(view, params = {}) {
  state.view = view;
  Object.assign(state, params);
  document.querySelectorAll(".nav-item").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".bottom-nav button[data-view]").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  $("#sidebar").classList.remove("open");
  const renderers = {
    home: renderHome, conversations: renderConversations, chat: renderChat,
    projects: renderProjects, project: renderProject, tasks: renderTasks,
    usage: renderUsage, plans: renderPlans, settings: renderSettings,
  };
  (renderers[view] || renderHome)().catch((err) => toast(err.message));
}
document.querySelectorAll("[data-view]").forEach((b) =>
  b.addEventListener("click", () => navigate(b.dataset.view)));
$("#sidebar-toggle").addEventListener("click", () =>
  $("#sidebar").classList.toggle("collapsed"));
$("#mobile-menu").addEventListener("click", () =>
  $("#sidebar").classList.toggle("open"));
$("#btn-new-chat").addEventListener("click", () => newConversation());
$("#bottom-create").addEventListener("click", () => navigate("home"));

async function newConversation(firstMessage) {
  const { conversation } = await api("/api/v1/conversations", {
    method: "POST", body: JSON.stringify({ title: "Nova conversa" }),
  });
  navigate("chat", { conversationId: conversation.id });
  if (firstMessage) {
    // Aguarda a tela do chat montar e envia a primeira mensagem.
    setTimeout(() => sendChatMessage(firstMessage), 60);
  }
}

/* ---------- Modal genérico ---------- */
function openModal(title, fieldsHtml, onSubmit, submitLabel = "Salvar") {
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal" role="dialog" aria-label="${esc(title)}">
      <h3>${esc(title)}</h3>
      <form>${fieldsHtml}
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
          <button type="submit" class="btn btn-primary">${esc(submitLabel)}</button>
        </div>
      </form>
    </div>`;
  document.body.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.querySelector("[data-close]").addEventListener("click", close);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
  backdrop.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await onSubmit(new FormData(e.target)); close(); }
    catch (err) { toast(err.message); }
  });
  backdrop.querySelector("input,textarea")?.focus();
}

function newProjectModal(afterCreate) {
  openModal("Novo projeto", `
    <label class="field">Nome do projeto
      <input name="name" required maxlength="120" placeholder="Ex.: Meu site">
    </label>
    <label class="field">Descrição (opcional)
      <textarea name="description" rows="3" maxlength="500"></textarea>
    </label>`, async (form) => {
    const { project } = await api("/api/v1/projects", {
      method: "POST",
      body: JSON.stringify({ name: form.get("name"), description: form.get("description") || "" }),
    });
    toast("Projeto criado.");
    if (afterCreate) afterCreate(project);
    else navigate("project", { projectId: project.id });
  }, "Criar projeto");
}

/* ---------- Home ---------- */
async function renderHome() {
  const [{ projects }, { conversations }] = await Promise.all([
    api("/api/v1/projects"), api("/api/v1/conversations"),
  ]);
  state.projects = projects; state.conversations = conversations;
  const aiOff = state.provider && state.provider.status !== "configured";
  $("#content").innerHTML = `
    <section class="hero">
      <img src="/assets/logo.svg" alt="">
      <h1>O que vamos criar hoje?</h1>
      <p class="muted">Transforme suas ideias em projetos, experiências e resultados.</p>
      ${aiOff ? `<div class="banner banner-warn"><strong>IA não configurada.</strong>
        O chat salva suas mensagens, mas as respostas só funcionam após configurar o
        provedor Azure OpenAI no servidor (veja Configurações).</div>` : ""}
      <div class="composer">
        <textarea id="home-composer" placeholder="Descreva o que você quer criar..." rows="2"></textarea>
        <div class="composer-bar">
          <span class="muted small">${state.provider?.deployment
            ? "Modelo: " + esc(state.provider.deployment) : "Nenhum modelo configurado"}</span>
          <span class="spacer"></span>
          <button id="home-send" class="btn btn-primary" type="button">Enviar</button>
        </div>
      </div>
      <div class="shortcuts">
        <button class="shortcut" id="sc-chat" type="button">Nova conversa</button>
        <button class="shortcut" id="sc-project" type="button">Criar projeto</button>
        <button class="shortcut" id="sc-doc" type="button">Escrever documento</button>
        <button class="shortcut" type="button" disabled>Gerar imagem<span class="soon">em breve</span></button>
        <button class="shortcut" type="button" disabled>Criar vídeo<span class="soon">em breve</span></button>
        <button class="shortcut" type="button" disabled>Criar jogo<span class="soon">em breve</span></button>
        <button class="shortcut" type="button" disabled>Criar automação<span class="soon">em breve</span></button>
      </div>
    </section>
    <h2 class="section-title">Projetos recentes</h2>
    ${projects.length ? `<div class="cards">${projects.slice(0, 6).map((p) => `
      <button class="card" data-project="${p.id}" type="button">
        <h3>${esc(p.name)}</h3>
        <div class="muted small">${esc(p.description || "Sem descrição")}</div>
        <div class="muted small">${p.file_count} arquivo(s) · ${fmtBytes(p.size_bytes)} · ${fmtDate(p.updated_at)}</div>
      </button>`).join("")}</div>`
      : `<div class="empty">Nenhum projeto ainda.<br>
         <button class="btn btn-primary" id="empty-project" type="button" style="margin-top:12px">Criar primeiro projeto</button></div>`}
    <h2 class="section-title">Conversas recentes</h2>
    ${conversations.length ? `<div class="list">${conversations.slice(0, 5).map((c) => `
      <button class="row-item" data-conv="${c.id}" type="button">
        <span class="grow"><strong>${esc(c.title)}</strong>
        <span class="muted small"> · ${c.message_count} mensagem(ns)</span></span>
        <span class="muted small">${fmtDate(c.updated_at)}</span>
      </button>`).join("")}</div>`
      : `<div class="empty">Nenhuma conversa ainda. Descreva uma ideia no campo acima.</div>`}`;

  const send = () => {
    const text = $("#home-composer").value.trim();
    if (text) newConversation(text).catch((e) => toast(e.message));
  };
  $("#home-send").addEventListener("click", send);
  $("#home-composer").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  });
  $("#sc-chat").addEventListener("click", () => newConversation());
  $("#sc-project").addEventListener("click", () => newProjectModal());
  $("#empty-project")?.addEventListener("click", () => newProjectModal());
  $("#sc-doc").addEventListener("click", () => {
    newProjectModal(async (project) => {
      await api(`/api/v1/projects/${project.id}/files`, {
        method: "PUT",
        body: JSON.stringify({ path: "documento.md", content: "# " + project.name + "\n\n" }),
      });
      navigate("project", { projectId: project.id });
    });
  });
  document.querySelectorAll("[data-project]").forEach((b) =>
    b.addEventListener("click", () => navigate("project", { projectId: +b.dataset.project })));
  document.querySelectorAll("[data-conv]").forEach((b) =>
    b.addEventListener("click", () => navigate("chat", { conversationId: +b.dataset.conv })));
}

/* ---------- Conversas / Chat ---------- */
async function renderConversations() {
  const { conversations } = await api("/api/v1/conversations");
  state.conversations = conversations;
  $("#content").innerHTML = `
    <div class="page-head"><h2>Conversas</h2><span class="spacer"></span>
      <button class="btn btn-primary" id="new-conv" type="button">+ Nova conversa</button></div>
    ${conversations.length ? `<div class="list">${conversations.map((c) => `
      <div class="row-item">
        <button class="grow" data-conv="${c.id}" type="button"
          style="background:none;border:none;color:inherit;text-align:left;cursor:pointer">
          <strong>${esc(c.title)}</strong>
          <div class="muted small">${c.message_count} mensagem(ns) · ${fmtDate(c.updated_at)}</div>
        </button>
        <button class="btn btn-danger" data-del-conv="${c.id}" type="button">Excluir</button>
      </div>`).join("")}</div>`
      : `<div class="empty">Nenhuma conversa ainda.</div>`}`;
  $("#new-conv").addEventListener("click", () => newConversation());
  document.querySelectorAll("[data-conv]").forEach((b) =>
    b.addEventListener("click", () => navigate("chat", { conversationId: +b.dataset.conv })));
  document.querySelectorAll("[data-del-conv]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Excluir esta conversa e suas mensagens?")) return;
      await api(`/api/v1/conversations/${b.dataset.delConv}`, { method: "DELETE" });
      renderConversations();
    }));
}

async function renderChat() {
  const { conversation, messages } = await api(`/api/v1/conversations/${state.conversationId}`);
  const aiOff = state.provider && state.provider.status !== "configured";
  $("#content").innerHTML = `
    <div class="chat-wrap">
      <div class="page-head" style="margin-bottom:10px">
        <button class="btn btn-ghost" id="back-convs" type="button">← Conversas</button>
        <h2 style="font-size:19px">${esc(conversation.title)}</h2>
      </div>
      ${aiOff ? `<div class="banner banner-warn" style="margin:0 0 12px;max-width:none">
        <strong>IA não configurada.</strong> Suas mensagens ficam salvas; as respostas
        passam a funcionar quando o provedor Azure OpenAI for configurado no servidor.</div>` : ""}
      <div class="messages" id="messages">
        ${messages.map(msgHtml).join("") ||
          `<div class="empty">Envie a primeira mensagem para começar.</div>`}
      </div>
      <div class="chat-composer">
        <textarea id="chat-input" placeholder="Escreva sua mensagem..." rows="2"></textarea>
        <div class="composer-bar">
          <span class="muted small">Enter envia · Shift+Enter quebra linha</span>
          <span class="spacer"></span>
          <button id="chat-send" class="btn btn-primary" type="button">Enviar</button>
        </div>
      </div>
    </div>`;
  scrollMessages();
  $("#back-convs").addEventListener("click", () => navigate("conversations"));
  const submit = () => {
    const text = $("#chat-input").value.trim();
    if (!text) return;
    $("#chat-input").value = "";
    sendChatMessage(text);
  };
  $("#chat-send").addEventListener("click", submit);
  $("#chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
  });
  $("#chat-input").focus();
}

function msgHtml(m) {
  return `<div class="msg ${m.role}">
    <div class="msg-role">${m.role === "user" ? "Você" : "Pandora Astra"}</div>
    ${esc(m.content)}</div>`;
}
function scrollMessages() {
  const el = $("#messages");
  if (el) el.scrollTop = el.scrollHeight;
}

async function sendChatMessage(text) {
  const box = $("#messages");
  if (!box) return;
  box.querySelector(".empty")?.remove();
  box.insertAdjacentHTML("beforeend", msgHtml({ role: "user", content: text }));
  scrollMessages();
  const sendBtn = $("#chat-send");
  if (sendBtn) sendBtn.disabled = true;
  try {
    const resp = await fetch(`/api/v1/chat/conversations/${state.conversationId}/stream`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: text }),
    });
    if (!resp.ok) {
      let message = `Erro HTTP ${resp.status}`;
      try { message = (await resp.json())?.error?.message || message; } catch { /* ok */ }
      toast(message);
      return;
    }
    const bubble = document.createElement("div");
    bubble.className = "msg assistant";
    bubble.innerHTML = `<div class="msg-role">Pandora Astra</div><span class="stream-text"></span>`;
    box.appendChild(bubble);
    const textEl = bubble.querySelector(".stream-text");
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n");
      buffer = events.pop();
      for (const raw of events) {
        const dataLine = raw.split("\n").find((l) => l.startsWith("data:"));
        if (!dataLine) continue;
        const data = JSON.parse(dataLine.slice(5));
        if (raw.includes("event: response.delta")) {
          textEl.textContent += data.delta;
          scrollMessages();
        } else if (raw.includes("event: response.failed")) {
          toast(data.error || "A IA falhou ao responder.");
          bubble.remove();
        }
      }
    }
  } catch (err) {
    toast("Falha de conexão ao enviar: " + err.message);
  } finally {
    if (sendBtn) sendBtn.disabled = false;
    scrollMessages();
  }
}

/* ---------- Projetos ---------- */
async function renderProjects() {
  const { projects } = await api("/api/v1/projects");
  state.projects = projects;
  $("#content").innerHTML = `
    <div class="page-head"><h2>Projetos</h2><span class="spacer"></span>
      <button class="btn btn-primary" id="new-project" type="button">+ Novo projeto</button></div>
    ${projects.length ? `<div class="cards">${projects.map((p) => `
      <button class="card" data-project="${p.id}" type="button">
        <h3>${esc(p.name)}</h3>
        <div class="muted small">${esc(p.description || "Sem descrição")}</div>
        <div class="muted small">${p.file_count} arquivo(s) · ${fmtBytes(p.size_bytes)}</div>
        <div class="muted small">Atualizado em ${fmtDate(p.updated_at)}</div>
      </button>`).join("")}</div>`
      : `<div class="empty">Nenhum projeto ainda.</div>`}`;
  $("#new-project").addEventListener("click", () => newProjectModal());
  document.querySelectorAll("[data-project]").forEach((b) =>
    b.addEventListener("click", () => navigate("project", { projectId: +b.dataset.project })));
}

async function renderProject() {
  const { project, files } = await api(`/api/v1/projects/${state.projectId}`);
  if (!files.some((f) => f.id === state.fileId)) state.fileId = files[0]?.id ?? null;
  $("#content").innerHTML = `
    <div class="page-head">
      <button class="btn btn-ghost" id="back-projects" type="button">← Projetos</button>
      <h2>${esc(project.name)}</h2><span class="spacer"></span>
      <a class="btn" href="/api/v1/projects/${project.id}/download.zip">Baixar ZIP</a>
      <button class="btn btn-danger" id="del-project" type="button">Excluir projeto</button>
    </div>
    ${project.description ? `<p class="muted">${esc(project.description)}</p>` : ""}
    <div class="project-layout">
      <div class="file-list">
        <strong style="padding:4px 10px">Arquivos</strong>
        ${files.length ? files.map((f) => `
          <button class="file-item ${f.id === state.fileId ? "active" : ""}"
            data-file="${f.id}" type="button">
            <span class="grow" style="flex:1;overflow:hidden;text-overflow:ellipsis">${esc(f.path)}</span>
            <span class="muted small">${fmtBytes(f.size_bytes)}</span>
          </button>`).join("")
          : `<div class="muted small" style="padding:8px 10px">Nenhum arquivo ainda.</div>`}
        <button class="btn" id="new-file" type="button" style="margin-top:8px">+ Novo arquivo</button>
        <label class="btn" style="text-align:center;cursor:pointer">Enviar arquivo
          <input id="upload-input" type="file" hidden>
        </label>
      </div>
      <div class="editor" id="editor-box">
        <div class="empty" style="border:none">Selecione ou crie um arquivo para editar.</div>
      </div>
    </div>`;
  $("#back-projects").addEventListener("click", () => navigate("projects"));
  $("#del-project").addEventListener("click", async () => {
    if (!confirm(`Excluir o projeto "${project.name}" e todos os arquivos?`)) return;
    await api(`/api/v1/projects/${project.id}`, { method: "DELETE" });
    toast("Projeto excluído.");
    navigate("projects");
  });
  $("#new-file").addEventListener("click", () => {
    openModal("Novo arquivo", `
      <label class="field">Nome do arquivo (ex.: index.html, notas.md)
        <input name="path" required maxlength="200">
      </label>`, async (form) => {
      await api(`/api/v1/projects/${project.id}/files`, {
        method: "PUT",
        body: JSON.stringify({ path: form.get("path"), content: "" }),
      });
      state.fileId = null;
      renderProject();
    }, "Criar arquivo");
  });
  $("#upload-input").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    try {
      const resp = await fetch(`/api/v1/projects/${project.id}/upload`, {
        method: "POST", credentials: "same-origin", body: form,
      });
      if (!resp.ok) throw new Error((await resp.json())?.error?.message || "Falha no upload");
      toast("Arquivo enviado.");
      renderProject();
    } catch (err) { toast(err.message); }
  });
  document.querySelectorAll("[data-file]").forEach((b) =>
    b.addEventListener("click", () => { state.fileId = +b.dataset.file; renderProject(); }));
  if (state.fileId) await renderEditor(project.id, state.fileId);
}

async function renderEditor(projectId, fileId) {
  const { file } = await api(`/api/v1/projects/${projectId}/files/${fileId}`);
  const box = $("#editor-box");
  if (file.is_upload) {
    box.innerHTML = `
      <div class="editor-head"><strong>${esc(file.path)}</strong>
        <span class="badge">arquivo enviado · ${fmtBytes(file.size_bytes)}</span>
        <span class="spacer" style="flex:1"></span>
        <button class="btn btn-danger" id="del-file" type="button">Excluir</button></div>
      <div class="empty" style="border:none">Arquivos enviados não são editáveis aqui;
        baixe o ZIP do projeto para acessá-lo.</div>`;
  } else {
    box.innerHTML = `
      <div class="editor-head"><strong>${esc(file.path)}</strong>
        <span class="muted small" id="editor-status">Salvo em ${fmtDate(file.updated_at)}</span>
        <span class="spacer" style="flex:1"></span>
        <button class="btn btn-danger" id="del-file" type="button">Excluir</button>
        <button class="btn btn-primary" id="save-file" type="button">Salvar</button></div>
      <div class="editor-body">
        <div class="line-numbers" id="line-numbers">1</div>
        <textarea id="editor-text" spellcheck="false" aria-label="Editor de ${esc(file.path)}"></textarea>
      </div>`;
    const textarea = $("#editor-text");
    textarea.value = file.content || "";
    const updateLines = () => {
      const count = textarea.value.split("\n").length;
      $("#line-numbers").textContent =
        Array.from({ length: count }, (_, i) => i + 1).join("\n");
    };
    updateLines();
    textarea.addEventListener("input", () => {
      updateLines();
      $("#editor-status").textContent = "Alterações não salvas";
    });
    textarea.addEventListener("scroll", () => {
      $("#line-numbers").scrollTop = textarea.scrollTop;
    });
    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        textarea.setRangeText("  ", textarea.selectionStart, textarea.selectionEnd, "end");
        updateLines();
      }
      if ((e.ctrlKey || e.metaKey) && e.key === "s") {
        e.preventDefault();
        $("#save-file").click();
      }
    });
    $("#save-file").addEventListener("click", async () => {
      try {
        await api(`/api/v1/projects/${projectId}/files`, {
          method: "PUT",
          body: JSON.stringify({ path: file.path, content: textarea.value }),
        });
        $("#editor-status").textContent = "Salvo agora";
        toast("Arquivo salvo.");
      } catch (err) { toast(err.message); }
    });
  }
  $("#del-file").addEventListener("click", async () => {
    if (!confirm(`Excluir o arquivo "${file.path}"?`)) return;
    await api(`/api/v1/projects/${projectId}/files/${fileId}`, { method: "DELETE" });
    state.fileId = null;
    renderProject();
  });
}

/* ---------- Tarefas ---------- */
async function renderTasks() {
  const { jobs } = await api("/api/v1/jobs");
  const labels = { ai_chat: "Chamada de IA", project_export_zip: "Exportação ZIP" };
  const statusLabels = { completed: "concluída", failed: "falhou", running: "em execução" };
  $("#content").innerHTML = `
    <div class="page-head"><h2>Tarefas</h2><span class="spacer"></span>
      <button class="btn" id="refresh-jobs" type="button">Atualizar</button></div>
    ${jobs.length ? `<div class="list">${jobs.map((j) => `
      <div class="row-item">
        <span class="grow"><strong>${esc(labels[j.kind] || j.kind)}</strong>
          <div class="muted small">${esc(j.detail || "")} · ${fmtDate(j.created_at)}</div></span>
        <span class="badge ${esc(j.status)}">${esc(statusLabels[j.status] || j.status)}</span>
      </div>`).join("")}</div>`
      : `<div class="empty">Nenhuma tarefa ainda. Exportações ZIP e chamadas de IA aparecem aqui.</div>`}`;
  $("#refresh-jobs").addEventListener("click", renderTasks);
}

/* ---------- Consumo ---------- */
async function renderUsage() {
  const u = await api("/api/v1/usage");
  const pct = (used, limit) => Math.min(100, limit ? Math.round((used / limit) * 100) : 0);
  $("#content").innerHTML = `
    <div class="page-head"><h2>Consumo</h2>
      <span class="badge">${esc(u.plan.name)}</span></div>
    <div class="cards">
      <div class="stat-card"><div class="muted small">Mensagens de IA hoje</div>
        <div class="value">${u.ai_messages_today} <span class="muted" style="font-size:15px">/ ${u.ai_daily_limit}</span></div>
        <div class="meter"><div style="width:${pct(u.ai_messages_today, u.ai_daily_limit)}%"></div></div></div>
      <div class="stat-card"><div class="muted small">Projetos</div>
        <div class="value">${u.projects_used} <span class="muted" style="font-size:15px">/ ${u.projects_limit}</span></div>
        <div class="meter"><div style="width:${pct(u.projects_used, u.projects_limit)}%"></div></div></div>
      <div class="stat-card"><div class="muted small">Armazenamento</div>
        <div class="value">${fmtBytes(u.storage_used_bytes)}</div>
        <div class="muted small">de ${fmtBytes(u.storage_limit_bytes)}</div>
        <div class="meter"><div style="width:${pct(u.storage_used_bytes, u.storage_limit_bytes)}%"></div></div></div>
      <div class="stat-card"><div class="muted small">Conversas</div>
        <div class="value">${u.conversations}</div></div>
    </div>
    <h2 class="section-title">Histórico de uso (ledger)</h2>
    ${u.ledger.length ? `<div class="list">${u.ledger.map((l) => `
      <div class="row-item"><span class="grow"><strong>${esc(l.kind)}</strong>
        <span class="muted small"> · quantidade ${l.quantity}</span></span>
        <span class="muted small">${fmtDate(l.created_at)}</span></div>`).join("")}</div>`
      : `<div class="empty">Nenhum consumo registrado ainda.</div>`}`;
}

/* ---------- Planos ---------- */
async function renderPlans() {
  const { plans, billing } = await api("/api/v1/plans");
  const paymentReady = billing.prices_active &&
    (billing.mercadopago_configured || billing.stripe_configured);
  $("#content").innerHTML = `
    <div class="page-head"><h2>Planos</h2></div>
    <p class="muted">Preços ainda não ativados. As cotas abaixo já valem no sistema;
      a assinatura abre quando o pagamento for configurado.</p>
    <div class="cards" style="margin-top:18px">
      ${plans.map((p) => `
      <div class="stat-card plan-card ${p.is_current ? "current" : ""}">
        <h3>${esc(p.name)} ${p.is_current ? '<span class="badge completed">seu plano</span>' : ""}</h3>
        <div class="plan-price">${p.price_brl_cents
          ? "R$ " + (p.price_brl_cents / 100).toFixed(2).replace(".", ",") + "/mês"
          : "Preço a definir"}</div>
        <ul>
          <li>${p.daily_ai_messages} mensagens de IA por dia</li>
          <li>Até ${p.max_projects} projetos</li>
          <li>${fmtBytes(p.storage_bytes)} de armazenamento</li>
        </ul>
        <button class="btn btn-primary btn-block" type="button"
          ${paymentReady && !p.is_current ? `data-checkout="${p.id}"` : "disabled"}>
          ${p.is_current ? "Plano atual" : "Assinar"}</button>
        ${paymentReady ? "" : `<div class="muted small" style="margin-top:8px">
          Pagamento em configuração</div>`}
      </div>`).join("")}
    </div>`;
  document.querySelectorAll("[data-checkout]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        const provider = billing.mercadopago_configured ? "mercadopago" : "stripe";
        const result = await api("/api/v1/billing/checkout", {
          method: "POST",
          body: JSON.stringify({ plan_id: b.dataset.checkout, provider }),
        });
        if (result.checkout_url) location.href = result.checkout_url;
        else toast("Checkout criado sem URL de redirecionamento.");
      } catch (err) { toast(err.message); }
    }));
}

/* ---------- Configurações / Perfil ---------- */
async function renderSettings() {
  const status = await api("/api/v1/providers/status");
  state.provider = status;
  updateProviderChip();
  const v = status.last_validation;
  $("#content").innerHTML = `
    <div class="page-head"><h2>Configurações</h2></div>
    <div class="cards">
      <div class="stat-card">
        <h3>Perfil</h3>
        <p><strong>${esc(state.user.name)}</strong><br>
        <span class="muted">${esc(state.user.email)}</span><br>
        <span class="badge">${esc(state.user.role)}</span>
        <span class="badge">plano ${esc(state.user.plan_id)}</span></p>
        <p class="muted small">Workspace: ${esc(state.workspace?.name || "—")}</p>
        <button class="btn" id="settings-theme" type="button">Alternar tema claro/escuro</button>
      </div>
      <div class="stat-card">
        <h3>Provedor de IA (Azure OpenAI)</h3>
        <p>Status: <span class="badge ${status.status === "configured" ? "completed" : "failed"}">
          ${status.status === "configured" ? "configurado" : "não configurado"}</span></p>
        <p class="muted small">
          Endpoint: ${status.endpoint_configured ? "definido" : "não definido"}<br>
          Implantação (deployment): ${esc(status.deployment || "não definida")}<br>
          Autenticação: ${esc(status.auth_mode || "não definida")}<br>
          Última validação: ${v ? (v.ok ? "OK" : "falhou") + " em " + fmtDate(v.checked_at)
            : "nunca executada"}</p>
        ${state.user.role === "OWNER"
          ? `<button class="btn btn-primary" id="validate-provider" type="button">Validar conexão</button>`
          : `<p class="muted small">A validação do provedor é feita pelo proprietário.</p>`}
      </div>
      <div class="stat-card">
        <h3>Pagamentos</h3>
        <p class="muted small">
          Mercado Pago: ${status.billing.mercadopago_configured ? "configurado" : "não configurado"}<br>
          Stripe: ${status.billing.stripe_configured ? "configurado" : "não configurado"}<br>
          Preços ativos: ${status.billing.prices_active ? "sim" : "não (a definir)"}</p>
      </div>
    </div>`;
  $("#settings-theme").addEventListener("click", () => $("#theme-toggle").click());
  $("#validate-provider")?.addEventListener("click", async () => {
    try {
      await api("/api/v1/providers/validate", { method: "POST" });
      toast("Conexão com a Azure OpenAI validada.");
    } catch (err) { toast(err.message); }
    renderSettings();
  });
}

function updateProviderChip() {
  const chip = $("#provider-chip");
  if (!state.provider) { chip.textContent = "IA: verificando…"; return; }
  if (state.provider.status === "configured") {
    chip.textContent = "IA: " + (state.provider.deployment || "configurada");
    chip.className = "provider-chip ok";
  } else {
    chip.textContent = "IA: não configurada";
    chip.className = "provider-chip warn";
  }
}

/* ---------- Busca global ---------- */
$("#global-search").addEventListener("input", async (e) => {
  const q = e.target.value.trim().toLowerCase();
  const box = $("#search-results");
  if (q.length < 2) { box.hidden = true; return; }
  const [{ projects }, { conversations }] = await Promise.all([
    api("/api/v1/projects"), api("/api/v1/conversations"),
  ]);
  const hits = [
    ...projects.filter((p) => p.name.toLowerCase().includes(q))
      .map((p) => ({ label: "Projeto · " + p.name, go: () => navigate("project", { projectId: p.id }) })),
    ...conversations.filter((c) => c.title.toLowerCase().includes(q))
      .map((c) => ({ label: "Conversa · " + c.title, go: () => navigate("chat", { conversationId: c.id }) })),
  ].slice(0, 8);
  box.innerHTML = hits.length
    ? hits.map((h, i) => `<button type="button" data-hit="${i}">${esc(h.label)}</button>`).join("")
    : `<div class="muted small" style="padding:9px 10px">Nada encontrado.</div>`;
  box.hidden = false;
  box.querySelectorAll("[data-hit]").forEach((b) =>
    b.addEventListener("click", () => { box.hidden = true; hits[+b.dataset.hit].go(); }));
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".search-box")) $("#search-results").hidden = true;
});

/* ---------- Boot ---------- */
async function boot() {
  try {
    const me = await api("/api/v1/auth/me");
    state.user = me.user;
    state.workspace = me.workspace;
  } catch {
    const path = location.pathname;
    if (path === "/cadastro") showOnly("#register-view");
    else if (path === "/recuperar-senha") showOnly("#recovery-view");
    else { showOnly("#login-view"); if (path !== "/entrar") history.replaceState(null, "", "/entrar"); }
    return false;
  }
  showOnly(null);
  if (["/entrar", "/login", "/cadastro", "/recuperar-senha"].includes(location.pathname))
    history.replaceState(null, "", "/");
  $("#user-name").textContent = state.user.name;
  $("#user-plan").textContent = "Plano " + state.user.plan_id +
    (state.user.role === "OWNER" ? " · proprietário" : "");
  $("#user-avatar").textContent = (state.user.name || "P").trim()[0].toUpperCase();
  $("#workspace-name").textContent = state.workspace?.name || "";
  state.provider = await api("/api/v1/providers/status").catch(() => null);
  updateProviderChip();
  navigate("home");
  return true;
}

/* ---------- Redefinição de senha (link de uso único) ---------- */
let resetSubmitting = false;
$("#reset-show-password").addEventListener("change", (ev) => {
  const type = ev.target.checked ? "text" : "password";
  $("#reset-password").type = type;
  $("#reset-password-confirm").type = type;
});
$("#reset-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (resetSubmitting) return;
  const token = new URLSearchParams(location.search).get("token") || "";
  const password = $("#reset-password").value;
  const errEl = $("#reset-error");
  const okEl = $("#reset-ok");
  const btn = $("#reset-submit");
  errEl.hidden = true;
  okEl.hidden = true;
  if (password !== $("#reset-password-confirm").value) {
    errEl.textContent = "As senhas não conferem. Digite a mesma senha nos dois campos.";
    errEl.hidden = false;
    return;
  }
  resetSubmitting = true;
  btn.disabled = true;
  btn.textContent = "Salvando…";
  try {
    await api("/api/v1/auth/reset-password", {
      method: "POST", body: JSON.stringify({ token, password }),
    });
    okEl.textContent = "Senha redefinida. Entrando…";
    okEl.hidden = false;
    history.replaceState(null, "", "/"); // tira o token da barra de endereço
    if (!(await boot())) location.href = "/";
  } catch (err) {
    errEl.textContent = err.message;
    errEl.hidden = false;
    resetSubmitting = false;
    btn.disabled = false;
    btn.textContent = "Salvar nova senha e entrar";
  }
});
async function initReset() {
  const token = new URLSearchParams(location.search).get("token") || "";
  showOnly("#reset-view");
  if (!token) {
    const errEl = $("#reset-error");
    errEl.textContent = "Link incompleto. Peça um novo link de redefinição ao suporte.";
    errEl.hidden = false;
    $("#reset-submit").disabled = true;
    return;
  }
  try {
    await api("/api/v1/auth/reset-password/check", {
      method: "POST", body: JSON.stringify({ token }),
    });
  } catch (err) {
    const errEl = $("#reset-error");
    errEl.textContent = err.message;
    errEl.hidden = false;
    $("#reset-submit").disabled = true;
  }
}
if (location.pathname === "/redefinir-senha") {
  initReset();
} else {
  boot();
}
