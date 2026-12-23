"use strict";
/* Pandora Astra SPA (vanilla, sem build step). Tudo ligado à API real. */

const $ = (sel) => document.querySelector(sel);
const API = "/api/v1"; // prefixo real das rotas existentes (app/routers/)

/* =====================================================================
   HOOKS DE INTEGRAÇÃO (frentes de backend/pagamentos ligam aqui)
   ---------------------------------------------------------------------
   CHECKOUT: startCheckout(planId, provider) faz
     POST CHECKOUT_CONFIG.endpoint  { plan_id, provider }
     provider: "mercadopago" (Pix/boleto/cartão) | "stripe" (cartão)
     Resposta esperada: { checkout_url } (ou { url } / { init_point }).
   Para trocar a rota sem editar este arquivo, defina antes do app.js:
     window.PANDORA_ASTRA_CONFIG = { checkoutEndpoint: "/api/v1/..." }
   Se o endpoint ainda não responder (404/não configurado), o botão
   Assinar abre o fluxo de escolha de pagamento e mostra estado honesto
   de ativação — nunca é um botão morto nem finge cobrança.

   SERVIÇOS (home): startService(serviceId, { description }) faz, quando
   SERVICE_CONFIG[serviceId].endpoint estiver preenchido:
     POST endpoint { service, description, mode }
     Resposta aceita: { project_id } | { conversation_id } |
                      { redirect_url } | { message }
   Endpoint null = fallback real de hoje (composer pré-preenchido,
   documento em projeto, programação cria projeto com arquivos).
   Para ligar: SERVICE_CONFIG.site.endpoint = "/api/v1/services/site"
   (ou window.PANDORA_ASTRA_CONFIG.serviceEndpoints = { site: "..." }).
   PROGRAMAÇÃO: view "code" (renderCode) -> startService("code", ...);
   fallback cria projeto + index.html/README -> editor -> preview HTML
   (botão Preview no editor) -> Baixar ZIP (rota existente).
   ===================================================================== */
const ASTRA_CONFIG = window.PANDORA_ASTRA_CONFIG || {};
const CHECKOUT_CONFIG = {
  endpoint: ASTRA_CONFIG.checkoutEndpoint || `${API}/billing/checkout`, // + /{provider}
  providers: [
    { id: "mercadopago", label: "Pix, boleto ou cartão", hint: "Mercado Pago" },
    { id: "stripe", label: "Cartão de crédito", hint: "Stripe" },
  ],
};
/* Preços aprovados pelo David em 2026-12-23 (centavos BRL/mês).
   Usados como catálogo visual; preço/cotas vindos da API têm prioridade. */
const PLAN_CATALOG = [
  { id: "starter", name: "Starter", price_brl_cents: 1990,
    daily_ai_messages: 20, max_projects: 3, storage_bytes: 100 * 1024 ** 2,
    tagline: "Para começar a criar com IA" },
  { id: "creator", name: "Creator", price_brl_cents: 4990, featured: true,
    daily_ai_messages: 100, max_projects: 15, storage_bytes: 1024 ** 3,
    tagline: "Para criadores e freelancers" },
  { id: "pro", name: "Pro", price_brl_cents: 9990,
    daily_ai_messages: 300, max_projects: 50, storage_bytes: 5 * 1024 ** 3,
    tagline: "Para profissionais e uso intenso" },
  { id: "ultra", name: "Ultra", price_brl_cents: 19990,
    daily_ai_messages: 1000, max_projects: 200, storage_bytes: 25 * 1024 ** 3,
    tagline: "Potência máxima para produção" },
  { id: "business", name: "Business", price_brl_cents: 49990,
    daily_ai_messages: 3000, max_projects: 1000, storage_bytes: 100 * 1024 ** 3,
    tagline: "Para empresas e equipes" },
];
const SERVICE_CONFIG = {
  code: { kind: "code", label: "Programação", icon: "</>", endpoint: `${API}/builder/generate`,
    prompt: "Crie um projeto de código: " },
  site: { kind: "site", label: "Criar site/projeto", icon: "◈", endpoint: `${API}/builder/generate`,
    prompt: "Crie um site/projeto para mim: descreva o objetivo, as páginas e o visual que você quer. " },
  document: { kind: "document", label: "Escrever documento", icon: "✎", endpoint: `${API}/builder/generate`,
    prompt: "Escreva um documento sobre: " },
  game: { kind: "game", label: "Criar jogo 2D", icon: "◆", endpoint: `${API}/builder/generate`,
    prompt: "Crie um jogo 2D jogável no navegador: descreva o tema, as regras e os controles. " },
  automation: { label: "Automação", icon: "↻", endpoint: null,
    prompt: "Crie uma automação para: descreva a tarefa repetitiva, a entrada e o resultado esperado. " },
};
for (const [id, endpoint] of Object.entries(ASTRA_CONFIG.serviceEndpoints || {})) {
  if (SERVICE_CONFIG[id]) SERVICE_CONFIG[id].endpoint = endpoint;
}
const CHAT_MODES = [
  { id: "flash", label: "Flash" }, { id: "balanced", label: "Balanced" },
  { id: "pro", label: "Pro" }, { id: "ultra", label: "Ultra" },
  { id: "auto", label: "Auto" }, { id: "economy", label: "Economy" },
];
const state = {
  user: null, workspace: null, provider: null,
  view: "home", conversationId: null, projectId: null, fileId: null,
  artifactId: null, projects: [], conversations: [], authMode: "login",
  chatMode: CHAT_MODES.some((m) => m.id === localStorage.getItem("pandora-chat-mode"))
    ? localStorage.getItem("pandora-chat-mode") : "balanced",
  models: null, attachments: [], unsentAttachments: [],
  convQuery: "", convShowArchived: false,
};

function modeLabel(id) {
  return CHAT_MODES.find((m) => m.id === id)?.label || id || "";
}
function setChatMode(mode) {
  if (!CHAT_MODES.some((m) => m.id === mode)) return;
  state.chatMode = mode;
  localStorage.setItem("pandora-chat-mode", mode);
  document.querySelectorAll("select.mode-select").forEach((el) => { el.value = mode; });
}
function modeSelectHtml(id) {
  return `<label class="muted small">Modo
    <select id="${id}" class="mode-select" aria-label="Modo de resposta da IA">
      ${CHAT_MODES.map((m) => `<option value="${m.id}"${m.id === state.chatMode ? " selected" : ""}>${m.label}</option>`).join("")}
    </select></label>`;
}
function bindModeSelect(id, onChange) {
  $("#" + id)?.addEventListener("change", (e) => {
    setChatMode(e.target.value);
    if (onChange) onChange(e.target.value);
  });
}
/* GET /models é defensivo: se o servidor ainda não expõe, mantém os 6 modos
   do contrato v0.3 e não bloqueia o chat. */
async function loadModels() {
  if (state.models !== null) return state.models;
  try {
    const data = await api(`${API}/models`);
    // Formato real: {deployment, default_mode, modes:[{id,name,description}]}
    const list = listFrom(data, ["modes", "models", "items"]);
    state.models = {
      deployment: data?.deployment || data?.model || null,
      modes: list.map((m) => typeof m === "string"
        ? { id: m, label: m }
        : { id: m.id || m.name || m.mode, label: m.label || m.name || m.id || m.mode,
            description: m.description || "" })
        .filter((m) => m.id),
    };
    if (!localStorage.getItem("pandora-chat-mode") && data?.default_mode) {
      setChatMode(data.default_mode);
    }
  } catch { state.models = { deployment: null, modes: [] }; }
  return state.models;
}
function modelsHintHtml() {
  if (!state.models?.deployment) return "";
  return `<span class="muted small">Modelo: ${esc(state.models.deployment)}</span>`;
}
/* Extrai lista de respostas em formatos comuns: [...], {items:[...]}, {artifacts:[...]} */
function listFrom(data, keys) {
  if (Array.isArray(data)) return data;
  for (const k of keys) if (Array.isArray(data?.[k])) return data[k];
  return [];
}
function itemFrom(data, key) {
  if (!data || typeof data !== "object") return null;
  return data[key] && typeof data[key] === "object" ? data[key] : data;
}
function fmtNum(n) {
  return n === null || n === undefined || Number.isNaN(+n)
    ? "—" : (+n).toLocaleString("pt-BR");
}
function firstNum(obj, keys) {
  for (const k of keys) {
    const v = obj?.[k];
    if (v !== null && v !== undefined && v !== "" && !Number.isNaN(+v)) return +v;
  }
  return null;
}
function stateBoxHtml(kind, message, retryId) {
  return `<div class="state-box ${kind === "error" ? "error" : ""}" role="${kind === "error" ? "alert" : "status"}">
    ${esc(message)}${retryId ? `<br><button class="btn" id="${retryId}" type="button">Tentar de novo</button>` : ""}
  </div>`;
}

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
    const message = data?.error?.message ||
      (typeof data?.detail === "string" ? data.detail : null) || `Erro HTTP ${resp.status}`;
    const err = new Error(message);
    err.status = resp.status;
    throw err;
  }
  return data;
}

/* Upload multipart (sem Content-Type manual: o navegador define o boundary). */
async function apiForm(path, formData) {
  const resp = await fetch(path, { method: "POST", credentials: "same-origin", body: formData });
  let data = null;
  try { data = await resp.json(); } catch { /* sem corpo JSON */ }
  if (!resp.ok) {
    const err = new Error(data?.error?.message ||
      (typeof data?.detail === "string" ? data.detail : null) || `Erro HTTP ${resp.status}`);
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
function showSkeleton() {
  $("#content").innerHTML = `<div class="skeleton-wrap" aria-label="Carregando">
    <div class="skeleton skeleton-title"></div>
    <div class="cards">${"<div class=\"skeleton skeleton-card\"></div>".repeat(6)}</div></div>`;
}
function navigate(view, params = {}) {
  state.view = view;
  Object.assign(state, params);
  $("#content").classList.toggle("content-chat", view === "chat");
  if (["home", "code", "conversations", "projects", "artifacts",
    "tasks", "usage", "plans"].includes(view)) showSkeleton();
  document.querySelectorAll(".nav-item").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".bottom-nav button[data-view]").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  $("#sidebar").classList.remove("open");
  const renderers = {
    home: renderHome, code: renderCode, conversations: renderConversations, chat: renderChat,
    projects: renderProjects, project: renderProject, tasks: renderTasks,
    artifacts: renderArtifacts, artifact: renderArtifact,
    usage: renderUsage, plans: renderPlans, settings: renderSettings,
  };
  (renderers[view] || renderHome)().catch((err) => {
    toast(err.message);
    if ($("#content .skeleton-wrap")) {
      $("#content").innerHTML = stateBoxHtml("error",
        "Não foi possível carregar esta tela: " + err.message, "retry-view");
      $("#retry-view")?.addEventListener("click", () => navigate(view, params));
    }
  });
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
    method: "POST",
    body: JSON.stringify({ title: "Nova conversa", mode: state.chatMode }),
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

/* ---------- Hooks: checkout e serviços (ver config no topo) ---------- */
function fmtBRL(cents) {
  return (cents / 100).toLocaleString("pt-BR",
    { style: "currency", currency: "BRL" });
}
async function startCheckout(planId, provider) {
  const result = await api(`${CHECKOUT_CONFIG.endpoint}/${provider}`, {
    method: "POST",
    body: JSON.stringify({ plan_id: planId }),
  });
  const url = result?.checkout_url || result?.url || result?.init_point;
  if (url) { location.href = url; return true; }
  throw new Error("Checkout criado sem URL de redirecionamento.");
}
function openCheckoutModal(plan) {
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal checkout-modal" role="dialog" aria-label="Assinar ${esc(plan.name)}">
      <h3>Assinar ${esc(plan.name)}</h3>
      <p class="checkout-price">${fmtBRL(plan.price_brl_cents)}<span>/mês</span></p>
      <p class="muted small">Escolha como pagar. Você será levado ao pagamento
        seguro do provedor; nenhuma cobrança acontece nesta tela.</p>
      <div class="checkout-options">
        ${CHECKOUT_CONFIG.providers.map((p) => `
          <button class="checkout-option" type="button" data-provider="${p.id}">
            <strong>${esc(p.label)}</strong><span class="muted small">${esc(p.hint)}</span>
          </button>`).join("")}
      </div>
      <p class="form-error" data-checkout-error role="alert" hidden></p>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-close>Cancelar</button>
      </div>
    </div>`;
  document.body.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.querySelector("[data-close]").addEventListener("click", close);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
  backdrop.querySelectorAll("[data-provider]").forEach((b) =>
    b.addEventListener("click", async () => {
      const errBox = backdrop.querySelector("[data-checkout-error]");
      backdrop.querySelectorAll("button").forEach((x) => { x.disabled = true; });
      b.classList.add("loading");
      try {
        await startCheckout(plan.id, b.dataset.provider);
      } catch (err) {
        backdrop.querySelectorAll("button").forEach((x) => { x.disabled = false; });
        b.classList.remove("loading");
        errBox.hidden = false;
        errBox.textContent = (err.status === 404 || err.status === 405 ||
          /configura/i.test(err.message))
          ? "O pagamento deste plano está em ativação e abre em instantes. " +
            "Seu plano atual continua valendo — tente novamente daqui a pouco."
          : err.message;
      }
    }));
}
/* Builder assíncrono: acompanha o job com progresso real (etapa +
   percentual por marcos do servidor) até concluir ou falhar. */
async function waitBuilderJob(job) {
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal" role="dialog" aria-label="Gerando com a Pandora Astra">
      <h3>Gerando com a Pandora Astra</h3>
      <p class="muted" data-job-stage>${esc(job.stage || "Na fila")}</p>
      <div class="job-progress" role="progressbar" aria-valuemin="0"
           aria-valuemax="100" aria-valuenow="${job.progress || 0}">
        <div class="job-progress-bar" style="width:${job.progress || 0}%"></div>
      </div>
      <p class="muted small"><span data-job-pct>${job.progress || 0}%</span>
        · pode levar cerca de um minuto com a IA. Você pode fechar esta
        janela: a geração continua e o projeto aparece em Projetos.</p>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-close>Fechar</button>
      </div>
    </div>`;
  document.body.appendChild(backdrop);
  let closed = false;
  backdrop.querySelector("[data-close]").addEventListener("click", () => {
    closed = true; backdrop.remove();
  });
  const started = Date.now();
  try {
    for (;;) {
      const data = await api(job.poll_url);
      if (!closed) {
        backdrop.querySelector("[data-job-stage]").textContent =
          data.stage || data.status;
        backdrop.querySelector("[data-job-pct]").textContent =
          (data.progress || 0) + "%";
        const bar = backdrop.querySelector(".job-progress-bar");
        bar.style.width = (data.progress || 0) + "%";
        backdrop.querySelector(".job-progress")
          .setAttribute("aria-valuenow", data.progress || 0);
      }
      if (data.status === "completed") return data.result;
      if (data.status === "failed") {
        throw new Error(data.error ||
          "A geração falhou. Sua cota foi reembolsada; tente de novo.");
      }
      if (Date.now() - started > 10 * 60 * 1000) {
        throw new Error("A geração está demorando mais que o esperado. " +
          "Ela continua em segundo plano; veja em Projetos em instantes.");
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
  } finally {
    if (!closed) backdrop.remove();
  }
}
async function startService(serviceId, { description = "" } = {}) {
  const svc = SERVICE_CONFIG[serviceId];
  if (!svc) throw new Error("Serviço desconhecido: " + serviceId);
  if (svc.endpoint) {
    const queued = await api(svc.endpoint, {
      method: "POST",
      body: JSON.stringify({ kind: svc.kind || serviceId,
        prompt: (description || "").trim() || svc.prompt }),
    });
    const result = queued?.poll_url
      ? await waitBuilderJob(queued) : queued;
    if (result?.generation?.source === "template_fallback") {
      toast("Gerado com modelo estruturado (IA indisponível no momento).");
    }
    if (result?.redirect_url) { location.href = result.redirect_url; return result; }
    const pid = result?.project_id || result?.project?.id;
    if (pid) navigate("project", { projectId: pid });
    else if (result?.conversation_id) {
      navigate("chat", { conversationId: result.conversation_id });
    } else if (result?.message) toast(result.message);
    return result;
  }
  /* Fallback real enquanto o backend do serviço não liga o endpoint. */
  if (serviceId === "code") return createCodeProject(description);
  if (serviceId === "document") {
    newProjectModal(async (project) => {
      await api(`/api/v1/projects/${project.id}/files`, {
        method: "PUT",
        body: JSON.stringify({ path: "documento.md",
          content: "# " + project.name + "\n\n" + (description || "") }),
      });
      navigate("project", { projectId: project.id });
    });
    return null;
  }
  const composer = $("#home-composer");
  if (composer) {
    composer.value = svc.prompt + description;
    composer.focus();
    composer.setSelectionRange(composer.value.length, composer.value.length);
    composer.scrollIntoView({ behavior: "smooth", block: "center" });
  } else {
    await newConversation(svc.prompt + description);
  }
  return null;
}
async function createCodeProject(description) {
  const desc = (description || "").trim();
  const name = (desc.split(/[.!?\n]/)[0] || "Projeto de código")
    .trim().slice(0, 60) || "Projeto de código";
  const { project } = await api("/api/v1/projects", {
    method: "POST",
    body: JSON.stringify({ name, description: desc.slice(0, 500) }),
  });
  const starter = `<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(name)}</title>
<style>
  body{font-family:system-ui,sans-serif;margin:0;min-height:100vh;display:grid;
    place-items:center;background:#080A10;color:#F4F6FC;text-align:center;padding:24px}
  h1{background:linear-gradient(90deg,#AD8BFF,#32D5FF);-webkit-background-clip:text;
    background-clip:text;color:transparent}
</style>
</head>
<body>
<main>
  <h1>${esc(name)}</h1>
  <p>${esc(desc || "Descreva o que você quer construir e edite este arquivo.")}</p>
</main>
<script>
  console.log("Pandora Astra: projeto iniciado");
</script>
</body>
</html>
`;
  await api(`/api/v1/projects/${project.id}/files`, {
    method: "PUT",
    body: JSON.stringify({ path: "index.html", content: starter }),
  });
  await api(`/api/v1/projects/${project.id}/files`, {
    method: "PUT",
    body: JSON.stringify({ path: "README.md",
      content: `# ${name}\n\n${desc}\n\n## Como continuar\n\n` +
        "1. Edite os arquivos no editor da Pandora Astra.\n" +
        "2. Use o botão Preview no index.html para ver o resultado.\n" +
        "3. Baixe o ZIP do projeto quando estiver pronto.\n" }),
  });
  toast("Projeto de código criado. Edite, veja o preview e baixe o ZIP.");
  state.fileId = null;
  navigate("project", { projectId: project.id });
  return project;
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
          ${modeSelectHtml("home-mode")}
          <span class="spacer"></span>
          <button id="home-send" class="btn btn-primary" type="button">Enviar</button>
        </div>
      </div>
      <div class="shortcuts">
        <button class="shortcut" id="sc-chat" type="button">Nova conversa</button>
        <button class="shortcut" id="sc-project" type="button">Criar projeto</button>
        <button class="shortcut" id="sc-artifacts" type="button">Artefatos</button>
      </div>
      <section class="services" aria-label="Serviços">
        <button class="service-card service-code" type="button" data-service="code">
          <span class="service-icon" aria-hidden="true">&lt;/&gt;</span>
          <span class="service-text">
            <strong>Programação</strong>
            <span>Descreva, gere o projeto com arquivos, edite, veja o preview e baixe o ZIP.</span>
            <span class="service-steps">Descrever → Arquivos → Editor → Preview → ZIP</span>
          </span>
          <span class="service-cta">Programar →</span>
        </button>
        <div class="services-grid">
          <button class="service-card" type="button" data-service="site">
            <span class="service-icon" aria-hidden="true">◈</span>
            <span class="service-text"><strong>Criar site/projeto</strong>
            <span>Site, landing page ou sistema sob medida.</span></span>
          </button>
          <button class="service-card" type="button" data-service="document">
            <span class="service-icon" aria-hidden="true">✎</span>
            <span class="service-text"><strong>Escrever documento</strong>
            <span>Texto, proposta ou relatório em projeto.</span></span>
          </button>
          <button class="service-card" type="button" data-service="game">
            <span class="service-icon" aria-hidden="true">◆</span>
            <span class="service-text"><strong>Criar jogo 2D</strong>
            <span>Jogo jogável direto no navegador.</span></span>
          </button>
          <button class="service-card" type="button" data-service="automation">
            <span class="service-icon" aria-hidden="true">↻</span>
            <span class="service-text"><strong>Automação</strong>
            <span>Automatize tarefas repetitivas do dia a dia.</span></span>
          </button>
        </div>
      </section>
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
  bindModeSelect("home-mode");
  loadModels();
  $("#sc-artifacts").addEventListener("click", () => navigate("artifacts"));
  $("#sc-chat").addEventListener("click", () => newConversation());
  $("#sc-project").addEventListener("click", () => newProjectModal());
  $("#empty-project")?.addEventListener("click", () => newProjectModal());
  document.querySelectorAll("[data-service]").forEach((b) =>
    b.addEventListener("click", () => {
      const id = b.dataset.service;
      if (id === "code") { navigate("code"); return; }
      startService(id).catch((e) => toast(e.message));
    }));
  document.querySelectorAll("[data-project]").forEach((b) =>
    b.addEventListener("click", () => navigate("project", { projectId: +b.dataset.project })));
  document.querySelectorAll("[data-conv]").forEach((b) =>
    b.addEventListener("click", () => navigate("chat", { conversationId: +b.dataset.conv })));
}

/* ---------- Programação ---------- */
async function renderCode() {
  $("#content").innerHTML = `
    <section class="code-hero">
      <span class="service-icon service-icon-lg" aria-hidden="true">&lt;/&gt;</span>
      <h1>Programação</h1>
      <p class="muted">Descreva o que você quer construir. A Pandora Astra cria o
        projeto com arquivos para você editar, ver o preview e baixar o ZIP.</p>
      <ol class="code-steps">
        <li><strong>1</strong> Descrever</li>
        <li><strong>2</strong> Projeto com arquivos</li>
        <li><strong>3</strong> Editor</li>
        <li><strong>4</strong> Preview</li>
        <li><strong>5</strong> Baixar ZIP</li>
      </ol>
      <div class="composer">
        <textarea id="code-composer" rows="4"
          placeholder="Ex.: Um site para minha barbearia com agendamento, preços e botão de WhatsApp..."></textarea>
        <div class="composer-bar">
          ${modeSelectHtml("code-mode")}
          <span class="spacer"></span>
          <button id="code-create" class="btn btn-primary" type="button">
            Criar projeto com código</button>
        </div>
      </div>
      <div class="shortcuts" aria-label="Modelos rápidos">
        ${[["Site institucional", "Um site institucional moderno com página inicial, serviços, sobre e contato."],
           ["Loja virtual", "Uma loja virtual com vitrine de produtos, carrinho e checkout."],
           ["Jogo 2D", "Um jogo 2D jogável no navegador, com pontuação e fases."],
           ["Automação", "Uma automação que organize tarefas repetitivas e gere um relatório."],
           ["Aplicativo web", "Um aplicativo web com login, painel e cadastro de itens."]]
          .map(([label, prompt]) =>
            `<button class="shortcut" type="button" data-code-template="${esc(prompt)}">${esc(label)}</button>`)
          .join("")}
      </div>
      <p class="muted small" style="margin-top:18px">
        <button class="btn btn-ghost" id="code-projects" type="button">Ver meus projetos</button>
      </p>
    </section>`;
  bindModeSelect("code-mode");
  const input = $("#code-composer");
  document.querySelectorAll("[data-code-template]").forEach((b) =>
    b.addEventListener("click", () => {
      input.value = b.dataset.codeTemplate;
      input.focus();
    }));
  $("#code-projects").addEventListener("click", () => navigate("projects"));
  const create = async () => {
    const description = input.value.trim();
    if (!description) { toast("Descreva o que você quer construir."); input.focus(); return; }
    const btn = $("#code-create");
    btn.disabled = true; btn.textContent = "Criando projeto…";
    try { await startService("code", { description }); }
    catch (err) {
      toast(err.message);
      btn.disabled = false; btn.textContent = "Criar projeto com código";
    }
  };
  $("#code-create").addEventListener("click", create);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); create(); }
  });
  input.focus();
}

/* ---------- Conversas / Chat ---------- */
function convArchived(c) {
  return !!(c.archived ?? c.is_archived ?? c.archived_at);
}
/* PATCH defensivo: se o servidor ainda não suporta (404/405), avisa sem
   fingir que a alteração foi salva. */
async function patchConversation(id, payload, okMessage) {
  try {
    await api(`${API}/conversations/${id}`, {
      method: "PATCH", body: JSON.stringify(payload),
    });
    toast(okMessage);
    return true;
  } catch (err) {
    toast(err.status === 404 || err.status === 405
      ? "O servidor ainda não suporta esta ação nesta conversa."
      : err.message);
    return false;
  }
}
function renameConversationModal(c, after) {
  openModal("Renomear conversa", `
    <label class="field">Título
      <input name="title" required maxlength="160" value="${esc(c.title)}">
    </label>`, async (form) => {
    const title = String(form.get("title") || "").trim();
    if (!title) throw new Error("Informe um título.");
    if (await patchConversation(c.id, { title }, "Conversa renomeada.") && after) after();
  }, "Renomear");
}

async function loadConversationList() {
  const box = $("#conv-list");
  if (!box) return;
  const q = state.convQuery.trim();
  const query = q ? `?q=${encodeURIComponent(q)}` : "";
  try {
    const active = listFrom(await api(`${API}/conversations${query}`),
      ["conversations", "items"]);
    let all = active;
    if (state.convShowArchived) {
      const sep = query ? "&" : "?";
      const archived = listFrom(
        await api(`${API}/conversations${query}${sep}archived=true`),
        ["conversations", "items"]);
      const seen = new Set(active.map((c) => c.id));
      all = [...active, ...archived.filter((c) => !seen.has(c.id))]
        .sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)));
    }
    state.conversations = all;
  } catch (err) {
    box.innerHTML = stateBoxHtml("error",
      "Não foi possível carregar as conversas: " + err.message, "conv-retry");
    $("#conv-retry")?.addEventListener("click", loadConversationList);
    return;
  }
  paintConversationList();
}

async function renderConversations() {
  $("#content").innerHTML = `
    <div class="page-head"><h2>Conversas</h2><span class="spacer"></span>
      <button class="btn btn-primary" id="new-conv" type="button">+ Nova conversa</button></div>
    <div class="toolbar">
      <input id="conv-search" class="text-input grow" type="search"
        placeholder="Buscar por título ou conteúdo das mensagens…" aria-label="Buscar conversa"
        value="${esc(state.convQuery)}">
      <label class="check-line"><input id="conv-archived" type="checkbox"
        ${state.convShowArchived ? "checked" : ""}> Mostrar arquivadas</label>
    </div>
    <div id="conv-list">${stateBoxHtml("loading", "Carregando conversas…")}</div>`;
  $("#new-conv").addEventListener("click", () => newConversation());
  let searchTimer = null;
  $("#conv-search").addEventListener("input", (e) => {
    state.convQuery = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadConversationList, 300);
  });
  $("#conv-archived").addEventListener("change", (e) => {
    state.convShowArchived = e.target.checked;
    loadConversationList();
  });
  await loadConversationList();
}

function paintConversationList() {
  const box = $("#conv-list");
  if (!box) return;
  const q = state.convQuery.trim().toLowerCase();
  const visible = state.conversations.filter((c) =>
    state.convShowArchived || !convArchived(c));
  box.innerHTML = visible.length ? `<div class="list">${visible.map((c) => `
      <div class="row-item">
        <button class="grow" data-conv="${c.id}" type="button"
          style="background:none;border:none;color:inherit;text-align:left;cursor:pointer">
          <strong>${esc(c.title)}</strong>
          ${convArchived(c) ? `<span class="badge archived">arquivada</span>` : ""}
          ${c.mode ? `<span class="badge mode">${esc(modeLabel(c.mode))}</span>` : ""}
          <div class="muted small">${c.message_count ?? "—"} mensagem(ns) · ${fmtDate(c.updated_at)}</div>
        </button>
        <span class="row-actions">
          <button class="btn btn-sm" data-rename-conv="${c.id}" type="button">Renomear</button>
          <button class="btn btn-sm" data-archive-conv="${c.id}" type="button">
            ${convArchived(c) ? "Desarquivar" : "Arquivar"}</button>
          <button class="btn btn-danger btn-sm" data-del-conv="${c.id}" type="button">Excluir</button>
        </span>
      </div>`).join("")}</div>`
    : `<div class="empty">${q ? "Nenhuma conversa encontrada para essa busca."
        : state.convShowArchived ? "Nenhuma conversa (incluindo arquivadas)."
        : "Nenhuma conversa ativa. Marque “Mostrar arquivadas” para ver as arquivadas."}</div>`;
  box.querySelectorAll("[data-conv]").forEach((b) =>
    b.addEventListener("click", () => navigate("chat", { conversationId: +b.dataset.conv })));
  box.querySelectorAll("[data-rename-conv]").forEach((b) =>
    b.addEventListener("click", () => {
      const c = state.conversations.find((x) => x.id === +b.dataset.renameConv);
      if (c) renameConversationModal(c, loadConversationList);
    }));
  box.querySelectorAll("[data-archive-conv]").forEach((b) =>
    b.addEventListener("click", async () => {
      const c = state.conversations.find((x) => x.id === +b.dataset.archiveConv);
      if (!c) return;
      const target = !convArchived(c);
        if (await patchConversation(c.id, { archived: target },
        target ? "Conversa arquivada." : "Conversa desarquivada.")) loadConversationList();
    }));
  box.querySelectorAll("[data-del-conv]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Excluir esta conversa e suas mensagens?")) return;
      try {
        await api(`${API}/conversations/${b.dataset.delConv}`, { method: "DELETE" });
        loadConversationList();
      } catch (err) { toast(err.message); }
    }));
}

async function renderChat() {
  const data = await api(`${API}/conversations/${state.conversationId}`);
  const conversation = itemFrom(data, "conversation") || {};
  const messages = listFrom(data, ["messages", "items"]);
  if (conversation.mode) setChatMode(conversation.mode);
  state.attachments = [];
  state.unsentAttachments = [];
  const aiOff = state.provider && state.provider.status !== "configured";
  const modelName = conversation.model || conversation.model_id || conversation.deployment;
  $("#content").innerHTML = `
    <div class="chat-wrap">
      <div class="page-head" style="margin-bottom:10px">
        <button class="btn btn-ghost" id="back-convs" type="button">← Conversas</button>
        <h2 style="font-size:19px" id="chat-title">${esc(conversation.title)}</h2>
        <span id="chat-mode-badge">${conversation.mode
          ? `<span class="badge mode">modo ${esc(modeLabel(conversation.mode))}</span>` : ""}</span>
        <span id="chat-model-badge">${modelName
          ? `<span class="badge">modelo ${esc(modelName)}</span>` : ""}</span>
        <span class="spacer"></span>
        <button class="btn btn-sm" id="rename-chat" type="button">Renomear</button>
      </div>
      ${aiOff ? `<div class="banner banner-warn" style="margin:0 0 12px;max-width:none">
        <strong>IA não configurada.</strong> Suas mensagens ficam salvas; as respostas
        passam a funcionar quando o provedor Azure OpenAI for configurado no servidor.</div>` : ""}
      <div class="messages" id="messages">
        ${messages.map(msgHtml).join("") ||
          `<div class="empty">Envie a primeira mensagem para começar.</div>`}
      </div>
      <div class="chat-composer">
        <div class="attachments" id="attachments" aria-label="Anexos da conversa"></div>
        <div id="attachments-note" class="muted small"></div>
        <textarea id="chat-input" placeholder="Escreva sua mensagem..." rows="2"></textarea>
        <div class="composer-bar">
          <label class="btn btn-sm" style="cursor:pointer"
            title="Texto (txt, md, json, csv, log) entra no contexto; imagem, áudio e PDF ficam guardados na conversa">📎 Anexar
            <input id="attach-input" type="file" multiple hidden
              accept=".txt,.md,.json,.csv,.log,.png,.jpg,.jpeg,.gif,.webp,.mp3,.wav,.ogg,.m4a,.pdf">
          </label>
          ${modeSelectHtml("chat-mode")}
          <span id="models-hint">${modelsHintHtml()}</span>
          <span class="muted small hide-mobile">Enter envia · Shift+Enter quebra linha</span>
          <span class="spacer"></span>
          <button id="chat-send" class="btn btn-primary" type="button">Enviar</button>
        </div>
      </div>
    </div>`;
  scrollMessages();
  $("#back-convs").addEventListener("click", () => navigate("conversations"));
  $("#rename-chat").addEventListener("click", () =>
    renameConversationModal(conversation, () => renderChat()));
  bindModeSelect("chat-mode", (mode) => {
    // Persiste o modo na conversa; se o servidor recusar, a escolha local vale.
    api(`${API}/conversations/${state.conversationId}`, {
      method: "PATCH", body: JSON.stringify({ mode }),
    }).then(() => paintChatBadges(mode, null)).catch(() => {});
  });
  loadModels().then(() => {
    const hint = $("#models-hint");
    if (hint) hint.innerHTML = modelsHintHtml();
  });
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
  $("#attach-input").addEventListener("change", async (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    for (const file of files) await uploadAttachment(file);
  });
  loadAttachments();
  $("#chat-input").focus();
}

/* ---------- Anexos da conversa ---------- */
function attachmentName(a) {
  return a.filename || a.name || a.original_name || a.path || "arquivo";
}
function paintAttachments() {
  const box = $("#attachments");
  if (!box) return;
  box.innerHTML = state.attachments.map((a) => `
    <span class="attachment-chip" title="${esc(attachmentName(a))}">
      <span>📎</span><a class="name" style="color:inherit"
        href="${API}/conversations/${state.conversationId}/attachments/${a.id}/download"
        title="Baixar anexo">${esc(attachmentName(a))}</a>
      ${a.consumed_at ? "" : `<span class="badge mode">a enviar</span>`}
      ${a.size_bytes ?? a.size ? `<span class="muted small">${fmtBytes(a.size_bytes ?? a.size)}</span>` : ""}
      <button type="button" data-remove-attachment="${a.id}"
        aria-label="Remover anexo ${esc(attachmentName(a))}">×</button>
    </span>`).join("");
  box.querySelectorAll("[data-remove-attachment]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.removeAttachment;
      if (!confirm("Remover este anexo da conversa?")) return;
      try {
        await api(`${API}/conversations/${state.conversationId}/attachments/${id}`,
          { method: "DELETE" });
        state.attachments = state.attachments.filter((a) => String(a.id) !== String(id));
        state.unsentAttachments = state.unsentAttachments.filter((a) => String(a.id) !== String(id));
        paintAttachments();
        toast("Anexo removido.");
      } catch (err) { toast(err.message); }
    }));
}
async function loadAttachments() {
  const note = $("#attachments-note");
  try {
    const data = await api(`${API}/conversations/${state.conversationId}/attachments`);
    state.attachments = listFrom(data, ["attachments", "items", "files"]);
    // Pendentes (consumed_at vazio) entram no contexto da próxima mensagem.
    state.unsentAttachments = state.attachments.filter((a) => !a.consumed_at);
    if (note) note.textContent = state.attachments.length
      ? "Anexos de texto entram no contexto da próxima mensagem; imagem, áudio e PDF ficam guardados na conversa."
      : "";
  } catch (err) {
    state.attachments = [];
    if (note) note.textContent = err.status === 404
      ? "Anexos ainda indisponíveis neste servidor."
      : "Não foi possível carregar os anexos: " + err.message;
  }
  paintAttachments();
}
async function uploadAttachment(file) {
  const form = new FormData();
  form.append("file", file); // mesmo campo do upload de projeto existente
  try {
    const data = await apiForm(
      `${API}/conversations/${state.conversationId}/attachments`, form);
    toast(`Anexo enviado: ${file.name}`);
    await loadAttachments();
  } catch (err) {
    toast(err.status === 404
      ? "Anexos ainda indisponíveis neste servidor."
      : "Falha ao anexar: " + err.message);
  }
}

/* Formata o texto da mensagem sem HTML livre: blocos ``` viram <pre>,
   tabelas markdown viram tabela rolável, `código` vira <code>. */
function formatMsgContent(text) {
  const parts = String(text ?? "").split(/```(\w*)\n?([\s\S]*?)(?:```|$)/g);
  let html = "";
  for (let i = 0; i < parts.length; i += 3) {
    html += formatMsgText(parts[i] || "");
    if (parts[i + 2] !== undefined) {
      html += `<pre class="msg-code"><code>${esc(parts[i + 2].replace(/\n$/, ""))}</code></pre>`;
    }
  }
  return html;
}
function formatMsgText(text) {
  const lines = text.split("\n");
  let html = "", buf = [];
  const flush = () => {
    if (buf.length) {
      html += `<span class="msg-text">${esc(buf.join("\n"))
        .replace(/`([^`\n]+)`/g, "<code>$1</code>")}</span>`;
      buf = [];
    }
  };
  for (let i = 0; i < lines.length; i++) {
    const isRow = /^\s*\|.*\|\s*$/.test(lines[i]);
    const isSep = /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1] || "") &&
      (lines[i + 1] || "").includes("-");
    if (isRow && isSep) {
      flush();
      const cells = (row) => row.trim().replace(/^\||\|$/g, "")
        .split("|").map((c) => c.trim());
      const head = cells(lines[i]);
      const rows = [];
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        rows.push(cells(lines[i])); i++;
      }
      i--;
      html += `<div class="msg-table-wrap"><table class="msg-table"><thead><tr>${
        head.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${
        rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")
      }</tbody></table></div>`;
    } else buf.push(lines[i]);
  }
  flush();
  return html;
}
function msgHtml(m) {
  const meta = [];
  if (m.mode) meta.push("modo " + modeLabel(m.mode));
  const model = m.model || m.model_id || m.deployment;
  if (model) meta.push("modelo " + model);
  const tokens = firstNum(m, ["total_tokens", "tokens_total"]) ??
    (m.usage ? firstNum(m.usage, ["total_tokens", "tokens_total"]) : null);
  if (tokens !== null) meta.push(fmtNum(tokens) + " tokens");
  const atts = listFrom(m, ["attachments"]);
  return `<div class="msg ${esc(m.role)}">
    <div class="msg-role">${m.role === "user" ? "Você" : "Pandora Astra"}</div>
    <div class="msg-body">${formatMsgContent(m.content)}</div>
    ${atts.length ? `<div class="msg-attachments">${atts.map((a) =>
      "📎 " + esc(attachmentName(a))).join("<br>")}</div>` : ""}
    ${meta.length ? `<div class="msg-meta">${esc(meta.join(" · "))}</div>` : ""}
  </div>`;
}
function scrollMessages(force = true) {
  const el = $("#messages");
  if (!el) return;
  /* Streaming só acompanha se o usuário já estiver perto do fim. */
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
  if (force || nearBottom) {
    el.scrollTo({ top: el.scrollHeight, behavior: force ? "auto" : "smooth" });
  }
}
function paintChatBadges(mode, model) {
  if (mode) {
    const el = $("#chat-mode-badge");
    if (el) el.innerHTML = `<span class="badge mode">modo ${esc(modeLabel(mode))}</span>`;
  }
  if (model) {
    const el = $("#chat-model-badge");
    if (el) el.innerHTML = `<span class="badge">modelo ${esc(model)}</span>`;
  }
}

async function sendChatMessage(text) {
  const box = $("#messages");
  if (!box) return;
  const sentAttachments = state.unsentAttachments;
  state.unsentAttachments = [];
  box.querySelector(".empty")?.remove();
  box.insertAdjacentHTML("beforeend", msgHtml({
    role: "user", content: text, mode: state.chatMode,
    attachments: sentAttachments,
  }));
  scrollMessages();
  const sendBtn = $("#chat-send");
  if (sendBtn) sendBtn.disabled = true;
  try {
    // Rota real existente de envio (streaming SSE); o modo vai no corpo.
    // Os anexos já estão ligados à conversa pelo POST de anexos.
    const resp = await fetch(`${API}/chat/conversations/${state.conversationId}/stream`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: text, mode: state.chatMode }),
    });
    if (!resp.ok) {
      let message = `Erro HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        message = data?.error?.message ||
          (typeof data?.detail === "string" ? data.detail : null) || message;
      } catch { /* ok */ }
      toast(message);
      return;
    }
    const bubble = document.createElement("div");
    bubble.className = "msg assistant";
    bubble.innerHTML = `<div class="msg-role">Pandora Astra</div><div class="msg-body stream-text" aria-live="polite"></div><div class="msg-meta"></div>`;
    box.appendChild(bubble);
    const textEl = bubble.querySelector(".stream-text");
    const metaEl = bubble.querySelector(".msg-meta");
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
        let data;
        try { data = JSON.parse(dataLine.slice(5)); } catch { continue; }
        const model = data.model || data.model_id || data.deployment;
        if (data.mode || model) {
          paintChatBadges(data.mode, model);
          const parts = [];
          if (data.mode) parts.push("modo " + modeLabel(data.mode));
          if (model) parts.push("modelo " + model);
          const tokens = firstNum(data, ["total_tokens", "tokens_total"]) ??
            (data.usage ? firstNum(data.usage, ["total_tokens", "tokens_total"]) : null);
          if (tokens !== null) parts.push(fmtNum(tokens) + " tokens");
          metaEl.textContent = parts.join(" · ");
        }
        if (raw.includes("event: response.delta")) {
          textEl.textContent += data.delta;
          scrollMessages(false);
        } else if (raw.includes("event: response.failed")) {
          toast(data.error || "A IA falhou ao responder.");
          bubble.remove();
        }
      }
    }
    /* Fim do stream: aplica formatação (código/tabelas) ao texto completo. */
    if (textEl.isConnected && textEl.textContent) {
      textEl.innerHTML = formatMsgContent(textEl.textContent);
    }
  } catch (err) {
    toast("Falha de conexão ao enviar: " + err.message);
  } finally {
    if (sendBtn) sendBtn.disabled = false;
    scrollMessages();
    loadAttachments(); // atualiza "a enviar" -> consumido
  }
}

/* ---------- Artefatos ---------- */
const ARTIFACT_TYPES = [
  { id: "document", label: "Documento" }, { id: "text", label: "Texto" },
  { id: "markdown", label: "Markdown" }, { id: "code", label: "Código" },
  { id: "html", label: "HTML" }, { id: "data", label: "Dados (JSON)" },
  { id: "other", label: "Outro" },
];
function artifactName(a) { return a.name || a.title || "Artefato sem nome"; }
function artifactType(a) { return a.type || a.kind || "document"; }
function artifactTypeLabel(t) {
  return ARTIFACT_TYPES.find((x) => x.id === t)?.label || t;
}
function artifactVersion(a) {
  const v = a.version ?? a.version_number ?? a.revision;
  return v === null || v === undefined ? "—" : "v" + v;
}
function artifactTypeOptions(current) {
  const types = ARTIFACT_TYPES.some((t) => t.id === current)
    ? ARTIFACT_TYPES : [...ARTIFACT_TYPES, { id: current, label: current }];
  return types.map((t) =>
    `<option value="${esc(t.id)}"${t.id === current ? " selected" : ""}>${esc(t.label)}</option>`).join("");
}
async function downloadArtifact(a) {
  try {
    const resp = await fetch(`${API}/artifacts/${a.id}/download`,
      { credentials: "same-origin" });
    if (!resp.ok) {
      let message = `Erro HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        message = data?.error?.message ||
          (typeof data?.detail === "string" ? data.detail : null) || message;
      } catch { /* ok */ }
      throw new Error(message);
    }
    const blob = await resp.blob();
    const disposition = resp.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = match ? decodeURIComponent(match[1]) : artifactName(a);
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  } catch (err) { toast("Falha ao baixar: " + err.message); }
}
async function duplicateArtifact(a, after) {
  try {
    await api(`${API}/artifacts/${a.id}/duplicate`, { method: "POST" });
    toast("Artefato duplicado.");
    if (after) after();
  } catch (err) { toast(err.message); }
}
async function deleteArtifact(a, after) {
  if (!confirm(`Excluir o artefato "${artifactName(a)}"? Esta ação não tem desfazer.`)) return;
  try {
    await api(`${API}/artifacts/${a.id}`, { method: "DELETE" });
    toast("Artefato excluído.");
    if (after) after();
  } catch (err) { toast(err.message); }
}
function newArtifactModal() {
  openModal("Novo artefato", `
    <label class="field">Nome
      <input name="name" required maxlength="160" placeholder="Ex.: Roteiro do vídeo">
    </label>
    <label class="field">Tipo
      <select name="type">${artifactTypeOptions("document")}</select>
    </label>
    <label class="field">Conteúdo
      <textarea name="content" rows="7" maxlength="2000000"
        placeholder="Escreva o conteúdo do artefato…"></textarea>
    </label>`, async (form) => {
    const data = await api(`${API}/artifacts`, {
      method: "POST",
      body: JSON.stringify({
        name: String(form.get("name") || "").trim(),
        type: form.get("type"),
        content: form.get("content") || "",
      }),
    });
    const created = itemFrom(data, "artifact");
    toast("Artefato criado.");
    if (created?.id !== undefined && created?.id !== null) {
      navigate("artifact", { artifactId: created.id });
    } else renderArtifacts();
  }, "Criar artefato");
}

async function renderArtifacts() {
  $("#content").innerHTML = `
    <div class="page-head"><h2>Artefatos</h2><span class="spacer"></span>
      <button class="btn btn-primary" id="new-artifact" type="button">+ Novo artefato</button></div>
    <p class="muted">Documentos, textos e códigos gerados ou salvos por você,
      com versão, duplicação e download.</p>
    <div id="artifact-list" style="margin-top:16px">
      ${stateBoxHtml("loading", "Carregando artefatos…")}</div>`;
  $("#new-artifact").addEventListener("click", newArtifactModal);
  let artifacts;
  try {
    artifacts = listFrom(await api(`${API}/artifacts`), ["artifacts", "items"]);
  } catch (err) {
    $("#artifact-list").innerHTML = stateBoxHtml("error",
      err.status === 404
        ? "Artefatos ainda indisponíveis neste servidor."
        : "Não foi possível carregar os artefatos: " + err.message,
      "artifacts-retry");
    $("#artifacts-retry")?.addEventListener("click", renderArtifacts);
    return;
  }
  const box = $("#artifact-list");
  if (!artifacts.length) {
    box.innerHTML = `<div class="empty">Nenhum artefato ainda.<br>
      <button class="btn btn-primary" id="empty-artifact" type="button"
        style="margin-top:12px">Criar primeiro artefato</button></div>`;
    $("#empty-artifact").addEventListener("click", newArtifactModal);
    return;
  }
  box.innerHTML = `<div class="list">${artifacts.map((a) => `
    <div class="row-item">
      <button class="grow" data-artifact="${a.id}" type="button"
        style="background:none;border:none;color:inherit;text-align:left;cursor:pointer">
        <strong>${esc(artifactName(a))}</strong>
        <span class="badge">${esc(artifactTypeLabel(artifactType(a)))}</span>
        <span class="badge">${esc(artifactVersion(a))}</span>
        <div class="muted small">${a.updated_at ? "Atualizado em " + fmtDate(a.updated_at) : ""}
          ${(a.size_bytes ?? a.size) ? " · " + fmtBytes(a.size_bytes ?? a.size) : ""}</div>
      </button>
      <span class="row-actions">
        <button class="btn btn-sm" data-dup-artifact="${a.id}" type="button">Duplicar</button>
        <button class="btn btn-sm" data-download-artifact="${a.id}" type="button">Baixar</button>
        <button class="btn btn-danger btn-sm" data-del-artifact="${a.id}" type="button">Excluir</button>
      </span>
    </div>`).join("")}</div>`;
  const byId = (id) => artifacts.find((a) => String(a.id) === String(id));
  box.querySelectorAll("[data-artifact]").forEach((b) =>
    b.addEventListener("click", () =>
      navigate("artifact", { artifactId: b.dataset.artifact })));
  box.querySelectorAll("[data-dup-artifact]").forEach((b) =>
    b.addEventListener("click", () => duplicateArtifact(byId(b.dataset.dupArtifact), renderArtifacts)));
  box.querySelectorAll("[data-download-artifact]").forEach((b) =>
    b.addEventListener("click", () => downloadArtifact(byId(b.dataset.downloadArtifact))));
  box.querySelectorAll("[data-del-artifact]").forEach((b) =>
    b.addEventListener("click", () => deleteArtifact(byId(b.dataset.delArtifact), renderArtifacts)));
}

async function renderArtifact() {
  $("#content").innerHTML = stateBoxHtml("loading", "Carregando artefato…");
  let artifact;
  try {
    artifact = itemFrom(await api(`${API}/artifacts/${state.artifactId}`), "artifact");
    if (!artifact) throw new Error("Resposta vazia do servidor.");
  } catch (err) {
    $("#content").innerHTML = `
      <div class="page-head">
        <button class="btn btn-ghost" id="back-artifacts" type="button">← Artefatos</button></div>
      ${stateBoxHtml("error", "Não foi possível abrir o artefato: " + err.message, "artifact-retry")}`;
    $("#back-artifacts").addEventListener("click", () => navigate("artifacts"));
    $("#artifact-retry")?.addEventListener("click", renderArtifact);
    return;
  }
  $("#content").innerHTML = `
    <div class="page-head">
      <button class="btn btn-ghost" id="back-artifacts" type="button">← Artefatos</button>
      <h2>${esc(artifactName(artifact))}</h2><span class="spacer"></span>
      <span class="row-actions">
        <button class="btn btn-sm" id="dup-artifact" type="button">Duplicar</button>
        <button class="btn btn-sm" id="download-artifact" type="button">Baixar</button>
        <button class="btn btn-danger btn-sm" id="del-artifact" type="button">Excluir</button>
      </span>
    </div>
    <div class="artifact-editor">
      <div class="artifact-meta">
        <span class="badge" id="artifact-version">versão ${esc(artifactVersion(artifact))}</span>
        <span class="muted small" id="artifact-status">${artifact.updated_at
          ? "Atualizado em " + fmtDate(artifact.updated_at) : ""}</span>
      </div>
      <label class="field">Nome
        <input id="artifact-name" maxlength="160" value="${esc(artifactName(artifact))}">
      </label>
      <label class="field">Tipo
        <select id="artifact-type">${artifactTypeOptions(artifactType(artifact))}</select>
      </label>
      <label class="field">Conteúdo
        <textarea id="artifact-content" class="content" spellcheck="false"
          aria-label="Conteúdo do artefato"></textarea>
      </label>
      <div class="row-actions" style="justify-content:flex-end">
        <button class="btn btn-primary" id="save-artifact" type="button">Salvar</button>
      </div>
    </div>`;
  $("#artifact-content").value = artifact.content ?? artifact.body ?? "";
  $("#back-artifacts").addEventListener("click", () => navigate("artifacts"));
  $("#dup-artifact").addEventListener("click", () =>
    duplicateArtifact(artifact, () => navigate("artifacts")));
  $("#download-artifact").addEventListener("click", () => downloadArtifact(artifact));
  $("#del-artifact").addEventListener("click", () =>
    deleteArtifact(artifact, () => navigate("artifacts")));
  const markDirty = () => { $("#artifact-status").textContent = "Alterações não salvas"; };
  ["artifact-name", "artifact-type", "artifact-content"].forEach((id) =>
    $("#" + id).addEventListener("input", markDirty));
  $("#save-artifact").addEventListener("click", async () => {
    const name = $("#artifact-name").value.trim();
    if (!name) { toast("Informe um nome para o artefato."); return; }
    const btn = $("#save-artifact");
    btn.disabled = true;
    try {
      const data = await api(`${API}/artifacts/${artifact.id}`, {
        method: "PUT",
        body: JSON.stringify({
          name, type: $("#artifact-type").value,
          content: $("#artifact-content").value,
        }),
      });
      let saved = itemFrom(data, "artifact");
      // Se a resposta não trouxer a nova versão, busca de novo para exibir a real.
      if (!saved || (saved.version ?? saved.version_number ?? saved.revision) === undefined) {
        saved = itemFrom(await api(`${API}/artifacts/${artifact.id}`), "artifact") || saved;
      }
      if (saved) {
        artifact = { ...artifact, ...saved };
        $("#artifact-version").textContent = "versão " + artifactVersion(artifact);
      }
      $("#artifact-status").textContent = "Salvo agora";
      toast("Artefato salvo.");
    } catch (err) { toast(err.message); }
    finally { btn.disabled = false; }
  });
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
      <button class="btn" id="new-checkpoint" type="button">Checkpoint</button>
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
    </div>
    <section class="panel-box" aria-label="Checkpoints do projeto">
      <h3>Checkpoints</h3>
      <p class="muted small">Pontos de restauração do projeto inteiro.
        Restaurar volta os arquivos ao estado do checkpoint.</p>
      <div id="checkpoint-list">${stateBoxHtml("loading", "Carregando checkpoints…")}</div>
    </section>`;
  $("#back-projects").addEventListener("click", () => navigate("projects"));
  $("#new-checkpoint").addEventListener("click", () => {
    openModal("Novo checkpoint", `
      <label class="field">Nome do checkpoint
        <input name="name" required maxlength="160"
          placeholder="Ex.: antes da reformulação">
      </label>
      <label class="field">Mensagem (opcional)
        <input name="message" maxlength="500">
      </label>`, async (form) => {
      await api(`${API}/projects/${project.id}/checkpoints`, {
        method: "POST",
        body: JSON.stringify({
          name: String(form.get("name") || "").trim(),
          message: String(form.get("message") || "").trim(),
        }),
      });
      toast("Checkpoint criado.");
      loadCheckpoints(project.id);
    }, "Criar checkpoint");
  });
  loadCheckpoints(project.id);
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
        baixe o ZIP do projeto para acessá-lo.</div>
      <div id="file-history" style="padding:0 14px 14px"></div>`;
  } else {
    box.innerHTML = `
      <div class="editor-head"><strong>${esc(file.path)}</strong>
        <span class="muted small" id="editor-status">Salvo em ${fmtDate(file.updated_at)}</span>
        <span class="spacer" style="flex:1"></span>
        ${/\.html?$/i.test(file.path)
          ? `<button class="btn" id="preview-file" type="button">Preview</button>` : ""}
        <button class="btn btn-danger" id="del-file" type="button">Excluir</button>
        <button class="btn btn-primary" id="save-file" type="button">Salvar</button></div>
      <div class="editor-body">
        <div class="line-numbers" id="line-numbers">1</div>
        <textarea id="editor-text" spellcheck="false" aria-label="Editor de ${esc(file.path)}"></textarea>
      </div>
      <div class="editor-preview" id="editor-preview" hidden>
        <div class="editor-preview-head"><strong>Preview</strong>
          <span class="muted small">Visualização isolada do HTML atual (inclui alterações não salvas)</span>
          <span class="spacer" style="flex:1"></span>
          <button class="btn btn-sm" id="preview-refresh" type="button">Atualizar</button>
          <button class="btn btn-sm" id="preview-close" type="button">Fechar</button></div>
        <iframe id="preview-frame" title="Preview do projeto"
          sandbox="allow-scripts allow-forms allow-modals"></iframe>
      </div>
      <div id="file-history" style="padding:0 14px 14px"></div>`;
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
    const previewBox = $("#editor-preview");
    if (previewBox) {
      const showPreview = () => {
        previewBox.hidden = false;
        $("#preview-frame").srcdoc = textarea.value;
        previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      };
      $("#preview-file")?.addEventListener("click", showPreview);
      $("#preview-refresh").addEventListener("click", showPreview);
      $("#preview-close").addEventListener("click", () => { previewBox.hidden = true; });
    }
    $("#save-file").addEventListener("click", async () => {
      try {
        await api(`/api/v1/projects/${projectId}/files`, {
          method: "PUT",
          body: JSON.stringify({ path: file.path, content: textarea.value }),
        });
        $("#editor-status").textContent = "Salvo agora";
        toast("Arquivo salvo.");
        loadFileHistory(projectId, fileId);
      } catch (err) { toast(err.message); }
    });
  }
  loadFileHistory(projectId, fileId);
  $("#del-file").addEventListener("click", async () => {
    if (!confirm(`Excluir o arquivo "${file.path}"?`)) return;
    await api(`/api/v1/projects/${projectId}/files/${fileId}`, { method: "DELETE" });
    state.fileId = null;
    renderProject();
  });
}

/* ---------- Checkpoints e histórico de arquivo ---------- */
function checkpointFileCount(c) {
  const n = c.file_count ?? c.files_count ?? c.count ??
    (Array.isArray(c.files) ? c.files.length : null);
  return n === null || n === undefined ? "—" : n;
}
async function loadCheckpoints(projectId) {
  const box = $("#checkpoint-list");
  if (!box) return;
  let checkpoints;
  try {
    checkpoints = listFrom(
      await api(`${API}/projects/${projectId}/checkpoints`),
      ["checkpoints", "items"]);
  } catch (err) {
    box.innerHTML = `<p class="muted small" style="margin-top:10px">${err.status === 404
      ? "Checkpoints ainda indisponíveis neste servidor."
      : "Não foi possível carregar os checkpoints: " + esc(err.message)}</p>`;
    return;
  }
  if (!checkpoints.length) {
    box.innerHTML = `<p class="muted small" style="margin-top:10px">
      Nenhum checkpoint ainda. Use o botão “Checkpoint” para guardar o estado atual.</p>`;
    return;
  }
  box.innerHTML = `<div class="list">${checkpoints.map((c) => `
    <div class="row-item">
      <span class="grow"><strong>${esc(c.name || c.label || "Checkpoint")}</strong>
        <div class="muted small">${fmtDate(c.created_at)} ·
          ${checkpointFileCount(c)} arquivo(s)${c.message ? " · " + esc(c.message) : ""}</div>
        <div class="muted small" data-checkpoint-detail="${c.id}"></div></span>
      <span class="row-actions">
        <button class="btn btn-sm" data-detail-checkpoint="${c.id}" type="button">Detalhes</button>
        <button class="btn btn-sm" data-restore-checkpoint="${c.id}" type="button">Restaurar</button>
        <button class="btn btn-danger btn-sm" data-del-checkpoint="${c.id}" type="button">Excluir</button>
      </span>
    </div>`).join("")}</div>`;
  box.querySelectorAll("[data-detail-checkpoint]").forEach((b) =>
    b.addEventListener("click", async () => {
      const detailBox = box.querySelector(
        `[data-checkpoint-detail="${b.dataset.detailCheckpoint}"]`);
      detailBox.textContent = "Carregando detalhes…";
      try {
        const data = await api(
          `${API}/projects/${projectId}/checkpoints/${b.dataset.detailCheckpoint}`);
        const c = itemFrom(data, "checkpoint") || {};
        const files = listFrom(c, ["files", "items"]);
        detailBox.textContent = files.length
          ? files.map((f) => typeof f === "string" ? f : (f.path || f.name || "arquivo")).join(" · ")
          : `${checkpointFileCount(c)} arquivo(s) neste checkpoint.`;
      } catch (err) {
        detailBox.textContent = "Detalhes indisponíveis: " + err.message;
      }
    }));
  box.querySelectorAll("[data-del-checkpoint]").forEach((b) =>
    b.addEventListener("click", async () => {
      const c = checkpoints.find((x) => String(x.id) === b.dataset.delCheckpoint);
      if (!confirm(`Excluir o checkpoint "${c?.name || ""}"?`)) return;
      try {
        await api(`${API}/projects/${projectId}/checkpoints/${b.dataset.delCheckpoint}`,
          { method: "DELETE" });
        toast("Checkpoint excluído.");
        loadCheckpoints(projectId);
      } catch (err) { toast(err.message); }
    }));
  box.querySelectorAll("[data-restore-checkpoint]").forEach((b) =>
    b.addEventListener("click", async () => {
      const c = checkpoints.find((x) => String(x.id) === b.dataset.restoreCheckpoint);
      if (!confirm(`Restaurar o checkpoint "${c?.name || ""}"? ` +
        "Os arquivos atuais do projeto serão substituídos pelo estado guardado.")) return;
      try {
        await api(`${API}/projects/${projectId}/checkpoints/${b.dataset.restoreCheckpoint}/restore`,
          { method: "POST" });
        toast("Checkpoint restaurado.");
        renderProject();
      } catch (err) { toast(err.message); }
    }));
}

/* Histórico do arquivo: rota ainda a confirmar no backend v0.3.
   Tenta .../history e depois .../versions; 404 nos dois = indisponível,
   sem quebrar o editor. A restauração segue a base que respondeu. */
async function loadFileHistory(projectId, fileId) {
  const box = $("#file-history");
  if (!box) return;
  box.innerHTML = `<h3 style="font-size:15px;margin-top:14px">Histórico do arquivo</h3>
    <p class="muted small">Carregando versões…</p>`;
  const bases = [
    `${API}/projects/${projectId}/files/${fileId}/versions`,
    `${API}/projects/${projectId}/files/${fileId}/history`,
  ];
  let versions = null, usedBase = null, lastErr = null;
  for (const base of bases) {
    try {
      const data = await api(base);
      versions = listFrom(data, ["history", "versions", "items"]);
      usedBase = base;
      break;
    } catch (err) {
      lastErr = err;
      if (err.status !== 404 && err.status !== 405) break;
    }
  }
  if (!$("#file-history")) return; // usuário já trocou de tela/arquivo
  if (versions === null) {
    box.innerHTML = `<h3 style="font-size:15px;margin-top:14px">Histórico do arquivo</h3>
      <p class="muted small">${lastErr?.status === 404 || lastErr?.status === 405
        ? "Histórico indisponível neste servidor."
        : "Não foi possível carregar o histórico: " + esc(lastErr?.message || "")}</p>`;
    return;
  }
  if (!versions.length) {
    box.innerHTML = `<h3 style="font-size:15px;margin-top:14px">Histórico do arquivo</h3>
      <p class="muted small">Nenhuma versão anterior registrada.</p>`;
    return;
  }
  box.innerHTML = `<h3 style="font-size:15px;margin-top:14px">Histórico do arquivo</h3>
    <div class="list history-list">${versions.map((v) => `
      <div class="row-item">
        <span class="grow"><strong>${esc(
          v.version !== undefined && v.version !== null ? "Versão " + v.version
          : "Versão de " + fmtDate(v.created_at || v.saved_at || v.updated_at))}</strong>
          <div class="muted small">${esc(v.path || "")}
            ${(v.size_bytes ?? v.size) ? " · " + fmtBytes(v.size_bytes ?? v.size) : ""}</div></span>
        <button class="btn btn-sm" data-restore-version="${v.id}" type="button">Restaurar</button>
      </div>`).join("")}</div>`;
  box.querySelectorAll("[data-restore-version]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Restaurar esta versão do arquivo? O conteúdo atual será substituído.")) return;
      const vid = b.dataset.restoreVersion;
      try {
        // Rota canônica de restauração (a lista aceita /versions e /history).
        await api(`${API}/projects/${projectId}/files/${fileId}/versions/${vid}/restore`,
          { method: "POST" });
      } catch (err) {
        if (err.status !== 404 && err.status !== 405) { toast(err.message); return; }
        try {
          await api(`${usedBase}/${vid}/restore`, { method: "POST" });
        } catch (err2) {
          toast(err2.status === 404 || err2.status === 405
            ? "Restauração de versão indisponível neste servidor."
            : err2.message);
          return;
        }
      }
      toast("Versão restaurada.");
      renderProject();
    }));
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
/* Tokens: procura nos formatos comuns da API e, se não houver totais,
   soma o que estiver registrado no metadata do ledger. Sem dado = null
   (exibido como "—", nunca inventado). */
function usageTokens(u) {
  const sources = [u, u.tokens, u.token_usage, u.usage, u.totals].filter(Boolean);
  let input = null, output = null, total = null;
  for (const src of sources) {
    input ??= firstNum(src, ["input_tokens", "tokens_input", "prompt_tokens", "tokens_in"]);
    output ??= firstNum(src, ["output_tokens", "tokens_output", "completion_tokens", "tokens_out"]);
    total ??= firstNum(src, ["total_tokens", "tokens_total", "tokens"]);
  }
  if (input === null && output === null && total === null && Array.isArray(u.ledger)) {
    let li = 0, lo = 0, lt = 0, found = false;
    for (const entry of u.ledger) {
      let meta = entry.metadata;
      if (typeof meta === "string") { try { meta = JSON.parse(meta); } catch { meta = null; } }
      if (!meta || typeof meta !== "object") continue;
      const src = meta.usage && typeof meta.usage === "object" ? meta.usage : meta;
      const i = firstNum(src, ["input_tokens", "tokens_input", "prompt_tokens"]);
      const o = firstNum(src, ["output_tokens", "tokens_output", "completion_tokens"]);
      const t = firstNum(src, ["total_tokens", "tokens_total"]);
      if (i !== null) { li += i; found = true; }
      if (o !== null) { lo += o; found = true; }
      if (t !== null) { lt += t; found = true; }
      else if (i !== null && o !== null) lt += i + o;
    }
    if (found) { input = li || null; output = lo || null; total = lt || null; }
  }
  if (total === null && input !== null && output !== null) total = input + output;
  // token_totals devolve zeros quando nenhuma resposta trouxe usage do
  // provedor: nesse caso exibe "—" em vez de fingir consumo zero medido.
  if (u.tokens && u.tokens.responses_with_usage === 0) {
    return { input: null, output: null, total: null, today: null };
  }
  return { input, output, total,
    today: firstNum(u.tokens || {}, ["total_tokens_today"]) };
}
function ledgerTokens(entry) {
  let meta = entry.metadata;
  if (typeof meta === "string") { try { meta = JSON.parse(meta); } catch { return null; } }
  if (!meta || typeof meta !== "object") return null;
  const src = meta.usage && typeof meta.usage === "object" ? meta.usage : meta;
  return firstNum(src, ["total_tokens", "tokens_total"]) ??
    (() => {
      const i = firstNum(src, ["input_tokens", "prompt_tokens"]);
      const o = firstNum(src, ["output_tokens", "completion_tokens"]);
      return i !== null && o !== null ? i + o : null;
    })();
}

async function renderUsage() {
  const u = await api("/api/v1/usage");
  const tokens = usageTokens(u);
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
      <div class="stat-card"><div class="muted small">Tokens de entrada</div>
        <div class="value">${fmtNum(tokens.input)}</div></div>
      <div class="stat-card"><div class="muted small">Tokens de saída</div>
        <div class="value">${fmtNum(tokens.output)}</div></div>
      <div class="stat-card"><div class="muted small">Tokens no total</div>
        <div class="value">${fmtNum(tokens.total)}</div>
        ${tokens.total === null
          ? `<div class="muted small">Nenhuma resposta com usage de tokens registrado ainda.</div>`
          : tokens.today !== null
            ? `<div class="muted small">Hoje: ${fmtNum(tokens.today)} tokens</div>` : ""}</div>
    </div>
    <h2 class="section-title">Histórico de uso (ledger)</h2>
    ${u.ledger.length ? `<div class="list">${u.ledger.map((l) => `
      <div class="row-item"><span class="grow"><strong>${esc(l.kind)}</strong>
        <span class="muted small"> · quantidade ${l.quantity}</span>
        ${ledgerTokens(l) !== null
          ? `<span class="muted small"> · ${fmtNum(ledgerTokens(l))} tokens</span>` : ""}</span>
        <span class="muted small">${fmtDate(l.created_at)}</span></div>`).join("")}</div>`
      : `<div class="empty">Nenhum consumo registrado ainda.</div>`}`;
}

/* ---------- Planos ---------- */
async function renderPlans() {
  let apiPlans = [], billing = {};
  try {
    const data = await api("/api/v1/plans");
    apiPlans = data.plans || []; billing = data.billing || {};
  } catch { /* catálogo aprovado sustenta a página mesmo sem a API */ }
  const currentId = state.user?.plan_id;
  const plans = PLAN_CATALOG.map((cat) => {
    const fromApi = apiPlans.find((p) => p.id === cat.id) || {};
    return { ...cat, ...fromApi,
      name: cat.name,
      price_brl_cents: fromApi.price_brl_cents || cat.price_brl_cents,
      is_current: fromApi.is_current ?? (cat.id === currentId) };
  });
  const quotaRows = [
    ["Mensagens de IA por dia", (p) => fmtNum(p.daily_ai_messages)],
    ["Projetos", (p) => "Até " + fmtNum(p.max_projects)],
    ["Armazenamento", (p) => fmtBytes(p.storage_bytes)],
    ["Programação, sites, documentos, jogos e automações", () => "✓"],
    ["Editor com preview e download em ZIP", () => "✓"],
  ];
  $("#content").innerHTML = `
    <div class="plans-hero">
      <h2>Planos</h2>
      <p class="muted">Escolha a potência da sua Pandora Astra. Preços em reais,
        por mês, sem fidelidade. Pague com Pix, boleto ou cartão.</p>
    </div>
    <div class="plans-grid">
      ${plans.map((p) => `
      <article class="stat-card plan-card ${p.featured ? "featured" : ""}
          ${p.is_current ? "current" : ""}">
        ${p.featured ? `<span class="plan-flag">Mais popular</span>` : ""}
        <h3>${esc(p.name)} ${p.is_current ? '<span class="badge completed">seu plano</span>' : ""}</h3>
        <p class="muted small plan-tagline">${esc(p.tagline || "")}</p>
        <div class="plan-price">${fmtBRL(p.price_brl_cents)}<span>/mês</span></div>
        <ul>
          <li><strong>${fmtNum(p.daily_ai_messages)}</strong> mensagens de IA por dia</li>
          <li>Até <strong>${fmtNum(p.max_projects)}</strong> projetos</li>
          <li><strong>${fmtBytes(p.storage_bytes)}</strong> de armazenamento</li>
          <li>Programação, sites, documentos, jogos e automações</li>
        </ul>
        <button class="btn ${p.is_current ? "" : "btn-primary"} btn-block" type="button"
          data-checkout="${p.id}" ${p.is_current ? "disabled" : ""}>
          ${p.is_current ? "Plano atual" : "Assinar " + esc(p.name)}</button>
      </article>`).join("")}
    </div>
    <h3 class="section-title">Comparar cotas</h3>
    <div class="msg-table-wrap plans-compare-wrap">
      <table class="msg-table plans-compare">
        <thead><tr><th>Recurso</th>${plans.map((p) =>
          `<th class="${p.featured ? "featured-col" : ""}">${esc(p.name)}<br>
           <span class="muted small">${fmtBRL(p.price_brl_cents)}/mês</span></th>`).join("")}
        </tr></thead>
        <tbody>${quotaRows.map(([label, value]) => `<tr><td>${esc(label)}</td>${
          plans.map((p) => `<td class="${p.featured ? "featured-col" : ""}">${esc(value(p))}</td>`).join("")
        }</tr>`).join("")}
        <tr><td></td>${plans.map((p) => `<td class="${p.featured ? "featured-col" : ""}">
          <button class="btn btn-sm ${p.is_current ? "" : "btn-primary"}" type="button"
            data-checkout="${p.id}" ${p.is_current ? "disabled" : ""}>
            ${p.is_current ? "Atual" : "Assinar"}</button></td>`).join("")}</tr>
        </tbody>
      </table>
    </div>
    <p class="muted small plans-note">Pagamento processado com segurança pelo
      Mercado Pago (Pix, boleto e cartão) ou Stripe (cartão). A assinatura só é
      ativada após a confirmação do pagamento pelo provedor.</p>`;
  document.querySelectorAll("[data-checkout]").forEach((b) =>
    b.addEventListener("click", () => {
      const plan = plans.find((p) => p.id === b.dataset.checkout);
      if (plan && !plan.is_current) openCheckoutModal(plan);
    }));
}
/* ---------- Configurações / Perfil ---------- */
async function renderSettings() {
  const status = await api("/api/v1/providers/status");
  state.provider = status;
  updateProviderChip();
  if (state.user.role === "OWNER") {
    api("/api/v1/admin/resources").then((r) => {
      const box = $("#resources-box"); if (!box) return;
      const gb = (b) => (b / 1024 ** 3).toFixed(1) + " GB";
      const lim = r.concurrency_limits || {};
      box.innerHTML =
        `CPU: ${r.cpu_logical} processadores lógicos<br>` +
        `RAM: ${gb(r.ram_free_bytes)} livres de ${gb(r.ram_total_bytes)}<br>` +
        (r.gpu ? `GPU: ${esc(r.gpu.name)} · ${r.gpu.vram_used_mb}/${r.gpu.vram_total_mb} MiB · ${r.gpu.util_percent}%<br>` : "GPU: não detectada<br>") +
        `Disco: ${gb(r.disk.free_bytes)} livres<br>` +
        `App: ${(r.process_rss_bytes / 1024 ** 2).toFixed(0)} MB de RAM<br>` +
        `Filas: ${esc(JSON.stringify(r.queues))}<br>` +
        `Concorrência adaptativa (pressão ${esc(r.pressure)}): chat ${lim.chat} · documentos ${lim.documents} · mídia ${lim.media} · render ${lim.render} · indexação ${lim.indexing}`;
    }).catch(() => { const b = $("#resources-box"); if (b) b.textContent = "Medição indisponível neste servidor."; });
  }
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
      ${state.user.role === "OWNER" ? `<div class="stat-card" id="resources-card">
        <h3>Recursos da máquina</h3>
        <p class="muted small" id="resources-box">Medindo CPU, RAM, GPU, disco e filas…</p>
      </div>` : ""}
      <div class="stat-card">
        <h3>Pagamentos</h3>
        <p class="muted small">
          Mercado Pago: ${status.billing.mercadopago_configured ? "configurado" : "não configurado"}<br>
          Stripe: ${status.billing.stripe_configured ? "configurado" : "não configurado"}<br>
          Preços ativos: ${status.billing.prices_active ? "sim" : "não (a definir)"}</p>
      </div>
    </div>
    <section class="panel-box" aria-label="Memória">
      <h3>Memória</h3>
      <p class="muted small">Informações que você guarda para a Pandora Astra lembrar.
        <strong>Só as memórias ativadas entram no contexto</strong> das respostas;
        as desativadas ficam salvas, mas não são usadas.</p>
      <div id="memory-box">${stateBoxHtml("loading", "Carregando memórias…")}</div>
      <form class="memory-add" id="memory-form">
        <label class="muted small" for="memory-input">Nova memória</label>
        <textarea id="memory-input" rows="2" maxlength="2000"
          placeholder="Ex.: Meu projeto principal se chama…"></textarea>
        <div><button class="btn btn-primary" type="submit">Adicionar memória</button></div>
      </form>
    </section>`;
  $("#settings-theme").addEventListener("click", () => $("#theme-toggle").click());
  $("#memory-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#memory-input");
    const content = input.value.trim();
    if (!content) { toast("Escreva a memória antes de adicionar."); return; }
    try {
      await api(`${API}/memories`, {
        method: "POST", body: JSON.stringify({ content }),
      });
      input.value = "";
      toast("Memória adicionada.");
      loadMemories();
    } catch (err) {
      toast(err.status === 404
        ? "Memória ainda indisponível neste servidor." : err.message);
    }
  });
  loadMemories();
  $("#validate-provider")?.addEventListener("click", async () => {
    try {
      await api("/api/v1/providers/validate", { method: "POST" });
      toast("Conexão com a Azure OpenAI validada.");
    } catch (err) { toast(err.message); }
    renderSettings();
  });
}

/* ---------- Memória ---------- */
function memoryContent(m) { return m.content ?? m.text ?? m.value ?? ""; }
function memoryEnabled(m) {
  const v = m.enabled ?? m.is_enabled ?? m.active ?? true;
  return v === true || v === 1 || v === "true";
}
/* Atualização defensiva: PATCH, depois PUT, depois POST .../toggle
   (só avança em 404/405, quando a rota/método não existe). */
async function updateMemory(id, payload) {
  try {
    return await api(`${API}/memories/${id}`,
      { method: "PATCH", body: JSON.stringify(payload) });
  } catch (err) {
    if (err.status !== 404 && err.status !== 405) throw err;
  }
  try {
    return await api(`${API}/memories/${id}`,
      { method: "PUT", body: JSON.stringify(payload) });
  } catch (err) {
    if ((err.status !== 404 && err.status !== 405) ||
        !("enabled" in payload) || Object.keys(payload).length > 1) throw err;
  }
  return api(`${API}/memories/${id}/toggle`, { method: "POST" });
}
async function loadMemories() {
  const box = $("#memory-box");
  if (!box) return;
  let memories;
  try {
    memories = listFrom(await api(`${API}/memories`), ["memories", "items"]);
  } catch (err) {
    box.innerHTML = `<p class="muted small" style="margin-top:10px">${err.status === 404
      ? "Memória ainda indisponível neste servidor."
      : "Não foi possível carregar as memórias: " + esc(err.message)}</p>`;
    return;
  }
  if (!memories.length) {
    box.innerHTML = `<p class="muted small" style="margin-top:10px">
      Nenhuma memória ainda. Adicione a primeira abaixo.</p>`;
    return;
  }
  box.innerHTML = `<div class="list" style="margin-top:12px">${memories.map((m) => `
    <div class="row-item memory-item ${memoryEnabled(m) ? "" : "off"}">
      <span class="grow">${esc(memoryContent(m))}
        <div class="muted small">${memoryEnabled(m)
          ? "Ativada · entra no contexto" : "Desativada · fora do contexto"}
          ${m.created_at ? " · " + fmtDate(m.created_at) : ""}</div></span>
      <span class="row-actions">
        <button class="btn btn-sm toggle-btn ${memoryEnabled(m) ? "on" : ""}"
          data-toggle-memory="${m.id}" type="button" aria-pressed="${memoryEnabled(m)}">
          ${memoryEnabled(m) ? "Ativada" : "Desativada"}</button>
        <button class="btn btn-sm" data-edit-memory="${m.id}" type="button">Editar</button>
        <button class="btn btn-danger btn-sm" data-del-memory="${m.id}" type="button">Excluir</button>
      </span>
    </div>`).join("")}</div>`;
  const byId = (id) => memories.find((m) => String(m.id) === String(id));
  box.querySelectorAll("[data-toggle-memory]").forEach((b) =>
    b.addEventListener("click", async () => {
      const m = byId(b.dataset.toggleMemory);
      try {
        await updateMemory(m.id, { enabled: !memoryEnabled(m) });
        toast(memoryEnabled(m) ? "Memória desativada." : "Memória ativada.");
        loadMemories();
      } catch (err) { toast(err.message); }
    }));
  box.querySelectorAll("[data-edit-memory]").forEach((b) =>
    b.addEventListener("click", () => {
      const m = byId(b.dataset.editMemory);
      openModal("Editar memória", `
        <label class="field">Memória
          <textarea name="content" rows="4" maxlength="2000" required>${esc(memoryContent(m))}</textarea>
        </label>`, async (form) => {
        await updateMemory(m.id,
          { content: String(form.get("content") || "").trim() });
        toast("Memória atualizada.");
        loadMemories();
      });
    }));
  box.querySelectorAll("[data-del-memory]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Excluir esta memória?")) return;
      try {
        await api(`${API}/memories/${b.dataset.delMemory}`, { method: "DELETE" });
        toast("Memória excluída.");
        loadMemories();
      } catch (err) { toast(err.message); }
    }));
}

function updateProviderChip() {
  const chip = $("#provider-chip");
  const text = chip.querySelector(".provider-text") || chip;
  if (!state.provider) { text.textContent = "IA: verificando…"; return; }
  if (state.provider.status === "configured") {
    const label = "IA: " + (state.provider.deployment || "configurada");
    text.textContent = label;
    chip.title = label; // nome completo no hover; o chip trunca sem escapar
    chip.className = "provider-chip ok";
  } else {
    text.textContent = "IA: não configurada";
    chip.title = "IA: não configurada";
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
  $("#user-name").title = state.user.name || "";
  $("#user-plan").textContent = "Plano " + state.user.plan_id +
    (state.user.role === "OWNER" ? " · proprietário" : "");
  $("#user-plan").title = $("#user-plan").textContent;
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
