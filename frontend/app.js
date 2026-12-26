"use strict";
/* Pandora Astra SPA (vanilla, sem build step). Tudo ligado à API real. */

const $ = (sel) => document.querySelector(sel);
const API = "/api/v1"; // prefixo real das rotas existentes (app/routers/)
/* Rotas bilíngues: a mesma SPA é servida em PT (/planos) e EN
   (/en/planos). Toda decisão de rota usa routePath() (sem o prefixo
   /en) e todo redirect interno usa localizedPath(), senão /en/cadastro,
   /en/termos, /en/planos etc. caíam no visitante/home. */
function uiLang() {
  try {
    const q = new URLSearchParams(location.search).get("lang");
    if (q && q.toLowerCase().startsWith("en")) return "en";
    if (q && q.toLowerCase().startsWith("pt")) return "pt";
  } catch {}
  if (/^\/en(\/|$)/.test(location.pathname)) return "en";
  try {
    const stored = localStorage.getItem("pandora-lang") || "";
    if (stored.toLowerCase().startsWith("en")) return "en";
  } catch {}
  return document.documentElement.lang === "en" ? "en" : "pt";
}
function routePath(pathname = location.pathname) {
  if (pathname === "/en") return "/";
  return pathname.startsWith("/en/") ? pathname.slice(3) : pathname;
}
function localizedPath(path) {
  if (uiLang() !== "en") return path;
  return path === "/" ? "/en" : "/en" + path;
}
// Bloco Google inteiro (divisor "ou" + botão + texto de termos) nasce
// oculto e só aparece junto, com credencial configurada (status real).
fetch(`${API}/auth/google/status`).then((r) => r.json()).then((st) => {
  if (st.configured) document.querySelectorAll("[data-google-auth]")
    .forEach((b) => { b.hidden = false; });
}).catch(() => {});

/* Contador de visitas + beacon + presença (padrão Gaia): o beacon
   confirma humano no navegador; heartbeat de 30s mostra sessões ativas
   no admin. Sem IP/UA bruto no servidor (hash com salt rotativo). */
const visitSessionId = (() => {
  try {
    let id = sessionStorage.getItem("pandora-visit-session");
    if (!id) {
      id = (crypto.randomUUID ? crypto.randomUUID()
        : String(Date.now()) + Math.random().toString(16).slice(2));
      sessionStorage.setItem("pandora-visit-session", id);
    }
    return id;
  } catch (e) { return ""; }
})();
let visitPath = location.pathname || "/";
let visitLastPath = "", visitLastAt = 0;
function visitBeacon(path, heartbeat = false) {
  visitPath = path;
  if (!heartbeat) {
    const now = Date.now();
    if (path === visitLastPath && now - visitLastAt < 10000) return;
    visitLastPath = path; visitLastAt = now;
  }
  fetch(`${API}/visits/beacon`, {
    method: "POST", keepalive: true,
    headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra" },
    body: JSON.stringify({ path, session_id: visitSessionId, heartbeat }),
  }).catch(() => {});
}
const VISIT_VIEW_PATHS = { home: "/", plans: "/planos", admin: "/admin", profile: "/perfil" };
visitBeacon(visitPath);
setInterval(() => { if (!document.hidden) visitBeacon(visitPath, true); }, 30000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) visitBeacon(visitPath, true);
});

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
  { id: "free", name: "Free", price_brl_cents: 0, price_usd_cents: 0,
    daily_ai_messages: 5, max_projects: 1, storage_bytes: 20 * 1024 ** 2,
    tagline: "Amostra do potencial: qualidade real, limites de quantidade" },
  { id: "starter", name: "Starter", price_brl_cents: 1990, price_usd_cents: 490,
    daily_ai_messages: 20, max_projects: 3, storage_bytes: 100 * 1024 ** 2,
    tagline: "Para começar a criar com IA" },
  { id: "creator", name: "Creator", price_brl_cents: 4990, price_usd_cents: 990, featured: true,
    daily_ai_messages: 100, max_projects: 15, storage_bytes: 1024 ** 3,
    tagline: "Para criadores e freelancers" },
  { id: "pro", name: "Pro", price_brl_cents: 9990, price_usd_cents: 1990,
    daily_ai_messages: 300, max_projects: 50, storage_bytes: 5 * 1024 ** 3,
    tagline: "Para profissionais e uso intenso" },
  { id: "ultra", name: "Ultra", price_brl_cents: 19990, price_usd_cents: 3990,
    daily_ai_messages: 1000, max_projects: 200, storage_bytes: 25 * 1024 ** 3,
    tagline: "Potência máxima para produção" },
  { id: "business", name: "Business", price_brl_cents: 49990, price_usd_cents: 9990,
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
  game3d: { kind: "game3d", label: "Criar jogo 3D", icon: "3D", endpoint: `${API}/builder/generate`,
    prompt: "Crie um jogo 3D jogável no navegador: descreva o gênero (corrida, plataforma 3D, " +
      "arena/tiro ou exploração), o tema e os controles (teclado, mouse ou toque). " },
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
/* Modelos do chat (seletor visível visitante/logado). O GPT-6.3 Astra é
   a base ativa; Grok 4.7 e Claude Opus 5.6 só são oferecidos como
   disponíveis quando a API (GET /models ou /capabilities) confirmar a
   ativação — até lá aparecem no seletor como "ativação pendente",
   desabilitados, sem promessa de disponibilidade ou de data. Os ids
   abaixo são os canônicos do frontend; se a API listar o modelo com
   outro id, o id da API é adotado no payload (ver applyModelCatalog). */
const CHAT_MODELS = [
  { id: "gpt-6.3", label: "GPT-6.3 Astra", provider: "Microsoft Azure",
    base: true },
  { id: "grok-4.7", label: "Grok 4.7",
    provider: "xAI via Microsoft Azure" },
  { id: "claude-opus-5.6", label: "Claude Opus 5.6",
    provider: "Anthropic via Microsoft Azure" },
];
/* Provedor como a API nomeia -> texto para o usuário. */
function providerLabel(value) {
  const key = normalizeModelKey(value);
  if (!key) return "";
  if (key.includes("foundry") && key.includes("grok")) {
    return "xAI via Microsoft Azure";
  }
  if (key.includes("foundry") && (key.includes("anthropic")
      || key.includes("claude") || key.includes("opus"))) {
    return "Anthropic via Microsoft Azure";
  }
  if (key.includes("azure")) return "Microsoft Azure";
  if (key === "xai") return "xAI via Microsoft Azure";
  if (key === "anthropic") return "Anthropic via Microsoft Azure";
  return String(value);
}
function normalizeModelKey(value) {
  return String(value ?? "").toLowerCase().normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}
/* Casa qualquer grafia vinda da API/resposta (id, deployment, label)
   com o catálogo: "grok-4-7", "xAI Grok 4.7", "claude-opus-5-6",
   "gpt-6.3", "deployment gpt-6.3-astra" etc. */
function chatModelByValue(value) {
  const key = normalizeModelKey(value);
  if (!key) return null;
  if (key.includes("grok")) return CHAT_MODELS[1];
  if (key.includes("claude") || key.includes("opus")) return CHAT_MODELS[2];
  if (key.includes("gpt") || key.includes("astra") || key.includes("6-3")) {
    return CHAT_MODELS[0];
  }
  return CHAT_MODELS.find((m) => normalizeModelKey(m.id) === key) || null;
}
function modelLabel(value) {
  const known = chatModelByValue(value);
  return known ? known.label : String(value || "");
}
function defaultModelAvailability() {
  return Object.fromEntries(CHAT_MODELS.map((m) => [m.id, {
    status: m.base ? "available" : "pending",
    reason: m.base ? "" : "ativação pendente no servidor",
    apiId: null, region: "", internalPrice: "",
  }]));
}
const state = {
  user: null, workspace: null, provider: null,
  view: "home", conversationId: null, projectId: null, fileId: null,
  artifactId: null, projects: [], conversations: [], authMode: "login",
  chatMode: CHAT_MODES.some((m) => m.id === localStorage.getItem("pandora-chat-mode"))
    ? localStorage.getItem("pandora-chat-mode") : "balanced",
  chatModel: chatModelByValue(localStorage.getItem("pandora-chat-model"))?.id
    || CHAT_MODELS[0].id,
  modelAvailability: defaultModelAvailability(),
  models: null, modelsChecked: false,
  attachments: [], unsentAttachments: [],
  convQuery: "", convShowArchived: false,
  chatSending: false, chatAbort: null, msgText: new Map(),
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
/* ---------- Seletor de modelo do chat ---------- */
function modelInfo(id) {
  return CHAT_MODELS.find((m) => m.id === id) || CHAT_MODELS[0];
}
function modelAvailability(id) {
  return state.modelAvailability[id]
    || { status: "pending", reason: "ativação pendente no servidor" };
}
function modelIsAvailable(id) {
  return modelAvailability(id).status === "available";
}
/* Modelo que realmente vai no payload: a escolha salva, se ativa; se a
   escolha estiver pendente/indisponível, a base GPT-6.3 Astra (o hint
   avisa — nunca fingimos que o modelo pendente respondeu). */
function effectiveChatModel() {
  return modelIsAvailable(state.chatModel)
    ? modelInfo(state.chatModel) : CHAT_MODELS[0];
}
function effectiveModelPayload() {
  const model = effectiveChatModel();
  return modelAvailability(model.id).apiId || model.id;
}
function modelStatusText(id) {
  const info = modelAvailability(id);
  if (info.status === "available") return "ativo";
  if (info.status === "unavailable") return "indisponível no momento";
  return "ativação pendente";
}
function modelOptionLabel(model) {
  const suffix = model.base && modelIsAvailable(model.id) ? " (base)"
    : modelIsAvailable(model.id) ? ""
    : ` — ${modelStatusText(model.id)}`;
  return `${model.label}${suffix}`;
}
function modelOptionsHtml() {
  return CHAT_MODELS.map((m) => {
    const info = modelAvailability(m.id);
    const title = `${m.label} · ${m.provider} · ${modelStatusText(m.id)}`
      + (info.region ? ` · região ${info.region}` : "")
      + (info.reason && !modelIsAvailable(m.id) ? ` · ${info.reason}` : "");
    return `<option value="${m.id}" title="${esc(title)}"`
      + `${m.id === state.chatModel ? " selected" : ""}`
      + `${modelIsAvailable(m.id) ? "" : " disabled"}>`
      + `${esc(modelOptionLabel(m))}</option>`;
  }).join("");
}
function modelSelectHtml(id) {
  return `<label class="muted small model-field">Modelo
    <select id="${id}" class="model-select" aria-label="Modelo de IA do chat">
      ${modelOptionsHtml()}
    </select></label>`;
}
function modelHintHtml() {
  const chosen = modelInfo(state.chatModel);
  const info = modelAvailability(chosen.id);
  const region = info.region ? ` · região ${esc(info.region)}` : "";
  if (modelIsAvailable(chosen.id)) {
    return `${esc(chosen.label)} · ${esc(chosen.provider)} · ativo${region}`
      + " · mesma qualidade em todos os planos (limite é quantidade)";
  }
  return `${esc(chosen.label)} · ${esc(chosen.provider)} · `
    + `${esc(modelStatusText(chosen.id))}`
    + (info.reason ? ` (${esc(info.reason)})` : "")
    + " — sua escolha fica salva e as respostas usam o GPT-6.3 Astra"
    + " até a ativação ser concluída.";
}
function refreshModelSelectors() {
  document.querySelectorAll("select.model-select").forEach((el) => {
    el.innerHTML = modelOptionsHtml();
    el.value = state.chatModel;
  });
  document.querySelectorAll("[data-model-hint]").forEach((el) => {
    el.innerHTML = modelHintHtml();
    el.classList.toggle("model-hint-pending",
      !modelIsAvailable(state.chatModel));
  });
}
function setChatModel(value) {
  const model = chatModelByValue(value);
  if (!model) return;
  state.chatModel = model.id;
  try { localStorage.setItem("pandora-chat-model", model.id); } catch {}
  refreshModelSelectors();
}
function bindModelSelect(id, onChange) {
  const el = $("#" + id);
  if (!el) return;
  el.innerHTML = modelOptionsHtml();
  el.value = state.chatModel;
  el.addEventListener("change", (e) => {
    setChatModel(e.target.value);
    if (onChange) onChange(e.target.value);
  });
}
/* Preço interno (admin): só o que a API informar — nunca estimativa
   inventada. Aceita objeto pricing ou campos de preço/custo numéricos. */
function internalPriceText(item) {
  if (!item || typeof item !== "object") return "";
  const priceIn = firstNum(item, ["price_input_usd_per_m",
    "input_price_usd_per_m", "price_input_per_1m"]);
  const priceOut = firstNum(item, ["price_output_usd_per_m",
    "output_price_usd_per_m", "price_output_per_1m"]);
  if (priceIn !== null || priceOut !== null) {
    return [priceIn !== null ? `entrada US$ ${priceIn}/1M tokens` : "",
            priceOut !== null ? `saída US$ ${priceOut}/1M tokens` : ""]
      .filter(Boolean).join(" · ");
  }
  const costUsd = firstNum(item, ["cost_usd", "estimated_cost_usd",
    "total_cost_usd"]);
  if (costUsd !== null) return `US$ ${costUsd.toFixed(4)}`;
  const sources = [item.pricing, item.price, item.costs, item]
    .filter((s) => s && typeof s === "object");
  const parts = [];
  for (const src of sources) {
    for (const [key, value] of Object.entries(src)) {
      if (!/price|cost|preco|custo/i.test(key)) continue;
      if (/without|count|responses|tokens/i.test(key)) continue;
      if (typeof value === "number" && Number.isFinite(value)) {
        const currency = src.currency || item.currency || "";
        parts.push(`${key}: ${currency ? currency + " " : ""}${value}`);
      } else if (typeof value === "string" && value.trim()
          && key !== "currency") {
        parts.push(`${key}: ${value.trim()}`);
      }
    }
    if (parts.length) break;
  }
  return parts.slice(0, 4).join(" · ");
}
function modelStatusFromItem(item, currentStatus) {
  // Lista de ids sem estado (ex.: /guest/status) não prova ativação:
  // mantém o estado conhecido (pendente continua pendente).
  if (item?._bareString) return currentStatus || "pending";
  for (const key of ["available", "enabled", "configured", "active",
                     "ready", "deployed"]) {
    if (typeof item?.[key] === "boolean") {
      return item[key] ? "available" : "pending";
    }
  }
  const raw = normalizeModelKey(item?.status || item?.state
    || item?.availability || "");
  if (["available", "active", "ready", "enabled", "online",
       "configured", "deployed", "ativo", "disponivel"].includes(raw)) {
    return "available";
  }
  if (["unavailable", "disabled", "offline", "error", "failed",
       "indisponivel"].includes(raw)) return "unavailable";
  if (raw) return "pending"; // pending/deploying/not-configured/…
  const reason = String(item?.reason || item?.message || "");
  if (/pendente|n[aã]o configurado|not configured|em\s+breve/i.test(reason)) {
    return "pending";
  }
  return "available"; // listado pela API sem ressalva = oferecido
}
/* Extrai candidatos a modelo de formatos comuns de /models,
   /capabilities e /guest/status, sem confundir com os modos do chat
   (flash/balanced/…) nem com métricas de uso (by_model). */
function modelCandidatesFrom(data) {
  if (!data || typeof data !== "object") return [];
  const out = [];
  const push = (item, fallbackId, fromCapability = false) => {
    const bareString = typeof item === "string";
    if (bareString) item = { id: item, _bareString: true };
    if (!item || typeof item !== "object") return;
    const value = item.model || item.model_id || item.id || item.name
      || item.label || item.deployment || fallbackId;
    if (chatModelByValue(value)) {
      out.push({ ...item, _value: value, _fromCapability: fromCapability });
    }
  };
  for (const key of ["models", "chat_models", "available_models",
                     "model_catalog", "deployments"]) {
    const list = data[key];
    if (Array.isArray(list)) list.forEach((item) => push(item));
    else if (list && typeof list === "object") {
      Object.entries(list).forEach(([k, v]) => push(v, k));
    }
  }
  for (const key of ["ai", "chat", "provider_info"]) {
    if (data[key] && typeof data[key] === "object") {
      out.push(...modelCandidatesFrom(data[key]));
    }
  }
  if (Array.isArray(data.providers)) {
    for (const provider of data.providers) {
      if (Array.isArray(provider?.models)) {
        provider.models.forEach((item) => push(item));
      } else push(provider);
    }
  }
  if (Array.isArray(data.capabilities)) {
    for (const cap of data.capabilities) {
      const value = cap?.model || cap?.model_id || cap?.id || cap?.name;
      if (/model|grok|claude|opus|gpt|astra/i.test(String(value || ""))) {
        push(cap, value, true);
      }
    }
  }
  for (const [key, value] of Object.entries(data)) {
    if (value && typeof value === "object" && !Array.isArray(value)
        && chatModelByValue(key)) push(value, key);
  }
  return out;
}
function applyModelCatalog(data) {
  if (!data || typeof data !== "object") return false;
  let applied = false;
  for (const item of modelCandidatesFrom(data)) {
    const model = chatModelByValue(item._value);
    if (!model) continue;
    const current = modelAvailability(model.id);
    // Capability só fornece estado; o id dela não é id de modelo.
    const apiId = item._fromCapability
      ? (item.model_id || (typeof item.model === "string" ? item.model : null))
      : (item.id || item.model_id
        || (typeof item.model === "string" ? item.model : null));
    state.modelAvailability[model.id] = {
      status: modelStatusFromItem(item, current.status),
      reason: String(item.reason || item.status_reason || item.message
        || current.reason || ""),
      // Id da API vira o payload; deployment Azure sozinho não vira id.
      apiId: apiId && normalizeModelKey(apiId) !== "chat"
        ? String(apiId) : current.apiId,
      region: String(item.region || item.location || item.azure_region
        || item.deployment_region || current.region || ""),
      internalPrice: internalPriceText(item) || current.internalPrice || "",
    };
    applied = true;
  }
  if (typeof data.configured === "boolean" && !applied) {
    // /models atual: só a base Azure, sem lista multi-modelo ainda.
    state.modelAvailability[CHAT_MODELS[0].id] = {
      ...modelAvailability(CHAT_MODELS[0].id),
      status: data.configured ? "available" : "unavailable",
      reason: data.configured ? ""
        : "provedor de IA não configurado neste servidor",
    };
    applied = true;
  }
  const defaultModel = data.default_model || data.defaultModel
    || data.selected_model;
  if (defaultModel && !localStorage.getItem("pandora-chat-model")) {
    const model = chatModelByValue(defaultModel);
    if (model && modelIsAvailable(model.id)) setChatModel(model.id);
  }
  if (applied) refreshModelSelectors();
  return applied;
}
/* GET /models é defensivo: se o servidor ainda não expõe multi-modelo,
   a base segue ativa e os demais ficam "ativação pendente" no seletor,
   sem bloquear o chat. /capabilities é a segunda fonte de estado. */
async function loadModels(force = false) {
  if (state.modelsChecked && !force) return state.models;
  state.modelsChecked = true;
  try {
    const data = await api(`${API}/models`);
    const list = listFrom(data, ["modes", "items"]);
    state.models = {
      deployment: data?.deployment || null,
      modes: list.map((m) => typeof m === "string"
        ? { id: m, label: m }
        : { id: m.id || m.name || m.mode,
            label: m.label || m.name || m.id || m.mode,
            description: m.description || "" })
        .filter((m) => m.id && CHAT_MODES.some((mode) => mode.id === m.id)),
    };
    applyModelCatalog(data);
    if (!localStorage.getItem("pandora-chat-mode") && data?.default_mode) {
      setChatMode(data.default_mode);
    }
  } catch { state.models = { deployment: null, modes: [] }; }
  const pending = CHAT_MODELS.some((m) => !m.base && !modelIsAvailable(m.id));
  if (pending && state.user) {
    try { applyModelCatalog(await api(`${API}/capabilities`)); }
    catch { /* estado honesto já está no seletor */ }
  }
  refreshModelSelectors();
  return state.models;
}
function modelsHintHtml() {
  return modelHintHtml();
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
    headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try { data = await resp.json(); } catch { /* sem corpo JSON */ }
  if (!resp.ok) {
    // 422 do FastAPI traz detail como lista: mostrar o motivo real em
    // vez de "Erro HTTP 422" genérico (vídeo/imagem "não gerava" sem
    // explicação quando o payload passava do limite).
    const detailMsg = typeof data?.detail === "string" ? data.detail
      : Array.isArray(data?.detail)
        ? data.detail.map((d) => d?.msg).filter(Boolean).join("; ")
        : null;
    const message = data?.error?.message || detailMsg ||
      `Erro HTTP ${resp.status}`;
    const err = new Error(message);
    err.status = resp.status;
    err.code = data?.error?.error_code || null;
    throw err;
  }
  return data;
}

/* Upload multipart (sem Content-Type manual: o navegador define o boundary). */
async function apiForm(path, formData) {
  const resp = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "PandoraAstra" }, body: formData });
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
$("#theme-toggle").addEventListener("click", async () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(next);
  if (state.user) {
    try { await api("/api/v1/profile", { method: "PATCH", body: JSON.stringify({ theme: next }) }); } catch {}
  }
});

/* ---------- Autenticação: login, cadastro e recuperação são telas separadas ---------- */
const AUTH_VIEWS = ["#login-view", "#register-view", "#reset-view", "#recovery-view", "#guest-view"];
function showOnly(viewSel) {
  for (const sel of AUTH_VIEWS) { const el = $(sel); if (el) el.hidden = sel !== viewSel; }
  const legal = $("#legal-view"); if (legal) legal.hidden = true;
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
const GOOGLE_LOGIN_MSG = {
  indisponivel: "Login com Google ainda não foi ativado pelo administrador. Entre com e-mail e senha por enquanto.",
  cancelado: "Login com Google cancelado.",
  falha: "Não foi possível concluir o login com Google. Tente de novo ou entre com e-mail e senha.",
  "nao-verificado": "O Google não confirmou um e-mail verificado para esta conta.",
  "estado-invalido": "A tentativa de login com Google expirou. Tente de novo.",
  bloqueado: "Conta bloqueada. Fale com o suporte: usaesuporte@gmail.com.",
  mfa: "Esta conta tem MFA ativo: entre com e-mail, senha e o código do autenticador.",
};
(() => {
  const g = new URLSearchParams(location.search).get("google");
  if (g && GOOGLE_LOGIN_MSG[g]) {
    const errEl = $("#login-error");
    if (errEl) { errEl.textContent = GOOGLE_LOGIN_MSG[g]; errEl.hidden = false; }
  }
})();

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
      body: JSON.stringify({ email: $("#login-email").value.trim(), password: $("#login-password").value,
        mfa_code: $("#login-mfa-code")?.value.trim() || null }),
    });
    okEl.textContent = "Entrando…"; okEl.hidden = false;
    history.replaceState(null, "", localizedPath("/"));
    if (!(await boot())) {
      errEl.textContent = "Login aceito, mas a sessão não foi mantida neste navegador. Tente entrar de novo; se continuar, peça um link em Esqueci minha senha.";
      errEl.hidden = false; okEl.hidden = true;
    }
  } catch (err) {
    if (err.code === "mfa_required") {
      $("#login-mfa-label").hidden = false;
      $("#login-mfa-code").focus();
      errEl.textContent = "Esta conta tem MFA ativo. Digite o código do aplicativo autenticador (ou um código de recuperação) e entre de novo.";
    } else {
      errEl.textContent = err.message;
    }
    errEl.hidden = false;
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
  if (!$("#register-accept-terms")?.checked) {
    errEl.textContent = "Aceite os Termos de Uso e a Política de Privacidade para criar a conta.";
    errEl.hidden = false; return;
  }
  const password = $("#register-password").value;
  if (password !== $("#register-password-confirm").value) {
    errEl.textContent = "As senhas não conferem. Digite a mesma senha nos dois campos.";
    errEl.hidden = false; return;
  }
  registerSubmitting = true; btn.disabled = true; btn.textContent = "Criando conta…";
  try {
    await api("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify({ name: $("#register-name").value.trim(), email: $("#register-email").value.trim(), password, accept_terms: true, marketing_opt_in: !!$("#register-marketing-optin")?.checked, marketing_interest: $("#register-marketing-interest")?.value || "geral" }),
    });
    okEl.textContent = "Conta criada. Entrando…"; okEl.hidden = false;
    history.replaceState(null, "", localizedPath("/"));
    if (!(await boot())) {
      errEl.textContent = "Sua conta foi criada, mas a sessão não foi mantida neste navegador. Entre pela tela de login com o e-mail e a senha que você acabou de cadastrar.";
      errEl.hidden = false; okEl.hidden = true;
    }
  } catch (err) {
    if (err.status === 409 && (await boot())) return; // já logado: entra direto
    errEl.textContent = err.status === 409
      ? "Já existe conta com este e-mail. Entre pela tela de login — ou peça um link em Esqueci minha senha."
      : err.message;
    errEl.hidden = false;
  } finally {
    registerSubmitting = false; btn.disabled = false; btn.textContent = "Criar conta";
  }
});

$("#user-chip")?.addEventListener("click", () => navigate("profile"));
$("#btn-logout").addEventListener("click", async () => {
  await api("/api/v1/auth/logout", { method: "POST" }).catch(() => {});
  location.href = localizedPath("/");
});

/* ---------- Navegação ---------- */
function showSkeleton() {
  $("#content").innerHTML = `<div class="skeleton-wrap" aria-label="Carregando">
    <div class="skeleton skeleton-title"></div>
    <div class="cards">${"<div class=\"skeleton skeleton-card\"></div>".repeat(6)}</div></div>`;
}
function navigate(view, params = {}) {
  if (view !== "admin" && typeof stopAdminRefresh === "function") stopAdminRefresh();
  visitBeacon(VISIT_VIEW_PATHS[view] || `/app/${view}`);
  state.view = view;
  Object.assign(state, params);
  $("#content").classList.toggle("content-chat", view === "chat");
  if (["home", "code", "openhands", "conversations", "projects", "artifacts",
    "tasks", "usage", "plans", "studios", "marketplace", "notifications"].includes(view)) showSkeleton();
  document.querySelectorAll(".nav-item").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".bottom-nav button[data-view]").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view));
  $("#sidebar").classList.remove("open");
  syncSidebarToggle();
  const renderers = {
    home: renderHome, code: renderCode,
    openhands: () => window.renderOpenHands(),
    conversations: renderConversations, chat: renderChat,
    projects: renderProjects, project: renderProject, tasks: renderTasks,
    artifacts: renderArtifacts, artifact: renderArtifact,
    usage: renderUsage, plans: renderPlans, settings: renderSettings, admin: renderAdmin, profile: renderProfile,
    studios: renderStudios, marketplace: renderMarketplace, notifications: renderNotifications,
  };
  return (renderers[view] || renderHome)().catch((err) => {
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
/* Sidebar: toggle sempre visível (aba na borda), estado persistido no
   desktop e gaveta abre/fecha no mobile. Antes, recolhida, a setinha
   escapava da largura de 68px e era cortada — não dava para reabrir. */
const SIDEBAR_KEY = "pandora-sidebar-collapsed";
function syncSidebarToggle() {
  const sb = $("#sidebar"), btn = $("#sidebar-toggle");
  if (!sb || !btn) return;
  const mobile = window.matchMedia("(max-width:820px)").matches;
  const expanded = mobile ? sb.classList.contains("open")
                          : !sb.classList.contains("collapsed");
  btn.setAttribute("aria-expanded", String(expanded));
  const label = mobile ? (expanded ? "Fechar menu" : "Abrir menu")
                       : (expanded ? "Recolher menu" : "Expandir menu");
  btn.setAttribute("aria-label", label);
  btn.title = label;
  $("#mobile-menu")?.setAttribute("aria-expanded",
    String(sb.classList.contains("open")));
}
if (localStorage.getItem(SIDEBAR_KEY) === "1")
  $("#sidebar").classList.add("collapsed");
syncSidebarToggle();
$("#sidebar-toggle").addEventListener("click", () => {
  const sb = $("#sidebar");
  if (window.matchMedia("(max-width:820px)").matches) {
    sb.classList.toggle("open");
  } else {
    sb.classList.toggle("collapsed");
    localStorage.setItem(SIDEBAR_KEY,
      sb.classList.contains("collapsed") ? "1" : "0");
  }
  syncSidebarToggle();
});
$("#mobile-menu").addEventListener("click", () => {
  $("#sidebar").classList.toggle("open");
  syncSidebarToggle();
});
window.addEventListener("resize", syncSidebarToggle);
$("#btn-new-chat").addEventListener("click", () => newConversation());
$("#bottom-create").addEventListener("click", () => navigate("home"));
/* Jogo 3D visível na sidebar e na bottom-nav: inicia o serviço game3d. */
["#nav-game3d", "#bottom-game3d"].forEach((sel) =>
  $(sel)?.addEventListener("click", () => {
    $("#sidebar").classList.remove("open");
    serviceDescriptionModal("game3d");
  }));

async function newConversation(firstMessage) {
  const { conversation } = await api("/api/v1/conversations", {
    method: "POST",
    body: JSON.stringify({ title: "Nova conversa", mode: state.chatMode,
      model: effectiveModelPayload() }),
  });
  // Aguarda a tela do chat montar de verdade (renderChat busca a conversa
  // na API e leva >60ms): enviar antes fazia sendChatMessage cair no
  // vazio (#messages inexistente) e a 1ª mensagem sumia sem erro.
  await navigate("chat", { conversationId: conversation.id });
  if (firstMessage) await sendChatMessage(firstMessage);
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
/* Preço do plano no idioma da UI: EN = USD (Stripe), PT = BRL. */
function fmtPlanPrice(plan) {
  if (uiLang() === "en") {
    return ((plan.price_usd_cents || 0) / 100).toLocaleString("en-US",
      { style: "currency", currency: "USD" });
  }
  return fmtBRL(plan.price_brl_cents || 0);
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
  if (!state.user) { location.href = localizedPath("/cadastro"); return; }
  const en = uiLang() === "en";
  const providers = en
    ? CHECKOUT_CONFIG.providers.filter((p) => p.id === "stripe")
    : CHECKOUT_CONFIG.providers;
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal checkout-modal" role="dialog" aria-label="Assinar ${esc(plan.name)}">
      <h3>Assinar ${esc(plan.name)}</h3>
      <p class="checkout-price">${fmtPlanPrice(plan)}<span>/mês</span></p>
      <p class="muted small">Escolha como pagar. Você será levado ao pagamento
        seguro do provedor; nenhuma cobrança acontece nesta tela.</p>
      <div class="checkout-options">
        ${providers.map((p) => `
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
const servicesInFlight = new Set();
function serviceDescriptionModal(serviceId) {
  const svc = SERVICE_CONFIG[serviceId];
  openModal(svc.label, `<label class="field">Descreva o que você quer
    <textarea name="description" rows="4" required maxlength="4000"
      placeholder="${esc(svc.prompt)}"></textarea></label>`,
    async (form) => {
      const description = String(form.get("description") || "").trim();
      if (!description) throw new Error("Descreva o que você quer criar.");
      await startService(serviceId, { description });
    }, "Criar agora");
}
async function startService(serviceId, { description = "" } = {}) {
  if (servicesInFlight.has(serviceId)) return null;
  if (SERVICE_CONFIG[serviceId]?.endpoint && !description.trim()) {
    serviceDescriptionModal(serviceId); return null;
  }
  servicesInFlight.add(serviceId);
  try { return await startServiceInner(serviceId, { description }); }
  finally { servicesInFlight.delete(serviceId); }
}
async function startServiceInner(serviceId, { description = "" } = {}) {
  const svc = SERVICE_CONFIG[serviceId];
  if (!svc) throw new Error("Serviço desconhecido: " + serviceId);
  if (svc.endpoint) {
    const queued = await api(svc.endpoint, {
      method: "POST",
      body: JSON.stringify({ kind: svc.kind || serviceId,
        prompt: svc.prompt + description.trim() }),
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
          ${modelSelectHtml("home-model")}
          ${modeSelectHtml("home-mode")}
          <span class="spacer"></span>
          <label class="btn btn-sm" title="Anexar arquivo">📎 Anexar
            <input id="home-attach" type="file" multiple hidden></label>
          <label class="btn btn-sm" title="Tirar foto">📷 Câmera
            <input id="home-camera" type="file" hidden accept="image/*" capture="environment"></label>
          <span id="home-attach-note" class="muted small"></span>
          <button id="home-send" class="btn btn-primary" type="button">Enviar</button>
          <span class="muted small model-hint" data-model-hint>${modelHintHtml()}</span>
        </div>
      </div>
      ${state.user?.plan_id === "free" ? `<div class="banner">
        <strong>Você está na amostra do potencial (Free).</strong>
        Qualidade real dos modelos ativos do seletor (GPT-6.3 Astra é a
        base; Grok 4.7 e Claude Opus 5.6 quando a ativação for concluída)
        e da máquina, sem versão fraca — o
        limite é de quantidade: 5 mensagens de IA/dia (2 em modos
        avançados Pro/Ultra/Auto), 1 projeto, 20 MB, 5 imagens/dia,
        1 vídeo/dia, 3 vozes/dia, 2 transcrições/dia e 1 música/dia.
        Para produzir em volume, <a href="/planos">assine um plano</a>.
        </div>` : ""}
      <div class="shortcuts">
        <button class="shortcut" id="sc-chat" type="button">Nova conversa</button>
        <button class="shortcut" id="sc-project" type="button">Criar projeto</button>
        <button class="shortcut" id="sc-artifacts" type="button">Artefatos</button>
      </div>
      ${localStorage.getItem("pandora_onboarding_done") ? "" : `
      <section class="panel-box" id="onboarding" aria-label="Primeiros passos">
        <h3>Primeiros passos</h3>
        <ol class="muted small">
          <li>Descreva uma ideia no campo acima ou escolha um serviço.</li>
          <li>Veja o resultado no preview e baixe o ZIP/arquivo.</li>
          <li>Explore os Estúdios (imagem, vídeo, voz, 3D, Flow) e o
            atalho Ctrl+K.</li>
          <li>Confira seu plano e cotas em Planos; o Free é a amostra do
            potencial (qualidade real, limites de quantidade) e o plano
            pago só libera após o pagamento confirmado.</li>
        </ol>
        <button class="btn" id="onboarding-done" type="button">Entendi, ocultar</button>
      </section>`}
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
        <button class="service-card service-openhands" type="button" data-openhands>
          <span class="service-icon" aria-hidden="true">⬢</span>
          <span class="service-text">
            <strong>OpenHands</strong>
            <span>Sessões de programação com chat próprio: descreva, gere os arquivos, edite, veja o preview, baixe o ZIP e gere o executável (.exe/.apk).</span>
            <span class="service-steps">Sessão → Chat → Arquivos → Preview → ZIP → Executável</span>
          </span>
          <span class="service-cta">Abrir OpenHands →</span>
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
          <button class="service-card service-code" type="button" data-service="game3d">
            <span class="service-icon" aria-hidden="true">3D</span>
            <span class="service-text"><strong>Criar jogo 3D</strong>
            <span>Mundo 3D jogável no navegador, com teclado, mouse ou toque.
              Veja o preview e baixe o ZIP.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-automation">
            <span class="service-icon" aria-hidden="true">↻</span>
            <span class="service-text"><strong>Automação</strong>
            <span>Relatório automático de um documento, manual ou
              agendado (diário/semanal), com histórico.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-image">
            <span class="service-icon" aria-hidden="true">▣</span>
            <span class="service-text"><strong>Gerar imagem</strong>
            <span>Imagem PNG real (SDXL local), com fila e download.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-video">
            <span class="service-icon" aria-hidden="true">▶</span>
            <span class="service-text"><strong>Criar vídeo</strong>
            <span>Vídeo MP4 com slides, legendas e narração.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-voice">
            <span class="service-icon" aria-hidden="true">♪</span>
            <span class="service-text"><strong>Voz</strong>
            <span>Texto vira áudio WAV para baixar.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-design">
            <span class="service-icon" aria-hidden="true">✎</span>
            <span class="service-text"><strong>Canvas / Design</strong>
            <span>Editor visual, cartaz e exportação PNG.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-music">
            <span class="service-icon" aria-hidden="true">♫</span>
            <span class="service-text"><strong>Música</strong>
            <span>Faixa procedural em WAV, pronta para baixar.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-3d">
            <span class="service-icon" aria-hidden="true">⬡</span>
            <span class="service-text"><strong>Estúdio 3D</strong>
            <span>Cenas 3D editáveis, exportação GLTF/OBJ.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-research">
            <span class="service-icon" aria-hidden="true">⌕</span>
            <span class="service-text"><strong>Pesquisa</strong>
            <span>Relatório com fontes dos seus documentos.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-flow">
            <span class="service-icon" aria-hidden="true">⇶</span>
            <span class="service-text"><strong>Flow / Agentes</strong>
            <span>Fluxos multi-etapa executados pela Pandora.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-prompts">
            <span class="service-icon" aria-hidden="true">❝</span>
            <span class="service-text"><strong>Biblioteca de prompts</strong>
            <span>Prompts salvos para reusar no chat.</span></span>
          </button>
          <button class="service-card" type="button" data-studio="studio-office">
            <span class="service-icon" aria-hidden="true">▤</span>
            <span class="service-text"><strong>Exportar Office</strong>
            <span>DOCX, XLSX, PPTX, PDF e CSV.</span></span>
          </button>
        </div>
        <a class="btn btn-primary game3d-example-link" href="/assets/exemplo-jogo-3d/index.html"
           target="_blank" rel="noopener">▶ Jogar o exemplo 3D</a>
        <p class="muted small game3d-example-hint">Arena 3D jogável no navegador: colete os cristais e fuja dos drones.</p>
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

  const pendingFiles = [];
  const queueFiles = (files) => { pendingFiles.push(...files);
    $("#home-attach-note").textContent =
      pendingFiles.length + " anexo(s) a enviar"; };
  $("#home-attach")?.addEventListener("change", (e) => queueFiles([...e.target.files]));
  $("#home-camera")?.addEventListener("change", (e) => queueFiles([...e.target.files]));
  const send = async () => {
    const text = $("#home-composer").value.trim();
    if (!text && !pendingFiles.length) return;
    try {
      const { conversation } = await api("/api/v1/conversations", {
        method: "POST", body: JSON.stringify({ title: "Nova conversa",
          mode: state.chatMode, model: effectiveModelPayload() }) });
      await navigate("chat", { conversationId: conversation.id });
      for (const file of pendingFiles) await uploadAttachment(file);
      if (text) await sendChatMessage(text);
    } catch (e) { toast(e.message); }
  };
  $("#home-send").addEventListener("click", send);
  $("#home-composer").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  bindModeSelect("home-mode");
  bindModelSelect("home-model");
  loadModels();
  $("#onboarding-done")?.addEventListener("click", () => {
    localStorage.setItem("pandora_onboarding_done", "1");
    $("#onboarding")?.remove();
  });
  $("#sc-artifacts").addEventListener("click", () => navigate("artifacts"));
  $("#sc-chat").addEventListener("click", () => newConversation());
  $("#sc-project").addEventListener("click", () => newProjectModal());
  $("#empty-project")?.addEventListener("click", () => newProjectModal());
  document.querySelectorAll("[data-service]").forEach((b) =>
    b.addEventListener("click", () => {
      const id = b.dataset.service;
      if (id === "code") { navigate("code"); return; }
      serviceDescriptionModal(id);
    }));
  document.querySelector("[data-openhands]")?.addEventListener("click", () =>
    navigate("openhands"));
  document.querySelectorAll("[data-studio]").forEach((b) =>
    b.addEventListener("click", () =>
      navigate("studios", { studioSection: b.dataset.studio })));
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
           ["Jogo 3D", "Um jogo 3D jogável no navegador (corrida, plataforma 3D, arena/tiro ou exploração), com controles de teclado, mouse ou toque e pontuação."],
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
          ${(c.model || c.model_id) ? `<span class="badge model">${esc(modelLabel(c.model || c.model_id))}</span>` : ""}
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
  // Conversa com modelo registrado: o seletor acompanha (a escolha
  // continua persistida; se ele estiver pendente, o hint avisa e o
  // payload cai para a base até a ativação).
  const convModel = conversation.model || conversation.model_id
    || conversation.deployment;
  if (convModel && chatModelByValue(convModel)) setChatModel(convModel);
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
          ? `<span class="badge model">modelo ${esc(modelLabel(modelName))}</span>` : ""}</span>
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
        <textarea id="chat-input" placeholder="Escreva sua mensagem..." rows="2"
          maxlength="32000" aria-label="Sua mensagem"></textarea>
        <div class="composer-bar">
          <label class="btn btn-sm" id="attach-label" tabindex="0" role="button"
            aria-label="Anexar arquivo à conversa" style="cursor:pointer"
            title="Texto (txt, md, json, csv, log) entra no contexto; imagem, áudio e PDF ficam guardados na conversa. Também dá para arrastar o arquivo para cá ou colar (Ctrl+V).">📎 Anexar
            <input id="attach-input" type="file" multiple hidden
              accept=".txt,.md,.json,.csv,.log,.png,.jpg,.jpeg,.gif,.webp,.mp3,.wav,.ogg,.m4a,.pdf">
          </label>
          <label class="btn btn-sm" tabindex="0" role="button" title="Tirar foto">📷 Câmera
            <input id="camera-input" type="file" hidden accept="image/*" capture="environment"></label>
          <button id="chat-dictate" class="btn btn-sm" type="button"
            aria-pressed="false" title="Ditar por voz (reconhecimento do navegador)">🎙 Ditar</button>
          ${modelSelectHtml("chat-model")}
          ${modeSelectHtml("chat-mode")}
          <span class="muted small model-hint" data-model-hint>${modelHintHtml()}</span>
          <span class="chat-usage" id="chat-usage" title="Mensagens de IA usadas hoje / cota do seu plano"></span>
          <span class="chat-char-count" id="chat-char-count" aria-hidden="true"></span>
          <span class="muted small hide-mobile">Enter envia · Shift+Enter quebra linha</span>
          <span class="spacer"></span>
          <button id="chat-stop" class="btn btn-sm" type="button" hidden
            aria-label="Parar a geração da resposta">■ Parar</button>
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
  bindModelSelect("chat-model", () => {
    // Persiste o modelo na conversa; se o servidor ainda não aceita,
    // a escolha local vale e vai no payload de cada mensagem.
    paintChatBadges(null, effectiveChatModel().id);
    api(`${API}/conversations/${state.conversationId}`, {
      method: "PATCH",
      body: JSON.stringify({ model: effectiveModelPayload() }),
    }).catch(() => {});
  });
  loadModels();
  const submit = () => {
    const text = $("#chat-input").value.trim();
    if (!text) return;
    $("#chat-input").value = "";
    sendChatMessage(text);
  };
  $("#chat-send").addEventListener("click", submit);
  $("#chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
  });
  $("#camera-input")?.addEventListener("change", async (e) => {
    const file = e.target.files[0]; e.target.value = "";
    if (file) await uploadAttachment(file);
  });
  $("#attach-input").addEventListener("change", async (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    for (const file of files) await uploadAttachment(file);
  });
  // Anexar arrastando para a conversa ou colando (Ctrl+V) no campo.
  const wrap = $(".chat-wrap");
  wrap.addEventListener("dragover", (e) => {
    if (e.dataTransfer?.types?.includes("Files")) {
      e.preventDefault(); wrap.classList.add("drag-over");
    }
  });
  wrap.addEventListener("dragleave", () => wrap.classList.remove("drag-over"));
  wrap.addEventListener("drop", async (e) => {
    e.preventDefault(); wrap.classList.remove("drag-over");
    for (const file of [...(e.dataTransfer?.files || [])]) {
      await uploadAttachment(file);
    }
  });
  $("#chat-input").addEventListener("paste", async (e) => {
    const files = [...(e.clipboardData?.files || [])];
    if (!files.length) return;
    e.preventDefault();
    for (const file of files) await uploadAttachment(file);
  });
  $("#chat-input").addEventListener("input", (e) => {
    const n = e.target.value.length;
    const counter = $("#chat-char-count");
    if (counter) counter.textContent = n ? `${fmtNum(n)}/32.000` : "";
  });
  $("#chat-stop").addEventListener("click", () => state.chatAbort?.abort());
  bindDictation();
  paintLastAssistant();
  loadChatUsage();
  loadAttachments();
  $("#chat-input").focus();
}

/* Contador discreto de uso: mensagens de IA de hoje / cota do plano,
   direto do ledger (GET /usage). Silencioso se a rota falhar. */
async function loadChatUsage() {
  const el = $("#chat-usage");
  if (!el) return;
  try {
    const u = await api(`${API}/usage`);
    if (u.ai_daily_limit != null) {
      el.textContent = `${fmtNum(u.ai_messages_today ?? 0)}/${fmtNum(u.ai_daily_limit)} hoje`;
    }
  } catch { /* contador é discreto: sem ruído se falhar */ }
}

/* Ditado por voz via Web Speech API do navegador (pt-BR). Sem suporte
   ou sem permissão, aviso honesto — nunca finge que está ouvindo. */
function bindDictation() {
  const btn = $("#chat-dictate");
  const input = $("#chat-input");
  if (!btn || !input) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    btn.title = "Ditado não suportado neste navegador";
    btn.addEventListener("click", () =>
      toast("Ditado por voz não é suportado neste navegador. Use o teclado ou anexe um áudio."));
    return;
  }
  let recognition = null;
  btn.addEventListener("click", () => {
    if (recognition) { recognition.stop(); return; }
    const base = input.value ? input.value.replace(/\s*$/, " ") : "";
    recognition = new SR();
    recognition.lang = "pt-BR";
    recognition.interimResults = true;
    recognition.continuous = true;
    recognition.onresult = (e) => {
      let heard = "";
      for (const result of e.results) heard += result[0].transcript;
      input.value = base + heard;
      input.dispatchEvent(new Event("input"));
    };
    recognition.onerror = (e) => {
      if (e.error === "aborted") return; /* parada do próprio usuário */
      toast(e.error === "not-allowed" || e.error === "service-not-allowed"
        ? "Microfone bloqueado: permita o acesso ao microfone para ditar, ou use o Modo de voz."
        : e.error === "no-speech"
          ? "Não ouvi nada. Toque em Ditar e fale perto do microfone."
          : e.error === "audio-capture"
            ? "Nenhum microfone encontrado neste aparelho."
            : e.error === "network"
              ? "Ditado do navegador sem rede/serviço. Use o Modo de voz (transcrição no servidor)."
              : "Ditado interrompido (" + e.error + "). Tente de novo ou use o Modo de voz.");
    };
    recognition.onend = () => {
      recognition = null;
      btn.setAttribute("aria-pressed", "false");
      btn.textContent = "🎙 Ditar";
      input.focus();
    };
    try {
      recognition.start();
      btn.setAttribute("aria-pressed", "true");
      btn.textContent = "■ Parar ditado";
      toast("Ouvindo… fale e toque em Parar ditado ao terminar.");
    } catch {
      recognition = null;
      toast("Não foi possível iniciar o ditado neste navegador.");
    }
  });
}

/* Label com input[type=file] oculto não recebe foco: Enter/Espaço no
   label focável abre o seletor, igual a um botão. */
function bindFileLabel(label) {
  if (!label || label.dataset.fileLabelBound) return;
  label.dataset.fileLabelBound = "1";
  label.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault();
    label.querySelector('input[type="file"]')?.click();
  });
}
document.addEventListener("focusin", (e) => {
  const label = e.target.closest?.("label[tabindex]");
  if (label?.querySelector('input[type="file"]')) bindFileLabel(label);
});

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
      const lang = (parts[i + 1] || "").toLowerCase();
      const codeHtml = `<pre class="msg-code"><code>${esc(parts[i + 2].replace(/\n$/, ""))}</code></pre>`;
      /* Sandbox interno: bloco Python ganha botão Executar (isolado no
         servidor, cota do plano). Outras linguagens: sem botão, sem
         fingir execução. */
      html += ["python", "py", "python3"].includes(lang)
        ? `<div class="sandbox-code">${codeHtml}<div class="sandbox-bar"><button class="btn btn-sm sandbox-run" type="button">▶ Executar no sandbox</button><span class="muted small">isolado · sem rede · cota do plano</span></div><pre class="sandbox-out" hidden></pre></div>`
        : codeHtml;
    }
  }
  return html;
}
/* Sandbox interno: executa o bloco Python no servidor isolado e mostra
   a saída capturada logo abaixo do código. */
document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest?.(".sandbox-run");
  if (!btn || btn.disabled) return;
  const wrap = btn.closest(".sandbox-code");
  const code = wrap?.querySelector(".msg-code code")?.textContent || "";
  const out = wrap?.querySelector(".sandbox-out");
  if (!code.trim() || !out) return;
  btn.disabled = true;
  btn.textContent = "Executando…";
  out.hidden = false;
  out.textContent = "Executando no sandbox isolado…";
  try {
    const data = await api(`${API}/sandbox/run`, {
      method: "POST",
      signal: AbortSignal.timeout(75000),
      body: JSON.stringify({ code, language: "python" }),
    });
    const parts = [];
    if (data.stdout) parts.push(data.stdout.replace(/\n$/, ""));
    if (data.stderr) parts.push(data.stderr.replace(/\n$/, ""));
    if (data.stdout_truncated || data.stderr_truncated) {
      parts.push("[saída truncada pelo limite do sandbox]");
    }
    parts.push(`— ${data.message || data.status} (${data.duration_ms} ms · cota ${data.quota?.used_today}/${data.quota?.daily_limit} hoje)`);
    out.textContent = parts.join("\n");
  } catch (err) {
    out.textContent = err.status === 401
      ? "Entre na sua conta para executar código no sandbox."
      : "Não foi possível executar: " + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "▶ Executar no sandbox";
  }
});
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
/* Botões básicos de cada mensagem (David 2026-12-24): na resposta da
   IA gostei/não gostei, ouvir (TTS com cota), compartilhar, copiar e
   regenerar; na mensagem do usuário editar e copiar. Ícones SVG
   inline (currentColor) — funcionam no claro e no escuro. */
const MSG_ICONS = {
  like: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v12H4a1 1 0 0 1-1-1V11a1 1 0 0 1 1-1h3zm0 0 4.2-7.2c1.6 0 2.8 1.3 2.6 2.9L13 10h6.6a2 2 0 0 1 2 2.4l-1.2 7A2 2 0 0 1 18.4 21H7"/></svg>',
  dislike: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 14V2h3a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-3zm0 0-4.2 7.2c-1.6 0-2.8-1.3-2.6-2.9L11 14H4.4a2 2 0 0 1-2-2.4l1.2-7A2 2 0 0 1 5.6 3H17"/></svg>',
  listen: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H3v6h3l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.4 5.6a9 9 0 0 1 0 12.8"/></svg>',
  share: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/></svg>',
  copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  regenerate: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z"/></svg>',
};
function msgActionBtn(action, label, pressed) {
  return `<button type="button" class="msg-action-btn" data-msg-action="${action}"
    aria-label="${label}" title="${label}"${pressed !== undefined
      ? ` aria-pressed="${pressed ? "true" : "false"}"` : ""}>${MSG_ICONS[action]}</button>`;
}
function msgActionsHtml(m, guest) {
  if (m.role === "assistant") {
    if (guest || !m.id) {
      // Visitante/sem id salvo: copiar e compartilhar funcionam;
      // gostei/ouvir/regenerar exigem conta e mensagem persistida.
      return `<div class="msg-actions" role="group" aria-label="Ações da resposta">
        ${msgActionBtn("share", "Compartilhar resposta")}
        ${msgActionBtn("copy", "Copiar resposta")}</div>`;
    }
    return `<div class="msg-actions" role="group" aria-label="Ações da resposta">
      ${msgActionBtn("like", "Gostei desta resposta", m.feedback === "like")}
      ${msgActionBtn("dislike", "Não gostei desta resposta", m.feedback === "dislike")}
      ${msgActionBtn("listen", "Ouvir resposta", false)}
      ${msgActionBtn("share", "Compartilhar resposta")}
      ${msgActionBtn("copy", "Copiar resposta")}
      ${msgActionBtn("regenerate", "Regenerar resposta")}</div>`;
  }
  return `<div class="msg-actions" role="group" aria-label="Ações da mensagem">
    ${!guest && m.id ? msgActionBtn("edit", "Editar e reenviar") : ""}
    ${msgActionBtn("copy", "Copiar mensagem")}</div>`;
}
let msgKeySeq = 0;
function msgHtml(m, opts = {}) {
  const meta = [];
  if (m.mode) meta.push("modo " + modeLabel(m.mode));
  const model = m.model || m.model_id || m.deployment;
  if (model) {
    meta.push("modelo " + modelLabel(model));
    const provider = providerLabel(m.provider || m.model_provider)
      || chatModelByValue(model)?.provider;
    if (provider) meta.push(provider);
  }
  const tokens = firstNum(m, ["total_tokens", "tokens_total"]) ??
    (m.usage ? firstNum(m.usage, ["total_tokens", "tokens_total"]) : null);
  if (tokens !== null) meta.push(fmtNum(tokens) + " tokens");
  if (m.edited_at) meta.push("editada");
  const atts = listFrom(m, ["attachments"]);
  const key = opts.key || (m.id ? `m${m.id}` : `t${++msgKeySeq}`);
  state.msgText.set(key, String(m.content ?? ""));
  return `<div class="msg ${esc(m.role)}" data-msg-key="${esc(key)}"
      data-role="${esc(m.role)}"${m.id ? ` data-msg-id="${m.id}"` : ""}>
    <div class="msg-role">${m.role === "user" ? "Você" : "Pandora Astra"}</div>
    <div class="msg-body">${formatMsgContent(m.content)}</div>
    ${atts.length ? `<div class="msg-attachments">${atts.map((a) =>
      "📎 " + esc(attachmentName(a))).join("<br>")}</div>` : ""}
    ${meta.length ? `<div class="msg-meta">${esc(meta.join(" · "))}</div>` : ""}
    ${msgActionsHtml(m, opts.guest)}
  </div>`;
}
/* Regenerar só aparece na última resposta da IA (regra do backend). */
function paintLastAssistant() {
  const all = document.querySelectorAll("#messages .msg.assistant");
  all.forEach((el) => el.classList.remove("is-last-assistant"));
  all[all.length - 1]?.classList.add("is-last-assistant");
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
    if (el) {
      el.innerHTML = `<span class="badge model">modelo ${esc(modelLabel(model))}</span>`;
    }
    // O badge/meta mostram quem respondeu de verdade (inclusive
    // fallback); a escolha salva no seletor não é apagada por isso.
  }
}

/* Streaming compartilhado: enviar, regenerar e editar usam o mesmo
   caminho (bolha imediata, botão Parar com AbortController, ids reais
   no fim para os botões da resposta funcionarem sem recarregar). */
async function streamAssistant(url, body, opts = {}) {
  const box = $("#messages");
  if (!box || state.chatSending) return false;
  state.chatSending = true;
  box.querySelector(".empty")?.remove();
  const sendBtn = $("#chat-send");
  const stopBtn = $("#chat-stop");
  if (sendBtn) sendBtn.disabled = true;
  if (stopBtn) stopBtn.hidden = false;
  // Feedback imediato: bolha "Pensando…" antes do fetch, para a 1ª
  // mensagem nunca parecer morta enquanto o modelo raciocina (TTFT).
  const bubble = document.createElement("div");
  bubble.className = "msg assistant";
  bubble.dataset.role = "assistant";
  bubble.innerHTML = `<div class="msg-role">Pandora Astra</div><div class="msg-body stream-text" aria-live="polite">Pensando…</div><div class="msg-meta"></div>`;
  box.appendChild(bubble);
  scrollMessages();
  const textEl = bubble.querySelector(".stream-text");
  const metaEl = bubble.querySelector(".msg-meta");
  const controller = new AbortController();
  state.chatAbort = controller;
  let gotDelta = false, answer = "", completed = null, failed = null;
  try {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra" },
      method: "POST",
      credentials: "same-origin",
      signal: controller.signal,
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      let message = `Erro HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        message = data?.error?.message ||
          (typeof data?.detail === "string" ? data.detail : null) || message;
      } catch { /* ok */ }
      bubble.remove();
      toast(message);
      if (opts.onHttpError) opts.onHttpError(message);
      return false;
    }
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
        if (raw.includes("event: response.started") &&
            data.user_message_id && opts.userBubble) {
          opts.userBubble.dataset.msgId = data.user_message_id;
          const key = `m${data.user_message_id}`;
          state.msgText.set(key,
            state.msgText.get(opts.userBubble.dataset.msgKey) || "");
          opts.userBubble.dataset.msgKey = key;
          // Agora a mensagem tem id: ganha o botão editar.
          const actions = opts.userBubble.querySelector(".msg-actions");
          if (actions && !actions.querySelector('[data-msg-action="edit"]')) {
            actions.insertAdjacentHTML("afterbegin",
              msgActionBtn("edit", "Editar e reenviar"));
          }
        }
        const model = data.model || data.model_id || data.deployment;
        if (data.mode || model) {
          paintChatBadges(data.mode, model);
          const parts = [];
          if (data.mode) parts.push("modo " + modeLabel(data.mode));
          if (model) {
            parts.push("modelo " + modelLabel(model));
            const provider = providerLabel(data.provider
                || data.model_provider)
              || chatModelByValue(model)?.provider;
            if (provider) parts.push(provider);
            if (data.requested_model
                && chatModelByValue(data.requested_model)
                && chatModelByValue(data.requested_model).id
                  !== chatModelByValue(model)?.id) {
              parts.push("pedido " + modelLabel(data.requested_model)
                + " (fallback)");
            }
          }
          const tokens = firstNum(data, ["total_tokens", "tokens_total"]) ??
            (data.usage ? firstNum(data.usage, ["total_tokens", "tokens_total"]) : null);
          if (tokens !== null) parts.push(fmtNum(tokens) + " tokens");
          metaEl.textContent = parts.join(" · ");
        }
        if (raw.includes("event: response.sources")) {
          const notes = [
            ...(data.sources || []).map((s) => `Fonte lida: ${s.title} — ${s.final_url}`),
            ...(data.failures || []).map((f) => `Link não lido: ${f.url} (${f.message})`),
          ];
          if (notes.length && !bubble.querySelector(".msg-sources")) {
            metaEl.insertAdjacentHTML("beforebegin",
              `<div class="msg-sources">${notes.map((n) => esc(n)).join("<br>")}</div>`);
          }
        } else if (raw.includes("event: response.delta")) {
          if (!gotDelta) { gotDelta = true; textEl.textContent = ""; }
          answer += data.delta;
          textEl.textContent = answer;
          scrollMessages(false);
        } else if (raw.includes("event: response.completed")) {
          completed = data;
          if (data.content) answer = data.content;
        } else if (raw.includes("event: response.failed")) {
          failed = data.error || "A IA falhou ao responder.";
        }
      }
    }
    if (failed) {
      bubble.remove();
      toast(failed);
      if (opts.onHttpError) opts.onHttpError(failed);
      return false;
    }
    /* Fim do stream: formatação (código/tabelas) + botões da resposta. */
    if (textEl.isConnected) {
      textEl.innerHTML = formatMsgContent(answer);
      textEl.classList.remove("stream-text");
      const key = completed?.message_id ? `m${completed.message_id}`
        : `t${++msgKeySeq}`;
      bubble.dataset.msgKey = key;
      if (completed?.message_id) bubble.dataset.msgId = completed.message_id;
      state.msgText.set(key, answer);
      bubble.insertAdjacentHTML("beforeend", msgActionsHtml(
        { role: "assistant", id: completed?.message_id || null }, false));
      paintLastAssistant();
    }
    return true;
  } catch (err) {
    if (err.name === "AbortError") {
      // Parar geração: o servidor salva a resposta parcial; aqui ela
      // fica visível e a lista é ressincronizada para ganhar os ids.
      if (gotDelta && answer.trim()) {
        textEl.innerHTML = formatMsgContent(answer);
        metaEl.textContent = (metaEl.textContent ? metaEl.textContent + " · " : "")
          + "interrompido por você";
        toast("Geração interrompida. A resposta parcial foi salva.");
        setTimeout(() => refreshChatMessages(), 700);
      } else {
        bubble.remove();
        toast("Geração interrompida antes da resposta.");
      }
      return false;
    }
    bubble.remove();
    toast("Falha de conexão ao enviar: " + err.message);
    if (opts.onHttpError) opts.onHttpError(err.message);
    return false;
  } finally {
    state.chatSending = false;
    state.chatAbort = null;
    if (sendBtn) sendBtn.disabled = false;
    if (stopBtn) stopBtn.hidden = true;
    scrollMessages();
    loadAttachments(); // atualiza "a enviar" -> consumido
    loadChatUsage();
  }
}

/* Ressincroniza as mensagens com o servidor (ids/feedback reais). */
async function refreshChatMessages() {
  const box = $("#messages");
  if (!box || !state.conversationId) return;
  try {
    const data = await api(`${API}/conversations/${state.conversationId}`);
    const messages = listFrom(data, ["messages", "items"]);
    box.innerHTML = messages.map((m) => msgHtml(m)).join("") ||
      `<div class="empty">Envie a primeira mensagem para começar.</div>`;
    paintLastAssistant();
    scrollMessages();
  } catch { /* mantém o que está na tela */ }
}

async function sendChatMessage(text) {
  const box = $("#messages");
  if (!box || state.chatSending) return;
  const sentAttachments = state.unsentAttachments;
  state.unsentAttachments = [];
  box.querySelector(".empty")?.remove();
  box.insertAdjacentHTML("beforeend", msgHtml({
    role: "user", content: text, mode: state.chatMode,
    model: effectiveChatModel().id,
    attachments: sentAttachments,
  }));
  const userBubble = box.lastElementChild;
  scrollMessages();
  // Rota real existente de envio (streaming SSE); o modo vai no corpo.
  // Os anexos já estão ligados à conversa pelo POST de anexos.
  await streamAssistant(
    `${API}/chat/conversations/${state.conversationId}/stream`,
    { content: text, mode: state.chatMode, model: effectiveModelPayload() },
    { userBubble });
}

/* ---------- Ações de cada mensagem ---------- */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { /* ok */ }
    ta.remove();
    return ok;
  }
}
async function shareText(text) {
  const shareData = { title: "Pandora Astra", text, url: location.href };
  if (navigator.share) {
    try { await navigator.share(shareData); return; }
    catch (err) { if (err.name === "AbortError") return; }
  }
  const ok = await copyText(`${text}\n\n— Pandora Astra\n${location.href}`);
  toast(ok ? "Resposta copiada para compartilhar."
           : "Não foi possível compartilhar neste navegador.");
}

/* Ouvir resposta: rota TTS existente (cota media_tts do plano, ledger
   no backend). Markdown é limpo para a leitura; teto de 2.000
   caracteres da rota é avisado, nunca cortado em silêncio. */
let ttsAudio = null, ttsBtn = null;
function stopTts() {
  if (ttsAudio) { ttsAudio.pause(); URL.revokeObjectURL(ttsAudio.src); }
  ttsAudio = null;
  if (ttsBtn) {
    ttsBtn.setAttribute("aria-pressed", "false");
    ttsBtn.setAttribute("aria-label", "Ouvir resposta");
    ttsBtn.title = "Ouvir resposta";
  }
  ttsBtn = null;
}
async function listenToMessage(btn, text) {
  if (ttsBtn === btn) { stopTts(); return; }
  stopTts();
  const clean = text
    .replace(/```[\s\S]*?```/g, " (trecho de código omitido) ")
    .replace(/[#>*_`|]/g, " ").replace(/\s+/g, " ").trim();
  if (!clean) { toast("Nada para ouvir nesta resposta."); return; }
  const truncated = clean.length > 2000;
  btn.disabled = true;
  try {
    const resp = await fetch(`${API}/media/tts`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({ text: clean.slice(0, 2000), lang: "pt-BR", direct: false }),
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => null);
      throw new Error(data?.error?.message ||
        (typeof data?.detail === "string" ? data.detail : null) ||
        `Erro HTTP ${resp.status}`);
    }
    const url = URL.createObjectURL(await resp.blob());
    ttsAudio = new Audio(url);
    ttsBtn = btn;
    btn.setAttribute("aria-pressed", "true");
    btn.setAttribute("aria-label", "Parar de ouvir");
    btn.title = "Parar de ouvir";
    ttsAudio.onended = stopTts;
    await ttsAudio.play();
    if (truncated) toast("Resposta longa: ouvindo os primeiros 2.000 caracteres.");
  } catch (err) {
    stopTts();
    toast("Não foi possível ouvir: " + err.message);
  } finally {
    btn.disabled = false;
  }
}

async function setFeedback(bubble, btn, rating) {
  const messageId = bubble.dataset.msgId;
  const likeBtn = bubble.querySelector('[data-msg-action="like"]');
  const dislikeBtn = bubble.querySelector('[data-msg-action="dislike"]');
  const current = likeBtn?.getAttribute("aria-pressed") === "true" ? "like"
    : dislikeBtn?.getAttribute("aria-pressed") === "true" ? "dislike" : null;
  const next = current === rating ? null : rating;
  const paint = (value) => {
    likeBtn?.setAttribute("aria-pressed", value === "like" ? "true" : "false");
    dislikeBtn?.setAttribute("aria-pressed", value === "dislike" ? "true" : "false");
  };
  paint(next); // otimista; reverte se o servidor recusar
  try {
    await api(
      `${API}/conversations/${state.conversationId}/messages/${messageId}/feedback`,
      { method: "POST", body: JSON.stringify({ rating: next }) });
    toast(next === "like" ? "Obrigado pelo retorno!"
      : next === "dislike" ? "Registrado. Vamos melhorar."
      : "Voto removido.");
    if (next === "dislike") {
      openModal("O que pode melhorar? (opcional)", `
        <label class="field">Motivo
          <textarea name="reason" rows="3" maxlength="500"
            placeholder="Ex.: resposta incompleta, tom, erro de fato…"></textarea>
        </label>`, async (form) => {
        const reason = String(form.get("reason") || "").trim();
        if (reason) {
          await api(
            `${API}/conversations/${state.conversationId}/messages/${messageId}/feedback`,
            { method: "POST",
              body: JSON.stringify({ rating: "dislike", reason }) });
          toast("Motivo registrado. Obrigado!");
        }
      }, "Enviar motivo");
    }
  } catch (err) {
    paint(current);
    toast(err.message);
  }
}

async function regenerateMessage(bubble) {
  const messageId = bubble.dataset.msgId;
  if (!messageId || state.chatSending) return;
  bubble.remove();
  const ok = await streamAssistant(
    `${API}/chat/conversations/${state.conversationId}/messages/${messageId}/regenerate/stream`,
    { mode: state.chatMode, model: effectiveModelPayload() },
    { onHttpError: () => refreshChatMessages() });
  if (!ok) refreshChatMessages();
}

function editMessage(bubble) {
  const messageId = bubble.dataset.msgId;
  if (!messageId || state.chatSending) return;
  if (bubble.querySelector(".msg-edit")) return;
  const body = bubble.querySelector(".msg-body");
  const actions = bubble.querySelector(".msg-actions");
  const original = state.msgText.get(bubble.dataset.msgKey) || "";
  const editor = document.createElement("div");
  editor.className = "msg-edit";
  editor.innerHTML = `
    <textarea maxlength="32000" aria-label="Editar sua mensagem"></textarea>
    <div class="msg-edit-actions">
      <button type="button" class="btn btn-sm" data-edit-cancel>Cancelar</button>
      <button type="button" class="btn btn-sm btn-primary" data-edit-save>Salvar e reenviar</button>
    </div>`;
  const textarea = editor.querySelector("textarea");
  textarea.value = original;
  body.hidden = true;
  if (actions) actions.hidden = true;
  bubble.appendChild(editor);
  textarea.focus();
  textarea.setSelectionRange(textarea.value.length, textarea.value.length);
  const close = () => {
    editor.remove();
    body.hidden = false;
    if (actions) actions.hidden = false;
  };
  editor.querySelector("[data-edit-cancel]").addEventListener("click", close);
  editor.querySelector("[data-edit-save]").addEventListener("click", async () => {
    const text = textarea.value.trim();
    if (!text) { toast("A mensagem não pode ficar vazia."); return; }
    const following = [];
    let node = bubble.nextElementSibling;
    while (node) { following.push(node); node = node.nextElementSibling; }
    if (following.length && !confirm(
        "Editar esta mensagem remove as mensagens seguintes desta conversa "
        + "e gera uma nova resposta (consome 1 mensagem da cota). Continuar?")) {
      return;
    }
    close();
    following.forEach((el) => el.remove());
    body.innerHTML = formatMsgContent(text);
    state.msgText.set(bubble.dataset.msgKey, text);
    const ok = await streamAssistant(
      `${API}/chat/conversations/${state.conversationId}/messages/${messageId}/edit/stream`,
      { content: text, mode: state.chatMode, model: effectiveModelPayload() },
      { onHttpError: () => refreshChatMessages() });
    if (!ok) refreshChatMessages();
    else refreshChatMessages(); // marca "editada" e ids reais
  });
}

/* Delegação única dos botões de mensagem (chat e visitante). */
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-msg-action]");
  if (!btn || btn.disabled) return;
  const bubble = btn.closest(".msg");
  if (!bubble) return;
  const text = state.msgText.get(bubble.dataset.msgKey) || "";
  const action = btn.dataset.msgAction;
  if (action === "copy") {
    copyText(text).then((ok) =>
      toast(ok ? "Copiado." : "Não foi possível copiar neste navegador."));
  } else if (action === "share") {
    shareText(text);
  } else if (action === "like" || action === "dislike") {
    setFeedback(bubble, btn, action);
  } else if (action === "listen") {
    listenToMessage(btn, text);
  } else if (action === "regenerate") {
    regenerateMessage(bubble);
  } else if (action === "edit") {
    editMessage(bubble);
  }
});

/* ---------- Artefatos ---------- */
const ARTIFACT_TYPES = [
  { id: "document", label: "Documento" }, { id: "text", label: "Texto" },
  { id: "markdown", label: "Markdown" }, { id: "code", label: "Código" },
  { id: "html", label: "HTML" }, { id: "data", label: "Dados (JSON)" },
  { id: "image", label: "Imagem" }, { id: "audio", label: "Áudio" },
  { id: "video", label: "Vídeo" }, { id: "music", label: "Música" },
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
        <a class="btn btn-sm" href="${API}/office/artifacts/${a.id}/export?format=docx" title="Exportar para Word">DOCX</a>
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
        <select id="office-format" aria-label="Formato Office">
          <option value="docx">DOCX</option><option value="xlsx">XLSX</option>
          <option value="pptx">PPTX</option><option value="pdf">PDF</option>
          <option value="csv">CSV</option></select>
        <a class="btn btn-sm" id="office-export-link"
           href="${API}/office/artifacts/${artifact.id}/export?format=docx">Exportar Office</a>
        <button class="btn btn-danger btn-sm" id="del-artifact" type="button">Excluir</button>
      </span>
    </div>
    ${["audio","music"].includes(artifactType(artifact))
      ? `<audio controls src="${API}/media/download/${artifact.id}?inline=1" style="width:100%"></audio>`
      : artifactType(artifact)==="video"
      ? `<video controls src="${API}/media/download/${artifact.id}?inline=1" style="max-width:100%"></video>`
      : artifactType(artifact)==="image"
      ? `<img src="${API}/media/download/${artifact.id}?inline=1" alt="${esc(artifactName(artifact))}" style="max-width:100%">` : ""}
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
  $("#office-format")?.addEventListener("change", (e) => {
    $("#office-export-link").href =
      `${API}/office/artifacts/${artifact.id}/export?format=${e.target.value}`;
  });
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
  if (!files.some((f) => f.id === state.fileId))
    state.fileId = (files.find((f) => /(^|\/)index\.html?$/i.test(f.path))
      || files[0])?.id ?? null;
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
          <div class="file-row">
            <button class="file-item ${f.id === state.fileId ? "active" : ""}"
              data-file="${f.id}" type="button">
              <span class="grow" style="flex:1;overflow:hidden;text-overflow:ellipsis">${esc(f.path)}</span>
              <span class="muted small">${fmtBytes(f.size_bytes)}</span>
            </button>
            <a class="btn btn-sm" title="Baixar ${esc(f.path)}"
               href="${API}/projects/${project.id}/files/${f.id}/download">⬇</a>
          </div>`).join("")
          : `<div class="muted small" style="padding:8px 10px">Nenhum arquivo ainda.</div>`}
        <button class="btn" id="new-file" type="button" style="margin-top:8px">+ Novo arquivo</button>
        <label class="btn" id="upload-label" tabindex="0" role="button"
          aria-label="Enviar arquivo para o projeto"
          style="text-align:center;cursor:pointer">Enviar arquivo
          <input id="upload-input" type="file" hidden>
        </label>
      </div>
      <div class="editor" id="editor-box">
        <div class="empty" style="border:none">Selecione ou crie um arquivo para editar.</div>
      </div>
    </div>
    <section class="panel-box" id="executable-panel"
             aria-label="Gerar executável do projeto">
      <h3>Gerar executável</h3>
      ${stateBoxHtml("loading", "Consultando plataformas…")}
    </section>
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
  loadExecutablePanel(project.id);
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
      headers: { "X-Requested-With": "PandoraAstra" },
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
          <span class="muted small" id="preview-note">Jogo/site rodando isolado, com CSS e JS do projeto</span>
          <span class="spacer" style="flex:1"></span>
          <button class="btn btn-sm" id="preview-refresh" type="button">Atualizar</button>
          <a class="btn btn-sm" id="preview-open" href="#" target="_blank" rel="noopener">Abrir em nova aba</a>
          <button class="btn btn-sm" id="preview-full" type="button">Tela cheia</button>
          <button class="btn btn-sm" id="preview-close" type="button">Fechar</button></div>
        <iframe id="preview-frame" title="Preview do projeto" allowfullscreen
          allow="fullscreen; gamepad; pointer-lock; autoplay"
          sandbox="allow-scripts allow-forms allow-modals allow-pointer-lock allow-downloads"></iframe>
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
      /* Preview NUNCA via srcdoc: no srcdoc os relativos (styles.css,
         game3d.js, assets/capa.png) resolviam para a raiz da plataforma
         (CSS errado, JS/capa 404) e a CSP da página bloqueava script
         inline/importmap — jogo sem estilo e sem abrir (Voo Turbo).
         A rota /preview/ serve o projeto isolado e redireciona para a
         URL com token que os sub-recursos herdam. */
      const previewUrl = () =>
        `/api/v1/projects/${projectId}/preview/` +
        file.path.split("/").map(encodeURIComponent).join("/");
      const showPreview = () => {
        previewBox.hidden = false;
        const dirty = textarea.value !== (file.content || "");
        $("#preview-note").textContent = dirty
          ? "Há alterações não salvas: o preview mostra a versão salva. Salve e clique em Atualizar."
          : "Jogo/site rodando isolado, com CSS e JS do projeto";
        const url = previewUrl() + "?t=" + Date.now();
        $("#preview-open").href = previewUrl();
        $("#preview-frame").src = url;
        previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      };
      $("#preview-file")?.addEventListener("click", showPreview);
      if (/(^|\/)index\.html?$/i.test(file.path)) showPreview();
      $("#preview-refresh").addEventListener("click", showPreview);
      $("#preview-full").addEventListener("click", () =>
        $("#preview-frame").requestFullscreen?.().catch(() => {}));
      $("#preview-close").addEventListener("click", () => {
        previewBox.hidden = true;
        $("#preview-frame").removeAttribute("src");
      });
    }
    $("#save-file").addEventListener("click", async () => {
      try {
        await api(`/api/v1/projects/${projectId}/files`, {
          method: "PUT",
          body: JSON.stringify({ path: file.path, content: textarea.value }),
        });
        file.content = textarea.value;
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
function ledgerModel(entry) {
  let meta = entry.metadata;
  if (typeof meta === "string") { try { meta = JSON.parse(meta); } catch { return null; } }
  if (!meta || typeof meta !== "object") return null;
  const model = meta.model || meta.model_id || meta.usage?.model;
  return model ? modelLabel(model) : null;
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
    <p class="muted small">${esc(u.tokens?.cost_note || "Custo monetário: não estimado sem preço interno informado pela API para cada modelo; tokens são reais e qualquer conversão para dinheiro sem essa base seria apenas estimativa.")}</p>
    <h2 class="section-title">Histórico de uso (ledger)</h2>
    ${u.ledger.length ? `<div class="list">${u.ledger.map((l) => `
      <div class="row-item"><span class="grow"><strong>${esc(l.kind)}</strong>
        <span class="muted small"> · quantidade ${l.quantity}</span>
        ${ledgerTokens(l) !== null
          ? `<span class="muted small"> · ${fmtNum(ledgerTokens(l))} tokens</span>` : ""}
        ${ledgerModel(l)
          ? `<span class="muted small"> · modelo ${esc(ledgerModel(l))}</span>` : ""}</span>
        <span class="muted small">${fmtDate(l.created_at)}</span></div>`).join("")}</div>`
      : `<div class="empty">Nenhum consumo registrado ainda.</div>`}`;
}

/* ---------- Planos ---------- */
async function renderPlans() {
  let apiPlans = [], billing = {};
  try {
    const data = await api(`/api/v1/plans?lang=${uiLang()}`);
    apiPlans = data.plans || []; billing = data.billing || {};
    applyModelCatalog(data);
  } catch { /* catálogo aprovado sustenta a página mesmo sem a API */ }
  await loadModels();
  const modelsLine = CHAT_MODELS.map((m) => modelIsAvailable(m.id)
    ? `${m.label} (ativo)` : `${m.label} (${modelStatusText(m.id)})`)
    .join(" · ");
  const currentId = state.user?.plan_id;
  const plans = PLAN_CATALOG.map((cat) => {
    const fromApi = apiPlans.find((p) => p.id === cat.id) || {};
    return { ...cat, ...fromApi,
      name: cat.name,
      price_brl_cents: fromApi.price_brl_cents || cat.price_brl_cents,
      price_usd_cents: fromApi.price_usd_cents ?? cat.price_usd_cents,
      is_current: fromApi.is_current ?? (cat.id === currentId) };
  });
  const quotaRows = [
    ["Mensagens de IA por dia", (p) => fmtNum(p.daily_ai_messages)],
    ["Projetos", (p) => "Até " + fmtNum(p.max_projects)],
    ["Armazenamento", (p) => fmtBytes(p.storage_bytes)],
    ["Qualidade (modelos ativos + máquina)", () => "A mesma em todos"],
    ["Modelos no chat (estado real no seletor)", () => modelsLine],
    ["Modos avançados Pro/Ultra/Auto por dia",
      (p) => fmtNum(p.sample_policy?.advanced_mode_daily_limit)],
    ["Imagens por dia",
      (p) => fmtNum(p.sample_policy?.media_daily_limits?.image_generation)],
    ["Vídeos por dia",
      (p) => fmtNum(p.sample_policy?.media_daily_limits?.media_video)],
    ["Vozes / transcrições / músicas por dia", (p) => {
      const m = p.sample_policy?.media_daily_limits || {};
      return `${fmtNum(m.media_tts)} / ${fmtNum(m.media_transcribe)} / ${fmtNum(m.music_generate)}`;
    }],
    ["Programação, sites, documentos, jogos 2D e 3D e automações", () => "✓"],
    ["Editor com preview e download em ZIP", () => "✓"],
  ];
  const en = uiLang() === "en";
  $("#content").innerHTML = `
    ${state.user ? "" : `<p class="row-actions plans-public-nav">
      <a class="btn btn-ghost" href="${localizedPath("/")}">${en ? "← Back" : "← Voltar"}</a>
      <span class="spacer"></span>
      <a class="btn" href="${localizedPath("/entrar")}">${en ? "Sign in" : "Entrar"}</a>
      <a class="btn btn-primary" href="${localizedPath("/cadastro")}">${en ? "Create free account" : "Criar conta grátis"}</a>
    </p>`}
    <div class="plans-hero">
      <h2>Planos</h2>
      <p class="muted">${en
        ? "Choose your Pandora Astra power. Prices in US dollars, per month, no lock-in. Pay securely by card with Stripe.<br>"
        : `Escolha a potência da sua Pandora Astra. Preços em reais,
        por mês, sem fidelidade. Pague com Pix, boleto ou cartão.<br>`}
        <strong>Qualidade igual em todos os planos</strong> — mesmos
        modelos ativos do seletor, mesma máquina, mesmos motores.
        GPT-6.3 Astra é a base; Grok 4.7 e Claude Opus 5.6 entram quando
        a ativação for concluída (estado real no seletor do chat, sem
        promessa de data). O Free é a amostra do potencial:
        você prova a qualidade real com limites justos de quantidade;
        os planos pagos liberam volume.</p>
      <p class="muted small">Modelos agora: ${esc(modelsLine)}.
        Visitante e Free provam a mesma qualidade dos modelos ativos;
        o que muda entre planos é a quantidade.</p>
    </div>
    <div class="plans-grid">
      ${plans.map((p) => `
      <article class="stat-card plan-card ${p.featured ? "featured" : ""}
          ${p.is_current ? "current" : ""}">
        ${p.featured ? `<span class="plan-flag">Mais popular</span>` : ""}
        <h3>${esc(p.name)} ${p.is_current ? '<span class="badge completed">seu plano</span>' : ""}</h3>
        <p class="muted small plan-tagline">${esc(p.tagline || "")}</p>
        <div class="plan-price">${fmtPlanPrice(p)}<span>/mês</span></div>
        <ul>
          <li><strong>${fmtNum(p.daily_ai_messages)}</strong> mensagens de IA por dia</li>
          <li>Até <strong>${fmtNum(p.max_projects)}</strong> projetos</li>
          <li><strong>${fmtBytes(p.storage_bytes)}</strong> de armazenamento</li>
          <li>Programação, sites, documentos, jogos 2D e 3D e automações</li>
          <li>Qualidade real dos modelos ativos, sem versão fraca; limite é de quantidade</li>
          ${p.id === "free" ? `<li>Amostra: 2 modos avançados/dia,
            5 imagens/dia, 1 vídeo/dia, 1 música/dia</li>` : ""}
        </ul>
        <button class="btn ${p.is_current || p.id === "free" ? "" : "btn-primary"} btn-block" type="button"
          data-checkout="${p.id}" ${p.is_current || p.id === "free" ? "disabled" : ""}>
          ${p.is_current ? "Plano atual" : p.id === "free" ? "Incluído no cadastro" : "Assinar " + esc(p.name)}</button>
      </article>`).join("")}
    </div>
    <h3 class="section-title">Comparar cotas</h3>
    <div class="msg-table-wrap plans-compare-wrap">
      <table class="msg-table plans-compare">
        <thead><tr><th>Recurso</th>${plans.map((p) =>
          `<th class="${p.featured ? "featured-col" : ""}">${esc(p.name)}<br>
           <span class="muted small">${fmtPlanPrice(p)}/mês</span></th>`).join("")}
        </tr></thead>
        <tbody>${quotaRows.map(([label, value]) => `<tr><td>${esc(label)}</td>${
          plans.map((p) => `<td class="${p.featured ? "featured-col" : ""}">${esc(value(p))}</td>`).join("")
        }</tr>`).join("")}
        <tr><td></td>${plans.map((p) => `<td class="${p.featured ? "featured-col" : ""}">
          <button class="btn btn-sm ${p.is_current || p.id === "free" ? "" : "btn-primary"}" type="button"
            data-checkout="${p.id}" ${p.is_current || p.id === "free" ? "disabled" : ""}>
            ${p.is_current ? "Atual" : p.id === "free" ? "Grátis" : "Assinar"}</button></td>`).join("")}</tr>
        </tbody>
      </table>
    </div>
    <p class="muted small plans-note">${en
      ? "Payment is processed securely by Stripe (card). Your subscription is only activated after the provider confirms payment."
      : `Pagamento processado com segurança pelo
      Mercado Pago (Pix, boleto e cartão) ou Stripe (cartão). A assinatura só é
      ativada após a confirmação do pagamento pelo provedor.`}<br>
      Dúvidas ou cancelamento: <a href="mailto:usaesuporte@gmail.com">usaesuporte@gmail.com</a> ·
      <a href="${localizedPath("/termos")}">Termos de Uso</a> · <a href="${localizedPath("/privacidade")}">Privacidade</a></p>`;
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
  await loadModels();
  applyModelCatalog(status);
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
        <button class="btn btn-primary" id="settings-profile" type="button">Abrir meu perfil</button>
        <button class="btn" id="settings-theme" type="button">Alternar tema claro/escuro</button>
      </div>
      <div class="stat-card">
        <h3>Modelos de IA do chat</h3>
        <p class="muted small">${CHAT_MODELS.map((m) =>
          `${esc(m.label)} (${esc(m.provider)}): <strong>${esc(modelStatusText(m.id))}</strong>`
          + `${modelAvailability(m.id).region
            ? ` · região ${esc(modelAvailability(m.id).region)}` : ""}`)
          .join("<br>")}<br>
          Modelo pendente aparece no seletor desabilitado, sem promessa
          de disponibilidade, até a ativação ser confirmada pela API.</p>
        <h3>Provedor base (Azure OpenAI)</h3>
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
        <h3>Ajuda e suporte</h3>
        <p class="muted small">Fale com a gente: <a href="mailto:usaesuporte@gmail.com">usaesuporte@gmail.com</a><br>
          <button class="btn btn-sm" data-feedback type="button">Reclamações e Sugestões</button><br>
          <a href="/termos">Termos de Uso</a> · <a href="/privacidade">Política de Privacidade</a></p>
        ${state.user.role === "OWNER" ? `<button class="btn btn-primary" id="settings-admin" type="button">Abrir Painel Admin</button>` : ""}
      </div>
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
  $("#settings-profile")?.addEventListener("click", () => navigate("profile"));
  $("#settings-theme").addEventListener("click", () => $("#theme-toggle").click());
  $("#settings-admin")?.addEventListener("click", () => navigate("admin"));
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

/* ---------- Suporte, Termos, Privacidade e Painel Admin ---------- */
const SUPPORT_EMAIL = "usaesuporte@gmail.com";
const supportLink = `<a href="mailto:${SUPPORT_EMAIL}">${SUPPORT_EMAIL}</a>`;

function legalHtml(kind) {
  const support = `<a href="mailto:${SUPPORT_EMAIL}">${SUPPORT_EMAIL}</a>`;
  if (kind === "privacidade") return `
    <p><a href="/">← Voltar</a></p>
    <h1>Política de Privacidade</h1>
    <p class="muted">Pandora Astra · Vigência: 24 de dezembro de 2026 · Contato: ${support}</p>
    <h2>1. Quem trata seus dados</h2>
    <p>O Pandora Astra foi criado por David Ferreira Magalhães e é operado por David Ferreira Magalhães, que atua como controlador dos dados pessoais tratados na plataforma para as finalidades desta política. O canal oficial para privacidade, suporte e exercício de direitos é ${support}.</p>
    <h2>2. Dados que coletamos</h2>
    <ul><li><strong>Cadastro:</strong> nome, e-mail, senha protegida por hash, plano, aceite dos termos e data de criação.</li>
    <li><strong>Uso:</strong> conversas, prompts, projetos, arquivos, anexos, artefatos, memórias que você salvar, jobs, registros de consumo/cotas/tokens e o modelo de IA escolhido e o que efetivamente respondeu (com provedor), para operar o seletor de modelos, aplicar cotas e auditar custos internos.</li>
    <li><strong>Pagamento:</strong> plano, provedor (Mercado Pago ou Stripe), status da assinatura e identificadores da transação. Não armazenamos número completo de cartão; o pagamento ocorre no ambiente do provedor.</li>
    <li><strong>Técnicos e segurança:</strong> sessões, registros de acesso e eventos necessários para operar, prevenir abuso e investigar falhas.</li>
    <li><strong>Modo visitante:</strong> mensagens do teste sem cadastro, cookie de sessão temporária e hashes de IP/dispositivo usados só para aplicar o limite de mensagens e prevenir abuso; contador de visitas agregado (página, dia e tipo humano/bot/desconhecido) com hash de salt rotativo diário, sem guardar IP nem navegador em texto puro; ao cadastrar ou entrar, a conversa pode migrar para a sua conta.</li></ul>
    <h2>3. Para que usamos</h2>
    <p>Para criar e proteger sua conta, entregar os serviços de IA e criação, aplicar cotas do plano, processar assinaturas, prestar suporte, prevenir fraude/abuso, cumprir obrigações legais e melhorar a plataforma com métricas agregadas.</p>
    <h2>4. Bases legais (LGPD)</h2>
    <p>Tratamos dados principalmente para executar o contrato com você, cumprir obrigação legal/regulatória, exercer direitos em processos e, quando aplicável, por legítimo interesse em segurança e melhoria do serviço, sempre com proporcionalidade. Quando o consentimento for a base, você pode revogá-lo pelo suporte, sem afetar tratamentos anteriores lícitos.</p>
    <h2>5. Compartilhamento e subprocessadores</h2>
    <p>Compartilhamos apenas o necessário com subprocessadores que viabilizam o serviço:</p>
    <ul>
    <li><strong>Microsoft Azure</strong> — infraestrutura em nuvem e serviço dos modelos do chat (Azure OpenAI/Azure AI Foundry): modelo base GPT-6.3 Astra e, quando ativos, Grok 4.7 e Claude Opus 5.6 servidos pela Azure.</li>
    <li><strong>xAI</strong> — criadora do modelo Grok 4.7; envolvida apenas quando esse modelo estiver ativo na plataforma e for selecionado, nos termos do serviço Azure que o disponibiliza.</li>
    <li><strong>Anthropic</strong> — criadora do modelo Claude Opus 5.6; envolvida apenas quando esse modelo estiver ativo na plataforma e for selecionado, nos termos do serviço Azure que o disponibiliza.</li>
    <li><strong>Mercado Pago e Stripe</strong> — processamento de pagamentos e assinaturas.</li>
    <li><strong>Provedor de e-mail transacional</strong> — envio de mensagens da conta e de suporte.</li>
    </ul>
    <p>Em regra, seu prompt é enviado apenas ao serviço do modelo ativo selecionado; ferramentas de direção e geração podem usar o modelo base, e a resposta indica o modelo que respondeu quando a plataforma fornece essa informação. Modelo marcado no seletor como "ativação pendente" ou "indisponível" não recebe seus prompts enquanto não estiver ativo. Prompts, arquivos e contexto necessário podem ser processados por esses subprocessadores para gerar a resposta solicitada, prevenir abuso e cumprir obrigações legais, conforme os contratos e políticas de cada provedor.</p>
    <p><strong>Regiões e transferência internacional:</strong> o processamento pode ocorrer fora do Brasil, na região Azure do recurso configurado para cada modelo. Quando a plataforma souber a região, ela pode ser exibida no seletor ou no painel administrativo; não prometemos uma região específica além da exibida. A transferência internacional observa as hipóteses da LGPD (art. 33), como execução do contrato com você e garantias contratuais dos provedores. Não vendemos dados pessoais.</p>
    <h2>6. Seus direitos</h2>
    <p>Nos termos da LGPD (art. 18), você pode pedir gratuitamente confirmação do tratamento, acesso, correção, anonimização, bloqueio ou eliminação de dados desnecessários, excessivos ou em desconformidade, portabilidade quando aplicável, eliminação de dados tratados com consentimento, informação sobre compartilhamentos e sobre não consentir, revogação do consentimento, oposição e revisão de decisões unicamente automatizadas que afetem seus interesses, além de peticionar à ANPD e a órgãos de defesa do consumidor. Envie o pedido para ${support} ou pelo canal Reclamações e Sugestões; confirmação/acesso em formato simplificado é imediato ou, em declaração completa, em até 15 dias. Podemos pedir confirmação de identidade para proteger sua conta.</p>
    <h2>7. Retenção e exclusão</h2>
    <p>Mantemos dados enquanto sua conta estiver ativa e pelo prazo necessário a obrigações legais, fiscais, de segurança e defesa de direitos. Registros de acesso a aplicações podem ser guardados sob sigilo por 6 meses quando exigido pelo Marco Civil da Internet. Mensagens de reclamações/sugestões são mantidas pelo tempo necessário ao atendimento e à defesa de direitos. Você pode excluir projetos, arquivos, conversas e memórias na plataforma e solicitar exclusão da conta pelo suporte, observadas retenções obrigatórias. Não envie dados sensíveis ou de terceiros em prompts, arquivos ou mensagens sem necessidade e base legal.</p>
    <h2>8. Segurança</h2>
    <p>Usamos senhas com hash forte, sessões protegidas, controle de acesso por usuário, registros administrativos e HTTPS. Nenhum sistema é absolutamente invulnerável; em incidente relevante, adotaremos as medidas e comunicações exigidas pela LGPD.</p>
    <h2>9. Crianças e adolescentes</h2>
    <p>O serviço é destinado a pessoas capazes de contratar. O tratamento de dados de crianças e adolescentes, quando houver, observará o melhor interesse e as exigências da LGPD e do Estatuto da Criança e do Adolescente.</p>
    <h2>10. Cookies e armazenamento local</h2>
    <p>Usamos cookie de sessão para manter você conectado e armazenamento local para preferências como tema, modo de chat e modelo de IA escolhido no seletor. Não usamos esses recursos para vender publicidade comportamental.</p>
    <h2>11. Alterações</h2>
    <p>Podemos atualizar esta política. Mudanças relevantes serão avisadas na plataforma ou por e-mail, com nova data de vigência.</p>
    <p>Suporte e privacidade: ${support} · <a href="/termos">Termos de Uso</a></p>`;
  return `
    <p><a href="/">← Voltar</a></p>
    <h1>Termos de Uso</h1>
    <p class="muted">Pandora Astra · Vigência: 24 de dezembro de 2026 · Suporte: ${support}</p>
    <h2>1. O que é o Pandora Astra</h2>
    <p>O Pandora Astra é uma plataforma de inteligência artificial criada por David Ferreira Magalhães, para conversar, programar, criar sites, projetos, documentos, jogos 2D e 3D, artefatos e automações, conforme os recursos efetivamente disponíveis e as cotas do seu plano. Recursos indisponíveis no servidor são marcados como indisponíveis, com o motivo, e não fazem parte da oferta enquanto não estiverem ativos.</p>
    <p>No chat há um seletor de modelo: <strong>GPT-6.3 Astra</strong> (Microsoft Azure) é o modelo base; <strong>Grok 4.7</strong> (xAI via Microsoft Azure) e <strong>Claude Opus 5.6</strong> (Anthropic via Microsoft Azure) só fazem parte da oferta quando o seletor os mostrar como ativos. Modelo marcado como "ativação pendente" ou "indisponível" não está disponível, não gera direito de uso e não tem data de ativação prometida. Se o modelo escolhido ficar indisponível, a plataforma pode responder com o modelo base ou recusar a geração com aviso; a resposta indica o modelo que efetivamente respondeu quando essa informação é fornecida. Sua escolha fica salva no navegador e passa a valer quando o modelo for ativado.</p>
    <h2>2. Cadastro e conta</h2>
    <p>Você deve fornecer dados verdadeiros, manter sua senha em sigilo e responder pelas atividades da sua conta. Avise imediatamente o suporte se suspeitar de acesso não autorizado. Contas podem ser bloqueadas em caso de fraude, abuso, risco de segurança ou descumprimento destes termos, com registro administrativo.</p>
    <h2>3. Modo visitante e plano Free de teste</h2>
    <p>Sem cadastro, o modo visitante é uma amostra do potencial: qualidade real dos modelos ativos do seletor (inclusive modos Pro, Ultra e Auto) com limite de quantidade — atualmente 5 mensagens no total por sessão, sem projetos, arquivos, downloads ou painel administrativo. Ao atingir o limite, é necessário criar conta para continuar; a conversa de visitante pode ser migrada para a conta criada ou acessada. Tentativas de burlar o limite podem ser bloqueadas por controles anti-abuso.</p>
    <p>O plano Free é gratuito e é a amostra do potencial da máquina e das ferramentas: a qualidade não é degradada (mesmos modelos ativos do seletor, mesmos motores e mesmos parâmetros de qualidade dos planos pagos); os limites são de quantidade — atualmente 5 mensagens de IA por dia (das quais até 2 em modos avançados Pro/Ultra/Auto), 1 projeto, 20 MB de armazenamento, 5 imagens, 1 vídeo, 3 vozes, 2 transcrições e 1 música por dia. Gerações de programação, site, documento, jogo e automação contam na cota diária. Para produzir em volume, é necessário assinar um plano pago, liberado somente após a confirmação do pagamento. Os limites vigentes são os exibidos na página de Planos e aplicados no servidor.</p>
    <h2>4. Planos pagos e cotas</h2>
    <p>Starter, Creator, Pro, Ultra e Business são mensais e só são liberados após confirmação do pagamento pelo Mercado Pago ou Stripe. Todos os planos, incluindo visitante e Free, têm a mesma qualidade nos modelos ativos; o que muda é a quantidade (cotas). Custos e preços internos cobrados pelos provedores de modelo (Microsoft Azure, xAI e Anthropic) não alteram o preço do seu plano durante o período já contratado; o preço exibido antes da contratação é o preço do plano. Cada mensagem conta na cota do plano independentemente do modelo ativo escolhido, salvo regra diversa exibida na página de Planos antes da contratação. Clicar em assinar ou abrir o checkout não libera plano pago. Cada plano tem cotas diárias de IA/gerações, limite de projetos e armazenamento exibidos antes da contratação e aplicados no servidor. Ao atingir a cota, novas gerações podem ser recusadas até a renovação diária ou troca de plano.</p>
    <p>Além das assinaturas, o <strong>Astra GameVerse</strong> vende pacotes avulsos de créditos gamer (pagamento único, sem renovação): no Brasil em reais via Mercado Pago e, na versão em inglês, em dólar via Stripe, pelos preços exibidos antes da compra. Abrir o checkout ou voltar dele não libera crédito: os créditos só entram na conta após a confirmação do pagamento pela API do provedor ou por reconciliação verificada, e são consumidos depois da cota mensal do plano, sem expirar no fim do mês. Em caso de reembolso, estorno ou chargeback confirmado, os créditos daquele pacote são removidos do saldo (inclusive abatendo cota futura se já tiverem sido usados). Conteúdo do GameVerse é fictício, gerado por IA, sem afiliação com qualquer franquia de jogos.</p>
    <h2>5. Pagamento, renovação e cancelamento</h2>
    <p>Preços, moeda e forma de pagamento são mostrados antes da contratação. Assinaturas podem renovar automaticamente conforme a autorização dada no provedor de pagamento, até cancelamento. Você pode cancelar a renovação pelos canais do provedor ou pedindo ajuda em ${support}; o cancelamento evita cobranças futuras e o acesso pago permanece até o fim do período já pago, salvo regra diversa informada na oferta ou exigência legal. Após o término, a conta volta ao Free, sem apagar automaticamente seus projetos.</p>
    <h2>6. Arrependimento e reembolso</h2>
    <p>Na contratação fora do estabelecimento comercial, você pode desistir em 7 dias da assinatura ou do recebimento do serviço (CDC, art. 49), pelo canal Reclamações e Sugestões no app ou por ${support}, sem ônus. Exercido o arrependimento, rescindimos a assinatura e contratos acessórios, comunicamos imediatamente a instituição financeira/administradora para não lançamento ou estorno e devolvemos de imediato os valores pagos, monetariamente atualizados, com confirmação do recebimento do pedido. Fora das hipóteses legais ou de falha comprovada do serviço, valores de períodos já utilizados não são automaticamente reembolsáveis. Nada nestes termos reduz direitos garantidos ao consumidor.</p>
    <p>Reclamações, dúvidas, sugestões, pedidos de suspensão/cancelamento e denúncias de conteúdo podem ser feitos pelo canal <strong>Reclamações e Sugestões</strong> no rodapé/ajuda do app ou por ${support}. Você recebe protocolo; buscamos responder em até 5 dias, sem prejuízo de prazos legais menores.</p>
    <h2>7. Uso aceitável</h2>
    <p>É proibido usar a plataforma para violar leis ou direitos de terceiros; gerar ou distribuir conteúdo ilícito, fraudulento, difamatório, discriminatório ou que explore menores; invadir sistemas; burlar cotas, pagamentos ou segurança; enviar spam/malware; coletar dados de terceiros sem base legal; ou sobrecarregar intencionalmente a infraestrutura. Podemos limitar, suspender ou encerrar contas abusivas, preservando registros quando necessário.</p>
    <h2>8. Conteúdo gerado por IA</h2>
    <p>Respostas e criações de IA podem conter erros, omissões ou material inadequado ao seu caso. Você deve revisar, testar e validar o resultado antes de publicar, vender, executar código ou tomar decisões jurídicas, médicas, financeiras ou de segurança. O Pandora Astra não substitui profissionais habilitados.</p>
    <h2>9. Seus projetos e propriedade intelectual</h2>
    <p>Você mantém os direitos sobre o conteúdo que envia e, na medida permitida por lei, sobre os projetos e arquivos gerados para você na sua conta. Você nos concede apenas a licença necessária para armazenar, processar e exibir esse conteúdo para operar o serviço. Você é responsável por ter direitos sobre textos, imagens, códigos, marcas e dados que enviar ou publicar.</p>
    <h2>10. Privacidade</h2>
    <p>O tratamento de dados pessoais segue a <a href="/privacidade">Política de Privacidade</a> e a LGPD. Para exercer direitos ou tirar dúvidas, escreva para ${support}.</p>
    <h2>11. Disponibilidade e limites</h2>
    <p>Buscamos manter o serviço disponível e seguro, mas podem ocorrer manutenção, falhas ou limites dos provedores de modelo (Microsoft Azure, xAI e Anthropic), limites de capacidade e interrupções. A disponibilidade de um modelo de terceiro pode mudar por decisão ou falha do provedor; nesse caso o seletor passa a mostrar o estado real e o modelo base continua sendo a alternativa, sem prejuízo dos direitos do consumidor sobre o período já pago. Avisaremos manutenções programadas quando viável. Na extensão permitida por lei, não respondemos por perdas indiretas decorrentes de uso indevido, conteúdo não revisado ou indisponibilidade de terceiros, sem afastar responsabilidades legais por defeito do serviço.</p>
    <h2>12. Suspensão e encerramento</h2>
    <p>Podemos suspender recursos ou contas para proteger usuários, cumprir ordem legal ou impedir abuso. Quando possível, informaremos o motivo e o canal de suporte. Você pode parar de usar e pedir exclusão da conta pelo suporte, observadas retenções legais.</p>
    <h2>13. Alterações destes termos</h2>
    <p>Podemos atualizar estes termos para refletir recursos, preços futuros ou exigências legais. Mudanças relevantes serão avisadas na plataforma ou por e-mail antes de valerem para novas contratações/renovações, conforme a lei. Se não concordar, você pode cancelar e deixar de usar o serviço.</p>
    <h2>14. Lei aplicável e foro</h2>
    <p>Aplicam-se as leis brasileiras, incluindo CDC, LGPD e Marco Civil da Internet. Fica eleito o foro do domicílio do consumidor quando a lei assim determinar; nos demais casos, o foro competente conforme a legislação brasileira.</p>
    <h2>15. Contato</h2>
    <p>Suporte e contato oficial: ${support}. Dúvidas, reclamações, cancelamentos e pedidos relacionados a estes termos podem ser feitos por esse e-mail ou pelo canal Reclamações e Sugestões no app.</p>`;
}

function showLegal(kind) {
  for (const sel of AUTH_VIEWS) { const el = $(sel); if (el) el.hidden = true; }
  $("#shell").hidden = true;
  $("#legal-view").hidden = false;
  $("#legal-content").innerHTML = legalHtml(kind);
  document.title = (kind === "privacidade" ? "Privacidade" : "Termos de Uso") + " · Pandora Astra";
  window.scrollTo(0, 0);
}

/* ---------- Painel Admin (somente OWNER) ---------- */
let adminTimer = null;
let adminTab = "overview";
function stopAdminRefresh() { if (adminTimer) { clearInterval(adminTimer); adminTimer = null; } }
function adminBars(items, valueKey = "value") {
  if (!items?.length) return `<div class="empty">Sem dados ainda.</div>`;
  const max = Math.max(1, ...items.map((i) => +i[valueKey] || 0));
  return `<div class="admin-bars">${items.map((i) => `
    <div class="admin-bar-row"><span>${esc(i.label)}</span>
      <div class="admin-bar"><div style="width:${Math.round((+i[valueKey] || 0) / max * 100)}%"></div></div>
      <strong>${fmtNum(i[valueKey])}</strong></div>`).join("")}</div>`;
}
function adminTable(headers, rowsHtml) {
  return `<div class="msg-table-wrap admin-table-wrap"><table class="msg-table admin-table">
    <thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>
    <tbody>${rowsHtml || `<tr><td colspan="${headers.length}">Sem registros.</td></tr>`}</tbody></table></div>`;
}
async function renderAdmin() {
  if (state.user?.role !== "OWNER") {
    $("#content").innerHTML = stateBoxHtml("error", "Painel Admin disponível somente para o proprietário.");
    return;
  }
  stopAdminRefresh();
  const tabs = [["overview", "Visão geral"], ["visits", "Visitas"], ["support", "Reclamações e Sugestões"], ["users", "Usuários"], ["billing", "Assinaturas"],
    ["usage", "Consumo"], ["operations", "Projetos/Jobs"], ["system", "Sistema"],
    ["settings", "Configurações"]];
  $("#content").innerHTML = `
    <div class="page-head"><h2>Painel Admin</h2><span class="badge completed">proprietário</span>
      <span class="spacer"></span><span class="muted small" id="admin-updated"></span>
      <button class="btn btn-sm" id="admin-refresh" type="button">Atualizar</button></div>
    <div class="admin-tabs" role="tablist">${tabs.map(([id, label]) =>
      `<button class="btn btn-sm ${adminTab === id ? "btn-primary" : ""}" data-admin-tab="${id}" type="button">${label}</button>`).join("")}</div>
    <div id="admin-body"><div class="state-box">Carregando dados reais…</div></div>
    <p class="muted small admin-support">Suporte oficial: ${supportLink} · <a href="/termos">Termos</a> · <a href="/privacidade">Privacidade</a></p>`;
  document.querySelectorAll("[data-admin-tab]").forEach((b) =>
    b.addEventListener("click", () => { adminTab = b.dataset.adminTab; renderAdmin(); }));
  $("#admin-refresh").addEventListener("click", () => loadAdminTab());
  await loadAdminTab();
  adminTimer = setInterval(() => {
    if (state.view === "admin" && !document.hidden) loadAdminTab(true);
  }, 10000);
}
async function loadAdminTab(quiet = false) {
  const body = $("#admin-body"); if (!body) return;
  try {
    const loaders = { overview: adminOverview, visits: adminVisits, support: adminSupport, users: adminUsers, billing: adminBilling,
      usage: adminUsage, operations: adminOperations, system: adminSystem,
      settings: adminSettings };
    await loaders[adminTab](body);
    const up = $("#admin-updated");
    if (up) up.textContent = "Atualizado " + new Date().toLocaleString("pt-BR");
  } catch (err) {
    if (!quiet) body.innerHTML = stateBoxHtml("error", "Falha no painel: " + err.message, "admin-retry");
    $("#admin-retry")?.addEventListener("click", () => loadAdminTab());
  }
}
function adminObservabilityHtml(obs) {
  if (!obs) return `<section class="panel-box"><h3>Observabilidade</h3><p class="muted">Sem dados.</p></section>`;
  const lat = (obs.latencies_top_p95 || []).slice(0, 5);
  return `<section class="panel-box"><h3>Observabilidade (processo)</h3>
    <p class="muted">Requisições medidas: <strong>${fmtNum(obs.requests_total)}</strong> ·
    Erros 5xx: <strong>${fmtNum(obs.errors_5xx)}</strong> (${esc(String(obs.error_rate_5xx_percent ?? 0))}%) ·
    Uptime: ${Math.floor((obs.uptime_seconds || 0) / 60)} min</p>
    ${lat.length ? lat.map((l) => `<p class="muted small">${esc(l.series)} · p95 ${fmtNum(Math.round(l.p95_ms || 0))} ms · ${fmtNum(l.count)} amostras</p>`).join("") : `<p class="muted small">Sem latências medidas ainda.</p>`}
    <h4>Erros HTTP recentes</h4>
    ${(obs.recent_errors || []).length ? obs.recent_errors.slice(0, 10).map((e) => `<p class="muted small">${esc(e.method || "")} ${esc(e.route || "")} · ${esc(String(e.status || ""))} · ${esc(e.error_type || "")} — ${esc(e.message || "")}</p>`).join("") : `<p class="muted small">Nenhum erro recente registrado.</p>`}
    <p class="muted small">${esc(obs.note || "")}</p></section>`;
}
function adminAlertsHtml(alerts) {
  if (!alerts) return `<section class="panel-box"><h3>Alertas externos</h3><p class="muted">Sem dados.</p></section>`;
  const email = alerts.by_email_status || {};
  return `<section class="panel-box"><h3>Alertas externos</h3>
    <p class="muted">Ativos: <strong>${fmtNum(alerts.active || 0)}</strong> · Resolvidos: ${fmtNum(alerts.resolved || 0)} ·
    E-mail para ${esc(alerts.recipient || "usaesuporte@gmail.com")}: enviados ${fmtNum(email.sent || 0)} ·
    falhas ${fmtNum(email.failed || 0)} · não configurado ${fmtNum(email.not_configured || 0)} ·
    pendentes ${fmtNum(email.pending || 0)}</p>
    ${(alerts.recent || []).length ? alerts.recent.slice(0, 10).map((a) => `<p class="muted small">[${esc(a.severity)}] ${esc(a.title)} · ${fmtNum(a.occurrences)}x · e-mail: ${esc(a.email_status)} · ${fmtDate(a.last_seen_at)}</p>`).join("") : `<p class="muted small">Nenhum alerta registrado.</p>`}
    <p class="muted small">${esc(alerts.note || "")}</p></section>`;
}
const VISIT_KIND_LABELS = { human: "Humano confirmado (beacon)", bot: "Bot conhecido",
  unknown: "Desconhecido (sem beacon)", internal: "Interno (você)" };
function adminVisitsHtml(v) {
  if (!v) return "";
  const t = v.today_counts, tot = v.total_counts;
  const kindCards = (counts, suffix) => Object.keys(VISIT_KIND_LABELS).map((k) =>
    `<div class="stat-card"><div class="muted small">${VISIT_KIND_LABELS[k]} ${suffix}</div>
     <div class="value">${fmtNum(counts.by_kind[k].views)}</div>
     <div class="muted small">${fmtNum(counts.by_kind[k].visitors)} visitante(s)</div></div>`).join("");
  return `
    <div class="cards admin-cards">
      <div class="stat-card"><div class="muted small">Sessões ativas agora</div>
        <div class="value">${fmtNum(v.active_now.sessions)}</div>
        <div class="muted small">heartbeat últimos ${Math.round(v.active_now.window_seconds / 60)} min</div></div>
      <div class="stat-card"><div class="muted small">Views hoje</div><div class="value">${fmtNum(t.views)}</div>
        <div class="muted small">${fmtNum(t.visitors)} visitante(s) hoje</div></div>
      <div class="stat-card"><div class="muted small">Views total</div><div class="value">${fmtNum(tot.views)}</div>
        <div class="muted small">${fmtNum(tot.visitors)} visitante(s) no total</div></div>
      ${kindCards(t, "hoje")}
    </div>
    <div class="admin-grid">
      <section class="panel-box"><h3>Ativos agora por página</h3>
        ${v.active_now.by_page.length ? v.active_now.by_page.map((a) =>
          `<p class="muted">${esc(a.path)} · ${esc(VISIT_KIND_LABELS[a.kind] || a.kind)} · <strong>${fmtNum(a.sessions)}</strong> sessão(ões)</p>`).join("")
          : `<p class="muted">Nenhuma sessão ativa agora.</p>`}</section>
      <section class="panel-box"><h3>Total por tipo</h3>
        ${Object.keys(VISIT_KIND_LABELS).map((k) =>
          `<p class="muted">${VISIT_KIND_LABELS[k]}: <strong>${fmtNum(tot.by_kind[k].views)}</strong> views · ${fmtNum(tot.by_kind[k].visitors)} visitante(s)</p>`).join("")}
        <p class="muted small">Contando desde ${v.counting_since ? fmtDate(v.counting_since) : "agora"}.</p></section>
    </div>
    <h3 class="section-title">Por página</h3>
    ${adminTable(["Página", "Views hoje", "Visitantes hoje", "Views total", "Visitantes total"],
      v.pages.map((p) => `<tr><td>${esc(p.path)}</td><td>${fmtNum(p.views_today)}</td>
        <td>${fmtNum(p.visitors_today)}</td><td>${fmtNum(p.views_total)}</td>
        <td>${fmtNum(p.visitors_total)}</td></tr>`).join(""))}
    <p class="muted small">${esc(v.note)} Atualiza sozinho a cada 10 segundos.</p>`;
}
async function adminVisits(body) {
  const v = await api(`${API}/admin/visits`);
  body.innerHTML = adminVisitsHtml(v);
}
/* Uso por modelo no admin: só o que a API fornecer (by_model e
   variações). Sem dado = aviso honesto, nunca número inventado.
   Preço/região internos idem: exibidos apenas se a API informar. */
function adminModelRows(...sources) {
  const rows = [];
  const pushRow = (item, fallback) => {
    if (!item || typeof item !== "object") return;
    const value = item.model || item.model_id || item.id || item.label
      || item.name || fallback;
    if (!value) return;
    rows.push({
      label: modelLabel(value),
      provider: providerLabel(item.provider || item.model_provider)
        || chatModelByValue(value)?.provider || "—",
      messages: firstNum(item, ["messages", "responses", "count",
        "quantity", "requests", "total"]),
      inputTokens: firstNum(item, ["input_tokens", "tokens_input",
        "prompt_tokens"]),
      outputTokens: firstNum(item, ["output_tokens", "tokens_output",
        "completion_tokens"]),
      totalTokens: firstNum(item, ["total_tokens", "tokens_total"])
        ?? (() => {
          const i = firstNum(item, ["input_tokens", "prompt_tokens"]);
          const o = firstNum(item, ["output_tokens", "completion_tokens"]);
          return i !== null && o !== null ? i + o : null;
        })(),
      cost: internalPriceText(item)
        + (firstNum(item, ["responses_without_cost"])
          ? ` (${fmtNum(item.responses_without_cost)} sem custo conhecido)`
          : ""),
      fallbacks: firstNum(item, ["fallbacks", "fallback_count"]),
      region: item.region || item.location || "",
    });
  };
  for (const src of sources) {
    if (!src || typeof src !== "object") continue;
    for (const key of ["by_model", "usage_by_model", "model_usage",
                       "models_usage", "tokens_by_model"]) {
      const list = src[key] || src.usage?.[key] || src.tokens?.[key];
      if (Array.isArray(list)) list.forEach((item) => pushRow(item));
      else if (list && typeof list === "object") {
        Object.entries(list).forEach(([k, v]) => pushRow(
          typeof v === "object" ? v : { quantity: v }, k));
      }
    }
    if (rows.length) break;
  }
  return rows;
}
function adminModelsHtml(...sources) {
  const catalogRows = CHAT_MODELS.map((m) => {
    const info = modelAvailability(m.id);
    return `<tr><td><strong>${esc(m.label)}</strong>${m.base
        ? ' <span class="badge model">base</span>' : ""}</td>
      <td>${esc(m.provider)}</td>
      <td><span class="badge ${info.status === "available" ? "completed"
        : info.status === "unavailable" ? "failed" : "running"}">`
      + `${esc(modelStatusText(m.id))}</span>`
      + `${info.reason && info.status !== "available"
        ? `<br><span class="muted small">${esc(info.reason)}</span>` : ""}</td>
      <td>${esc(info.region || "não informada pela API")}</td>
      <td>${esc(info.internalPrice || "não informado pela API")}</td></tr>`;
  }).join("");
  const usageRows = adminModelRows(...sources);
  const costBlock = sources.find((src) => src?.cost
    && typeof src.cost === "object")?.cost
    || sources.find((src) => src?.tokens?.cost)?.tokens?.cost;
  return `<section class="panel-box admin-models"><h3>Modelos do chat</h3>
    <p class="muted small">Estado real vindo de /models ou /capabilities.
      Modelo pendente não é oferecido como disponível ao usuário.
      Região e preço interno só aparecem quando a API informa —
      sem estimativa inventada.</p>
    ${adminTable(["Modelo", "Provedor", "Estado", "Região", "Preço interno"],
      catalogRows)}
    <h4>Uso por modelo</h4>
    ${usageRows.length
      ? adminTable(["Modelo", "Provedor", "Mensagens", "Tokens entrada",
                    "Tokens saída", "Tokens total", "Custo interno"],
          usageRows.map((r) => `<tr><td><strong>${esc(r.label)}</strong>`
            + `${r.region ? `<br><span class="muted small">${esc(r.region)}</span>` : ""}</td>`
            + `<td>${esc(r.provider)}</td>`
            + `<td>${fmtNum(r.messages)}`
            + `${r.fallbacks ? `<br><span class="muted small">${fmtNum(r.fallbacks)} fallback(s) p/ base</span>` : ""}</td>`
            + `<td>${fmtNum(r.inputTokens)}</td>`
            + `<td>${fmtNum(r.outputTokens)}</td>`
            + `<td>${fmtNum(r.totalTokens)}</td>`
            + `<td>${esc(r.cost || "não informado")}</td></tr>`).join(""))
      : `<p class="muted small">A API ainda não fornece uso por modelo `
        + `(by_model). Quando fornecer, mensagens, tokens e custo `
        + `interno aparecem aqui por modelo.</p>`}
    ${costBlock ? `<p class="muted small">Custo interno conhecido: `
      + `${costBlock.amount !== null && costBlock.amount !== undefined
        ? `US$ ${Number(costBlock.amount).toFixed(4)}` : "não estimado"}`
      + `${costBlock.responses_without_cost
        ? ` · ${fmtNum(costBlock.responses_without_cost)} resposta(s) sem preço conhecido (fora da soma)` : ""}`
      + `${costBlock.note ? ` · ${esc(costBlock.note)}` : ""}</p>` : ""}
  </section>`;
}
async function adminOverview(body) {
  const [d, visits] = await Promise.all([
    api(`${API}/admin/overview`),
    api(`${API}/admin/visits`).catch(() => null),
    loadModels(),
  ]);
  applyModelCatalog(d);
  const c = d.counts, r = d.resources, gb = (b) => (b / 1024 ** 3).toFixed(1) + " GB";
  body.innerHTML = `
    ${d.maintenance.enabled ? `<div class="banner banner-warn"><strong>Modo manutenção ligado.</strong> ${esc(d.maintenance.message)}</div>` : ""}
    ${visits ? `<h3 class="section-title">Visitas em tempo real</h3>${adminVisitsHtml(visits)}` : ""}
    <div class="cards admin-cards">
      ${[["Usuários", c.users], ["Bloqueados", c.blocked_users], ["Projetos", c.projects],
         ["Conversas", c.conversations], ["Jobs", c.jobs], ["Jobs com falha", c.failed_jobs],
         ["Assinaturas ativas", c.active_subscriptions], ["Reclamações novas", c.support_new || 0], ["Webhooks pendentes", c.pending_webhooks],
         ["Tokens hoje", fmtNum(d.tokens.total_tokens_today)], ["Tokens total", fmtNum(d.tokens.total_tokens)]]
        .map(([label, value]) => `<div class="stat-card"><div class="muted small">${label}</div><div class="value">${value}</div></div>`).join("")}
    </div>
    <div class="admin-grid">
      <section class="panel-box"><h3>Usuários por plano</h3>${adminBars(d.users_by_plan)}</section>
      <section class="panel-box"><h3>Assinaturas</h3>${adminBars(d.subscriptions_by_status)}</section>
      <section class="panel-box"><h3>Jobs por status</h3>${adminBars(d.jobs_by_status)}</section>
      <section class="panel-box"><h3>Uso por serviço</h3>${adminBars(d.usage_by_service, "quantity")}</section>
      ${adminModelsHtml(d)}
      <section class="panel-box"><h3>Máquina agora</h3><p class="muted">
        CPU: ${r.cpu_logical} lógicos · RAM livre ${gb(r.ram_free_bytes)} de ${gb(r.ram_total_bytes)}<br>
        GPU: ${r.gpu ? `${esc(r.gpu.name)} · ${r.gpu.vram_used_mb}/${r.gpu.vram_total_mb} MiB · ${r.gpu.util_percent}%` : "não detectada"}<br>
        Disco livre: ${gb(r.disk.free_bytes)} · App: ${(r.process_rss_bytes / 1024 ** 2).toFixed(0)} MB<br>
        Pressão: ${esc(r.pressure)} · Filas de jobs: ${esc(JSON.stringify(r.queues))}<br>
        Governor em uso: ${esc(JSON.stringify(r.in_use_by_caller || r.in_use || {}))} ·
        aguardando slot: ${esc(JSON.stringify(r.waiting_by_caller || r.waiting || {}))}</p></section>
      ${adminObservabilityHtml(d.observability)}
      ${adminAlertsHtml(d.alerts)}
      <section class="panel-box"><h3>Erros recentes</h3>${d.recent_errors.length
        ? d.recent_errors.map((e) => `<p class="muted small">#${e.id} ${esc(e.kind)} — ${esc(e.error || "sem detalhe")} · ${fmtDate(e.updated_at)}</p>`).join("")
        : `<p class="muted">Nenhum job com falha.</p>`}</section>
    </div>
    <p class="muted small">${esc(d.tokens.cost_note)}</p>`;
}
async function adminUsers(body) {
  const q = body.dataset.q || "", plan = body.dataset.plan || "", status = body.dataset.status || "";
  const d = await api(`${API}/admin/users?q=${encodeURIComponent(q)}&plan_id=${encodeURIComponent(plan)}&status=${encodeURIComponent(status)}`);
  body.innerHTML = `
    <form class="toolbar" id="admin-user-filter">
      <input class="text-input grow" name="q" placeholder="Buscar nome ou e-mail…" value="${esc(q)}">
      <select class="text-input" name="plan"><option value="">Todos os planos</option>
        ${d.plans.map((p) => `<option value="${p.id}" ${p.id === plan ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
      <select class="text-input" name="status"><option value="">Todos</option>
        <option value="active" ${status === "active" ? "selected" : ""}>Ativos</option>
        <option value="blocked" ${status === "blocked" ? "selected" : ""}>Bloqueados</option></select>
      <button class="btn btn-primary" type="submit">Filtrar</button></form>
    ${adminTable(["Usuário", "Plano", "Uso hoje", "Projetos", "Armazenamento", "Status", "Ações"],
      d.users.map((u) => `<tr>
        <td><strong>${esc(u.name)}</strong><br><span class="muted small">${esc(u.email)} · ${esc(u.role)} · desde ${fmtDate(u.created_at)}</span></td>
        <td><select class="text-input admin-plan" data-user="${u.id}">
          ${d.plans.map((p) => `<option value="${p.id}" ${p.id === u.plan_id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></td>
        <td>${u.ai_messages_today}/${u.ai_daily_limit ?? "—"} IA<br><span class="muted small">${fmtNum(u.tokens.total_tokens)} tokens</span></td>
        <td>${u.projects}</td><td>${fmtBytes(u.storage_used_bytes)} / ${fmtBytes(u.storage_limit_bytes || 0)}</td>
        <td>${u.blocked ? `<span class="badge failed">bloqueado</span>` : `<span class="badge completed">ativo</span>`}
          <br><span class="muted small">${u.sessions} sessão(ões)</span></td>
        <td><div class="row-actions">
          <button class="btn btn-sm" data-admin-reset="${u.id}" type="button">Link de senha</button>
          ${u.role === "OWNER" ? "" : `<button class="btn btn-sm ${u.blocked ? "" : "btn-danger"}" data-admin-block="${u.id}" data-blocked="${u.blocked ? 1 : 0}" type="button">${u.blocked ? "Desbloquear" : "Bloquear"}</button>`}
        </div></td></tr>`).join(""))}
    <p class="muted small">Troca manual de plano fica registrada como ajuste do administrador — não finge pagamento. Plano pago de cliente só libera com pagamento confirmado.</p>`;
  $("#admin-user-filter").addEventListener("submit", (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    body.dataset.q = f.get("q"); body.dataset.plan = f.get("plan"); body.dataset.status = f.get("status");
    loadAdminTab();
  });
  body.querySelectorAll(".admin-plan").forEach((sel) => sel.addEventListener("change", async () => {
    if (!confirm("Trocar manualmente o plano deste usuário? Fica registrado no painel.")) { loadAdminTab(); return; }
    try { await api(`${API}/admin/users/${sel.dataset.user}`, { method: "PATCH",
      body: JSON.stringify({ plan_id: sel.value, reason: "ajuste manual no painel admin" }) });
      toast("Plano atualizado e registrado."); loadAdminTab();
    } catch (err) { toast(err.message); loadAdminTab(); }
  }));
  body.querySelectorAll("[data-admin-block]").forEach((b) => b.addEventListener("click", async () => {
    const blocked = b.dataset.blocked !== "1";
    if (!confirm(blocked ? "Bloquear esta conta e encerrar as sessões?" : "Desbloquear esta conta?")) return;
    try { await api(`${API}/admin/users/${b.dataset.adminBlock}`, { method: "PATCH",
      body: JSON.stringify({ blocked, reason: blocked ? "bloqueio pelo painel admin" : "" }) });
      toast(blocked ? "Conta bloqueada." : "Conta desbloqueada."); loadAdminTab();
    } catch (err) { toast(err.message); }
  }));
  body.querySelectorAll("[data-admin-reset]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Gerar link pessoal de redefinição para este usuário?")) return;
    try { const r = await api(`${API}/admin/users/${b.dataset.adminReset}/reset-link`, { method: "POST" });
      await navigator.clipboard?.writeText(r.reset_url).catch(() => {});
      prompt("Link de uso único (60 min). Copie e envie só ao titular:", r.reset_url);
    } catch (err) { toast(err.message); }
  }));
}
async function adminBilling(body) {
  const d = await api(`${API}/admin/billing`);
  body.innerHTML = `
    <div class="toolbar"><span class="muted">Mercado Pago: ${d.status.mercadopago_configured ? "configurado" : "não configurado"} ·
      Stripe: ${d.status.stripe_configured ? "configurado" : "não configurado"}</span><span class="grow"></span>
      <button class="btn btn-primary" id="admin-reconcile" type="button">Reconciliar pendentes agora</button></div>
    <h3 class="section-title">Assinaturas</h3>
    ${adminTable(["Usuário", "Provedor", "Plano", "Status", "Período até", "Atualizado"],
      d.subscriptions.map((s) => `<tr><td><strong>${esc(s.user_name)}</strong><br><span class="muted small">${esc(s.user_email)}</span></td>
        <td>${esc(s.provider)}<br><span class="muted small">${esc(s.external_id)}</span></td>
        <td>${esc(s.plan_id)}</td><td><span class="badge">${esc(s.status)}</span></td>
        <td>${fmtDate(s.current_period_end)}</td><td>${fmtDate(s.updated_at)}</td></tr>`).join(""))}
    <h3 class="section-title">Webhooks recebidos</h3>
    ${adminTable(["Provedor", "Evento", "Assinatura", "Status", "Recebido"],
      d.events.map((e) => `<tr><td>${esc(e.provider)}</td><td>${esc(e.event_type || e.event_id)}</td>
        <td>${e.signature_valid === null ? "sem segredo" : e.signature_valid ? "válida" : "inválida"}</td>
        <td><span class="badge">${esc(e.status)}</span></td><td>${fmtDate(e.created_at)}</td></tr>`).join(""))}
    <h3 class="section-title">Intenções de checkout</h3>
    ${adminTable(["Usuário", "Provedor", "Plano", "Status", "Criado"],
      d.intents.map((i) => `<tr><td>${esc(i.user_name || "—")}<br><span class="muted small">${esc(i.user_email || "")}</span></td>
        <td>${esc(i.provider)}</td><td>${esc(i.plan_id)}</td><td>${esc(i.status)}</td><td>${fmtDate(i.created_at)}</td></tr>`).join(""))}`;
  $("#admin-reconcile").addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "Reconciliando…";
    try { const r = await api(`${API}/admin/billing/reconcile-pending`, { method: "POST" });
      toast(`Reconciliação: ${r.checked} verificados, ${r.confirmed} confirmados, ${r.still_pending} pendentes.`);
      loadAdminTab();
    } catch (err) { toast(err.message); e.target.disabled = false; }
  });
}
async function adminUsage(body) {
  const d = await api(`${API}/admin/usage`);
  await loadModels();
  applyModelCatalog(d);
  body.innerHTML = `
    <div class="cards admin-cards">
      <div class="stat-card"><div class="muted small">Tokens entrada</div><div class="value">${fmtNum(d.tokens.input_tokens)}</div></div>
      <div class="stat-card"><div class="muted small">Tokens saída</div><div class="value">${fmtNum(d.tokens.output_tokens)}</div></div>
      <div class="stat-card"><div class="muted small">Tokens hoje</div><div class="value">${fmtNum(d.tokens.total_tokens_today)}</div></div>
      <div class="stat-card"><div class="muted small">Respostas com usage</div><div class="value">${fmtNum(d.tokens.responses_with_usage)}</div></div>
      <div class="stat-card"><div class="muted small">Custo monetário (modelos)</div><div class="value">só com preço da API</div>
        <div class="muted small">tokens reais; custo interno só quando a API informar preço do modelo, sem estimativa inventada</div></div>
    </div><p class="muted small">${esc(d.tokens.cost_note)}</p>
    <div class="admin-grid">
      <section class="panel-box"><h3>Por serviço</h3>${adminBars(d.by_service, "quantity")}</section>
      <section class="panel-box"><h3>Por plano</h3>${adminBars(d.by_plan, "quantity")}</section>
      ${adminModelsHtml(d)}
    </div>
    <h3 class="section-title">Por usuário</h3>
    ${adminTable(["Usuário", "Plano", "Registros", "Quantidade", "Hoje"],
      d.by_user.map((u) => `<tr><td><strong>${esc(u.name)}</strong><br><span class="muted small">${esc(u.email)}</span></td>
        <td>${esc(u.plan_id)}</td><td>${fmtNum(u.entries)}</td><td>${fmtNum(u.quantity)}</td><td>${fmtNum(u.today)}</td></tr>`).join(""))}
    <h3 class="section-title">Ledger recente</h3>
    ${adminTable(["Quando", "Usuário", "Tipo", "Qtd"],
      d.ledger.map((l) => `<tr><td>${fmtDate(l.created_at)}</td><td>${esc(l.user_name)}<br><span class="muted small">${esc(l.plan_id)}</span></td>
        <td>${esc(l.kind)}</td><td>${fmtNum(l.quantity)}</td></tr>`).join(""))}`;
}
async function adminOperations(body) {
  const q = body.dataset.q || "", status = body.dataset.status || "";
  const d = await api(`${API}/admin/operations?q=${encodeURIComponent(q)}&status=${encodeURIComponent(status)}`);
  body.innerHTML = `
    <form class="toolbar" id="admin-ops-filter">
      <input class="text-input grow" name="q" placeholder="Buscar projeto, conversa, job ou e-mail…" value="${esc(q)}">
      <select class="text-input" name="status"><option value="">Jobs: todos</option>
        ${["queued", "running", "completed", "failed"].map((s) =>
          `<option ${s === status ? "selected" : ""}>${s}</option>`).join("")}</select>
      <button class="btn btn-primary" type="submit">Filtrar</button></form>
    <h3 class="section-title">Jobs</h3>
    ${adminTable(["Job", "Usuário", "Status", "Progresso", "Erro", "Ação"],
      d.jobs.map((j) => `<tr><td>#${j.id} ${esc(j.kind)}<br><span class="muted small">${esc(j.stage || j.detail || "")}</span></td>
        <td>${esc(j.owner_name)}<br><span class="muted small">${esc(j.owner_email)}</span></td>
        <td><span class="badge ${esc(j.status)}">${esc(j.status)}</span></td><td>${j.progress || 0}%</td>
        <td>${esc(j.error || "—")}</td>
        <td>${j.status === "failed" ? `<button class="btn btn-sm" data-admin-refund="${j.id}" type="button">Reembolsar cota</button>` : ""}</td></tr>`).join(""))}
    <h3 class="section-title">Projetos</h3>
    ${adminTable(["Projeto", "Dono", "Tipo", "Arquivos", "Tamanho", "Atualizado"],
      d.projects.map((p) => `<tr><td><strong>${esc(p.name)}</strong><br><span class="muted small">${esc(p.description || "")}</span></td>
        <td>${esc(p.owner_name)}<br><span class="muted small">${esc(p.owner_email)}</span></td>
        <td>${esc(p.kind || "project")}</td><td>${p.files}</td><td>${fmtBytes(p.bytes)}</td><td>${fmtDate(p.updated_at)}</td></tr>`).join(""))}
    <h3 class="section-title">Conversas</h3>
    ${adminTable(["Conversa", "Dono", "Modo", "Modelo", "Mensagens", "Atualizado"],
      d.conversations.map((c) => `<tr><td>${esc(c.title)}${c.archived ? ' <span class="badge archived">arquivada</span>' : ""}</td>
        <td>${esc(c.owner_name)}<br><span class="muted small">${esc(c.owner_email)}</span></td>
        <td>${esc(c.mode || "")}</td>
        <td>${(c.model || c.model_id) ? esc(modelLabel(c.model || c.model_id)) : "—"}</td>
        <td>${c.messages}</td><td>${fmtDate(c.updated_at)}</td></tr>`).join(""))}`;
  $("#admin-ops-filter").addEventListener("submit", (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    body.dataset.q = f.get("q"); body.dataset.status = f.get("status"); loadAdminTab();
  });
  body.querySelectorAll("[data-admin-refund]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Reembolsar 1 cota deste job com falha?")) return;
    try { const r = await api(`${API}/admin/jobs/${b.dataset.adminRefund}/refund-quota`, { method: "POST" });
      toast(r.already_refunded ? "Cota já tinha sido reembolsada." : "Cota reembolsada e registrada.");
    } catch (err) { toast(err.message); }
  }));
}
async function adminSystem(body) {
  const d = await api(`${API}/admin/system`), r = d.resources;
  const bk = await api(`${API}/admin/backup/status`).catch(() => null);
  const mt = await api(`${API}/admin/mautic`).catch(() => null);
  const gb = (b) => (b / 1024 ** 3).toFixed(1) + " GB";
  body.innerHTML = `
    <div class="cards admin-cards">
      <div class="stat-card"><div class="muted small">Versão</div><div class="value">${esc(d.version)}</div></div>
      <div class="stat-card"><div class="muted small">Banco</div><div class="value">${d.health.database ? "OK" : "falha"}</div></div>
      <div class="stat-card"><div class="muted small">Manutenção</div><div class="value">${d.maintenance.enabled ? "ligada" : "desligada"}</div></div>
      <div class="stat-card"><div class="muted small">Uptime app</div><div class="value">${Math.floor(r.uptime_seconds / 60)} min</div></div>
    </div>
    <section class="panel-box"><h3>Recursos da máquina ao vivo</h3><p class="muted">
      CPU ${r.cpu_logical} lógicos · RAM ${gb(r.ram_free_bytes)} livres de ${gb(r.ram_total_bytes)} ·
      Disco ${gb(r.disk.free_bytes)} livres · App ${(r.process_rss_bytes / 1024 ** 2).toFixed(0)} MB<br>
      GPU ${r.gpu ? `${esc(r.gpu.name)} · ${r.gpu.vram_used_mb}/${r.gpu.vram_total_mb} MiB · ${r.gpu.util_percent}%` : "não detectada"} ·
      Pressão ${esc(r.pressure)} · Concorrência ${esc(JSON.stringify(r.concurrency_limits))} ·
      Filas ${esc(JSON.stringify(r.queues))} · Em uso ${esc(JSON.stringify(r.in_use))}</p></section>
    <div class="admin-grid">
      <section class="panel-box"><h3>Health detalhado (proprietário)</h3>
        <p class="muted">Status: <strong>${esc(d.health_detailed?.status || "—")}</strong> ·
        Banco: ${d.health_detailed?.checks?.database ? "OK" : "falha"} ·
        Disco acima do limiar de alerta: ${d.health_detailed?.checks?.disk_above_alert_threshold ? "sim" : "não"}<br>
        Jobs: ${esc(JSON.stringify(d.health_detailed?.jobs_by_status || {}))} ·
        falhas na última hora: ${fmtNum(d.health_detailed?.failed_jobs_last_hour || 0)}<br>
        E-mail de alertas: ${esc(d.health_detailed?.email?.status || "—")} para ${esc(d.health_detailed?.email?.alert_recipient || "usaesuporte@gmail.com")} ·
        IA: ${d.health_detailed?.provider?.configured ? "configurada" : "não configurada"}</p>
        <button class="btn btn-sm" id="admin-alerts-check" type="button">Verificar alertas agora</button>
        <span class="muted small" id="admin-alerts-result"></span></section>
      ${adminObservabilityHtml(d.observability)}
      ${adminAlertsHtml(d.alerts)}
    </div>
    <section class="panel-box"><h3>Backup automático (VM)</h3>
      ${bk ? `<p class="muted">Destino: <strong>${esc(bk.destination_label || "F:\\PandoraAstra\\backups-agendados (VM)")}</strong> ·
        ${esc(bk.schedule || "diário às 03:00")} · retenção de ${esc(String(bk.retention ?? 14))} cópias ·
        chave configurada: <strong>${bk.key_configured ? "sim" : "não"}</strong></p>
        ${(bk.recent_backups || []).map((b) =>
          `<p class="muted small">${esc(b.name)} · ${(b.size_bytes / 1024 ** 2).toFixed(2)} MB · ${esc(b.modified_at)}</p>`).join("") ||
          `<p class="muted small">Nenhum backup ainda no destino.</p>`}`
        : `<p class="muted small">Status do backup indisponível.</p>`}
    </section>
    <section class="panel-box"><h3>Prospecção Mautic (somente opt-in)</h3>
      ${mt ? `<p class="muted">Opt-ins no cadastro: <strong>${fmtNum(mt.optins?.total || 0)}</strong> ·
        sincronizados: ${fmtNum(mt.optins?.synced || 0)} · descadastrados: ${fmtNum(mt.optins?.unsubscribed || 0)}<br>
        Contatos Mautic: ${fmtNum(mt.mautic?.contacts || 0)} · envios: ${fmtNum(mt.mautic?.sent || 0)} ·
        aberturas: ${fmtNum(mt.mautic?.opens || 0)} · cliques: ${fmtNum(mt.mautic?.clicks || 0)} ·
        descadastros: ${fmtNum(mt.mautic?.unsubscribes || 0)}<br>
        Remetente ${esc(mt.sender)} · <a href="${esc(mt.panel)}" target="_blank" rel="noopener">abrir painel Mautic Astra</a></p>`
        : `<p class="muted small">Métricas Mautic indisponíveis.</p>`}
    </section>
    <h3 class="section-title">Erros recentes</h3>
    ${adminTable(["Job", "Tipo", "Erro", "Quando"],
      d.recent_errors.map((e) => `<tr><td>#${e.id}</td><td>${esc(e.kind)}</td><td>${esc(e.error || "—")}</td><td>${fmtDate(e.updated_at)}</td></tr>`).join(""))}
    <h3 class="section-title">Webhooks recentes</h3>
    ${adminTable(["Provedor", "Evento", "Assinatura", "Status", "Quando"],
      d.recent_webhooks.map((e) => `<tr><td>${esc(e.provider)}</td><td>${esc(e.event_type || e.event_id)}</td>
        <td>${e.signature_valid === null ? "sem segredo" : e.signature_valid ? "válida" : "inválida"}</td>
        <td>${esc(e.status)}</td><td>${fmtDate(e.created_at)}</td></tr>`).join(""))}
    <h3 class="section-title">Registro administrativo</h3>
    ${adminTable(["Quando", "Ação", "Alvo", "Detalhe"],
      d.audit.map((a) => `<tr><td>${fmtDate(a.created_at)}</td><td>${esc(a.action)}</td>
        <td>${esc(a.target_type)} ${esc(a.target_id)}</td><td>${esc(a.detail)}</td></tr>`).join(""))}`;
  $("#admin-alerts-check")?.addEventListener("click", async (e) => {
    const out = $("#admin-alerts-result");
    e.target.disabled = true;
    try {
      const r = await api(`${API}/admin/alerts/check`, { method: "POST" });
      if (out) out.textContent = `Verificado: ${r.recorded_count} alerta(s) nesta checagem · e-mail enviados ${r.dispatch.sent}, falhas ${r.dispatch.failed}, não configurado ${r.dispatch.not_configured}.`;
      setTimeout(() => loadAdminTab(true), 800);
    } catch (err) { if (out) out.textContent = err.message; e.target.disabled = false; }
  });
}
async function adminSettings(body) {
  const d = await api(`${API}/admin/settings`);
  body.innerHTML = `
    <section class="panel-box"><h3>Modo manutenção</h3>
      <p class="muted small">Quando ligado, usuários comuns recebem aviso de manutenção; você (proprietário), login, termos, privacidade e webhooks continuam acessíveis.</p>
      <form id="admin-maintenance" class="toolbar">
        <label class="check-line"><input type="checkbox" name="enabled" ${d.maintenance.enabled ? "checked" : ""}> Ligar manutenção</label>
        <input class="text-input grow" name="message" maxlength="500" value="${esc(d.maintenance.message)}">
        <button class="btn btn-primary" type="submit">Salvar</button></form></section>
    <h3 class="section-title">Preços e cotas</h3>
    <p class="muted small">${esc(d.provider_price_note)}</p>
    <div class="admin-plan-settings">${d.plans.map((p) => `
      <form class="panel-box admin-plan-form" data-plan="${p.id}">
        <h3>${esc(p.name)} <span class="muted small">(${p.id})</span></h3>
        <label>Nome<input class="text-input" name="name" value="${esc(p.name)}" required></label>
        <label>IA/gerações por dia<input class="text-input" name="daily_ai_messages" type="number" min="0" value="${p.daily_ai_messages}" required></label>
        <label>Projetos<input class="text-input" name="max_projects" type="number" min="0" value="${p.max_projects}" required></label>
        <label>Armazenamento (GB)<input class="text-input" name="storage_gb" type="number" min="0" step="0.01" value="${(p.storage_bytes / 1024 ** 3).toFixed(3)}" required></label>
        <label>Preço BRL/mês<input class="text-input" name="price_brl" type="number" min="0" step="0.01" value="${((p.price_brl_cents || 0) / 100).toFixed(2)}" required></label>
        <label>Preço USD/mês<input class="text-input" name="price_usd" type="number" min="0" step="0.01" value="${((p.price_usd_cents || 0) / 100).toFixed(2)}" required></label>
        <button class="btn btn-primary" type="submit">Salvar ${esc(p.name)}</button>
      </form>`).join("")}</div>`;
  $("#admin-maintenance").addEventListener("submit", async (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    const enabled = f.get("enabled") === "on";
    if (enabled && !confirm("Ligar manutenção para todos os usuários comuns?")) return;
    try { await api(`${API}/admin/settings/maintenance`, { method: "PATCH",
      body: JSON.stringify({ enabled, message: f.get("message") }) });
      toast(enabled ? "Manutenção ligada." : "Manutenção desligada."); loadAdminTab();
    } catch (err) { toast(err.message); }
  });
  body.querySelectorAll(".admin-plan-form").forEach((form) => form.addEventListener("submit", async (e) => {
    e.preventDefault(); const f = new FormData(form);
    if (!confirm("Salvar preço/cotas deste plano no backend?")) return;
    try { await api(`${API}/admin/settings/plans/${form.dataset.plan}`, { method: "PATCH",
      body: JSON.stringify({ name: f.get("name"),
        daily_ai_messages: +f.get("daily_ai_messages"), max_projects: +f.get("max_projects"),
        storage_bytes: Math.round(+f.get("storage_gb") * 1024 ** 3),
        price_brl_cents: Math.round(+f.get("price_brl") * 100),
        price_usd_cents: Math.round(+f.get("price_usd") * 100) }) });
      toast("Plano salvo no backend. Lembre de atualizar o valor externo no provedor se mudou o preço.");
      loadAdminTab();
    } catch (err) { toast(err.message); }
  }));
}


/* ---------- Reclamações e Sugestões (logado ou visitante) ---------- */
function openFeedback() {
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal feedback-modal" role="dialog" aria-label="Reclamações e Sugestões">
      <h3>Reclamações e Sugestões</h3>
      <p class="muted small">Conte pra gente. Você recebe um número de protocolo e
        respondemos pelo e-mail de contato. Suporte: ${supportLink}</p>
      <form id="feedback-form">
        <label class="field">Tipo
          <select name="kind" class="text-input" required>
            <option value="reclamacao">Reclamação</option>
            <option value="sugestao">Sugestão</option>
            <option value="elogio">Elogio</option>
            <option value="duvida">Dúvida</option>
          </select></label>
        <label class="field">Seu nome
          <input name="contact_name" maxlength="120" value="${esc(state.user?.name || "")}"></label>
        <label class="field">E-mail de contato
          <input name="contact_email" type="email" required maxlength="200"
            value="${esc(state.user?.email || "")}" placeholder="seu@email.com"></label>
        <label class="field">Assunto
          <input name="subject" required minlength="3" maxlength="160" placeholder="Resumo em uma frase"></label>
        <label class="field">Mensagem
          <textarea name="message" required minlength="5" maxlength="5000" rows="5"
            placeholder="Descreva o que aconteceu ou sua ideia…"></textarea></label>
        <input name="website" tabindex="-1" autocomplete="off" aria-hidden="true"
          style="position:absolute;left:-9999px;width:1px;height:1px;opacity:0">
        <p class="muted small">Ao enviar, tratamos seu nome, e-mail e mensagem para responder
          e melhorar o serviço, conforme a <a href="/privacidade" target="_blank" rel="noopener">Política de Privacidade</a> (LGPD).</p>
        <p id="feedback-error" class="form-error" role="alert" hidden></p>
        <p id="feedback-ok" class="form-ok" role="status" hidden></p>
        <div class="modal-actions">
          <button class="btn" type="button" data-close>Fechar</button>
          <button class="btn btn-primary" type="submit">Enviar</button>
        </div>
      </form>
    </div>`;
  document.body.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.querySelector("[data-close]").addEventListener("click", close);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
  backdrop.querySelector("#feedback-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const errEl = backdrop.querySelector("#feedback-error");
    const okEl = backdrop.querySelector("#feedback-ok");
    const btn = e.target.querySelector('[type="submit"]');
    errEl.hidden = true; btn.disabled = true; btn.textContent = "Enviando…";
    try {
      const r = await api(`${API}/admin/support/messages`, { method: "POST",
        body: JSON.stringify(Object.fromEntries(f.entries())) });
      okEl.textContent = `Recebido! Seu protocolo é ${r.protocol}. Guarde esse número.`;
      okEl.hidden = false; btn.textContent = "Enviado ✓";
      setTimeout(close, 3500);
    } catch (err) {
      errEl.textContent = err.message; errEl.hidden = false;
      btn.disabled = false; btn.textContent = "Enviar";
    }
  });
}
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-feedback]")) openFeedback();
});

async function adminSupport(body) {
  const status = body.dataset.status || "", kind = body.dataset.kind || "";
  const d = await api(`${API}/admin/support/messages?status=${encodeURIComponent(status)}&kind=${encodeURIComponent(kind)}`);
  const labels = { reclamacao: "Reclamação", sugestao: "Sugestão", elogio: "Elogio", duvida: "Dúvida" };
  const statuses = { new: "nova", in_progress: "em andamento", answered: "respondida", archived: "arquivada" };
  body.innerHTML = `
    <form class="toolbar" id="admin-support-filter">
      <select class="text-input" name="status"><option value="">Todos os status</option>
        ${Object.entries(statuses).map(([v, l]) => `<option value="${v}" ${v === status ? "selected" : ""}>${l}</option>`).join("")}</select>
      <select class="text-input" name="kind"><option value="">Todos os tipos</option>
        ${Object.entries(labels).map(([v, l]) => `<option value="${v}" ${v === kind ? "selected" : ""}>${l}</option>`).join("")}</select>
      <button class="btn btn-primary" type="submit">Filtrar</button>
      <span class="muted small">${d.messages.length} mensagem(ns) · notificação para ${supportLink}</span></form>
    <div class="list">${d.messages.length ? d.messages.map((m) => `
      <article class="panel-box support-item">
        <div class="artifact-meta"><strong>${esc(m.protocol)}</strong>
          <span class="badge ${m.status === "new" ? "failed" : m.status === "answered" ? "completed" : "running"}">${esc(statuses[m.status] || m.status)}</span>
          <span class="badge">${esc(labels[m.kind] || m.kind)}</span>
          <span class="muted small">${fmtDate(m.created_at)} · e-mail: ${esc(m.email_notification_status)}</span></div>
        <h3>${esc(m.subject)}</h3>
        <p class="muted small">${esc(m.contact_name || m.user_name || "Visitante")} · ${esc(m.contact_email)}${m.user_id ? " · usuário #" + m.user_id : " · visitante"}</p>
        <p style="white-space:pre-wrap">${esc(m.message)}</p>
        ${m.admin_reply ? `<p class="muted small"><strong>Resposta registrada:</strong> ${esc(m.admin_reply)}</p>` : ""}
        <form class="support-reply" data-id="${m.id}">
          <label class="field">Responder / registrar atendimento
            <textarea name="admin_reply" rows="3" maxlength="5000" placeholder="Resposta enviada ao e-mail de contato ao marcar Respondida…">${esc(m.admin_reply || "")}</textarea></label>
          <div class="row-actions">
            <select class="text-input" name="status">
              ${Object.entries(statuses).map(([v, l]) => `<option value="${v}" ${v === m.status ? "selected" : ""}>${l}</option>`).join("")}
            </select>
            <button class="btn btn-primary btn-sm" type="submit">Salvar</button>
          </div>
        </form>
      </article>`).join("") : `<div class="empty">Nenhuma reclamação ou sugestão ainda.</div>`}</div>`;
  $("#admin-support-filter").addEventListener("submit", (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    body.dataset.status = f.get("status"); body.dataset.kind = f.get("kind"); loadAdminTab();
  });
  body.querySelectorAll(".support-reply").forEach((form) => form.addEventListener("submit", async (e) => {
    e.preventDefault(); const f = new FormData(form);
    try { await api(`${API}/admin/support/messages/${form.dataset.id}`, { method: "PATCH",
      body: JSON.stringify({ status: f.get("status"), admin_reply: f.get("admin_reply") }) });
      toast("Mensagem atualizada."); loadAdminTab();
    } catch (err) { toast(err.message); }
  }));
}


/* ---------- Perfil do usuário configurável ---------- */
function refreshUserChip() {
  if (!state.user) return;
  $("#user-name").textContent = state.user.name;
  $("#user-name").title = state.user.name || "";
  $("#user-plan").textContent = "Plano " + state.user.plan_id +
    (state.user.role === "OWNER" ? " · proprietário" : "");
  $("#user-plan").title = $("#user-plan").textContent;
  const avatar = $("#user-avatar");
  if (state.user.avatar_url) {
    avatar.innerHTML = `<img src="${esc(state.user.avatar_url)}" alt="Foto de perfil">`;
  } else {
    avatar.textContent = (state.user.name || "P").trim()[0].toUpperCase();
  }
}
function applyProfileToUi(profile) {
  state.user = profile.user;
  if (profile.theme) applyTheme(profile.theme);
  if (profile.default_mode) setChatMode(profile.default_mode);
  refreshUserChip();
}
const profileFmtBytes = (b) => b >= 1024 ** 3 ? (b / 1024 ** 3).toFixed(2) + " GB"
  : b >= 1024 ** 2 ? (b / 1024 ** 2).toFixed(1) + " MB" : Math.round(b / 1024) + " KB";
const pct = (used, limit) => limit ? Math.min(100, Math.round(used / limit * 100)) : 0;

async function renderProfile() {
  const p = await api(`${API}/profile`);
  applyProfileToUi(p);
  const u = p.user, use = p.usage;
  const avatarHtml = p.avatar_url
    ? `<img class="profile-photo" src="${esc(p.avatar_url)}" alt="Foto de perfil">`
    : `<div class="profile-photo profile-initial">${esc((u.name || "P").trim()[0].toUpperCase())}</div>`;
  $("#content").innerHTML = `
    <div class="page-head"><div><h2>Meu perfil</h2>
      <p class="muted small">Suas informações, preferências, plano e segurança.</p></div></div>
    <section class="panel-box profile-head">
      ${avatarHtml}
      <div class="profile-head-meta">
        <h3>${esc(u.name)}</h3>
        <p class="muted">${esc(u.email)}</p>
        ${p.bio ? `<p>${esc(p.bio)}</p>` : ""}
        <p><span class="badge">${esc(u.role)}</span> <span class="badge">plano ${esc(p.plan.name || u.plan_id)}</span></p>
        <form id="avatar-form" class="row-actions">
          <label class="btn btn-sm" id="avatar-label" tabindex="0" role="button"
            aria-label="Enviar foto de perfil">Enviar foto
            <input id="avatar-input" type="file" accept="image/png,image/jpeg,image/gif,image/webp" hidden></label>
          ${p.avatar_url ? `<button class="btn btn-sm" id="avatar-remove" type="button">Remover foto</button>` : ""}
          <span class="muted small">PNG, JPG, GIF ou WebP até 3 MB</span>
        </form>
      </div>
    </section>
    <div class="cards profile-grid">
      <form class="stat-card profile-form" id="profile-form">
        <h3>Dados e preferências</h3>
        <label class="field">Nome de exibição
          <input name="name" required maxlength="120" value="${esc(u.name)}"></label>
        <label class="field">Bio
          <textarea name="bio" rows="3" maxlength="500" placeholder="Conte um pouco sobre você e seus projetos…">${esc(p.bio)}</textarea></label>
        <label class="field">Idioma
          <select name="language">
            <option value="pt-BR" ${p.language === "pt-BR" ? "selected" : ""}>Português (Brasil)</option>
            <option value="en" ${p.language === "en" ? "selected" : ""}>English</option>
            <option value="es" ${p.language === "es" ? "selected" : ""}>Español</option>
          </select></label>
        <label class="field">Tema
          <select name="theme">
            <option value="dark" ${p.theme === "dark" ? "selected" : ""}>Escuro</option>
            <option value="light" ${p.theme === "light" ? "selected" : ""}>Claro</option>
          </select></label>
        <label class="field">Tom da IA
          <select name="ai_tone">
            ${[["amigavel", "Amigável"], ["direto", "Direto"], ["formal", "Formal"],
               ["criativo", "Criativo"], ["tecnico", "Técnico"]]
              .map(([v, l]) => `<option value="${v}" ${p.ai_tone === v ? "selected" : ""}>${l}</option>`).join("")}
          </select></label>
        <label class="field">Modo padrão da IA
          <select name="default_mode">
            ${CHAT_MODES.map((m) => `<option value="${m.id}" ${p.default_mode === m.id ? "selected" : ""}>${m.label}</option>`).join("")}
          </select></label>
        <button class="btn btn-primary" type="submit">Salvar perfil</button>
      </form>

      <section class="stat-card">
        <h3>Plano atual e cotas</h3>
        <p><strong>${esc(p.plan.name || u.plan_id)}</strong></p>
        ${[["Mensagens de IA hoje", use.ai_messages_today, use.ai_daily_limit],
           ["Projetos", use.projects_used, use.projects_limit]]
          .map(([label, used, limit]) => `<div class="quota-row"><span>${label}: ${used}/${limit}</span>
            <div class="bar"><i style="width:${pct(used, limit)}%"></i></div></div>`).join("")}
        <div class="quota-row"><span>Armazenamento: ${profileFmtBytes(use.storage_used_bytes)}/${profileFmtBytes(use.storage_limit_bytes)}</span>
          <div class="bar"><i style="width:${pct(use.storage_used_bytes, use.storage_limit_bytes)}%"></i></div></div>
        <p class="muted small">Plano pago só libera com pagamento confirmado.</p>
        <button class="btn btn-primary" id="profile-upgrade" type="button">Ver planos / upgrade</button>
      </section>

      <form class="stat-card profile-form" id="email-form">
        <h3>E-mail</h3>
        <p class="muted small">Atual: <strong>${esc(u.email)}</strong>
          ${p.pending_email ? `<br>Aguardando confirmação: <strong>${esc(p.pending_email)}</strong>` : ""}</p>
        <label class="field">Novo e-mail
          <input name="new_email" type="email" required placeholder="novo@email.com"></label>
        <label class="field">Sua senha atual
          <input name="password" type="password" required autocomplete="current-password"></label>
        <p class="muted small">Enviamos um link de confirmação para o novo e-mail; a troca só vale depois de confirmar.</p>
        <button class="btn" type="submit">Trocar e-mail</button>
      </form>

      <form class="stat-card profile-form" id="password-form">
        <h3>Senha</h3>
        <label class="field">Senha atual
          <input name="current_password" type="password" required autocomplete="current-password"></label>
        <label class="field">Nova senha
          <input name="new_password" type="password" required minlength="8" autocomplete="new-password"></label>
        <label class="field">Confirmar nova senha
          <input name="confirm_password" type="password" required minlength="8" autocomplete="new-password"></label>
        <button class="btn" type="submit">Trocar senha</button>
      </form>

      ${u.role === "OWNER" ? `<section class="stat-card" id="profile-mfa-card">
        <h3>Verificação em duas etapas (MFA)</h3>
        <p class="muted small">Proteção extra da sua conta administradora
          (${esc(u.email)}). É opcional: enquanto não ativar, seu acesso
          continua normal, sem travar nada.</p>
        <div id="profile-mfa-status" class="studio-result">
          <p class="muted small">Consultando estado…</p></div>
        <label class="field">Sua senha
          <input id="profile-mfa-password" type="password" autocomplete="current-password"></label>
        <label class="field">Código do aplicativo autenticador
          <input id="profile-mfa-code" maxlength="32" inputmode="numeric"
            placeholder="000000"></label>
        <div class="row-actions" style="flex-wrap:wrap">
          <button class="btn" id="profile-mfa-setup" type="button">1. Gerar chave</button>
          <button class="btn btn-primary" id="profile-mfa-enable" type="button">2. Ativar MFA</button>
          <button class="btn" id="profile-mfa-disable" type="button">Desativar</button>
        </div>
        <p class="muted small">Passo a passo: clique em Gerar chave, adicione a
          chave no Google Authenticator (ou similar), digite o código de
          6 dígitos e clique em Ativar MFA. Guarde os códigos de recuperação.</p>
        <div id="profile-mfa-result" class="studio-result"></div>
      </section>` : ""}

      <section class="stat-card">
        <h3>Sessões ativas (${p.sessions.length})</h3>
        <div class="list">${p.sessions.map((s) => `<div class="artifact-meta">
          <span>${s.current ? "<strong>Este dispositivo</strong>" : "Outra sessão"}</span>
          <span class="muted small">desde ${fmtDate(s.created_at)} · expira ${fmtDate(s.expires_at)}</span></div>`).join("")}</div>
        <div class="row-actions">
          <button class="btn" id="logout-others" type="button">Sair dos outros dispositivos</button>
          <button class="btn" id="logout-all" type="button">Sair de todos</button>
        </div>
      </section>

      <section class="stat-card">
        <h3>Meus dados</h3>
        <p class="muted small">Baixe um ZIP com perfil, projetos, arquivos, conversas,
          memórias, consumo e assinaturas. Suporte: ${supportLink}</p>
        <a class="btn" href="/api/v1/profile/export" download>Exportar meus dados</a>
        <button class="btn" data-feedback type="button">Reclamações e Sugestões</button>
      </section>

      <form class="stat-card profile-form danger-zone" id="delete-form">
        <h3>Excluir conta</h3>
        <p class="muted small">Apaga conta, projetos, conversas, arquivos e memórias.
          Não tem volta. Assinatura ativa deve ser cancelada antes.</p>
        <label class="field">Sua senha
          <input name="password" type="password" required autocomplete="current-password"></label>
        <label class="field">Digite EXCLUIR para confirmar
          <input name="confirm" required placeholder="EXCLUIR"></label>
        <button class="btn btn-danger" type="submit">Excluir minha conta</button>
      </form>
    </div>`;

  if (u.role === "OWNER") {
    const loadProfileMfa = async () => {
      try {
        const st = await api(`${API}/auth/mfa/status`);
        $("#profile-mfa-status").innerHTML =
          `<p>MFA: <strong>${st.enabled ? "ativo" : "não ativado"}</strong></p>`;
      } catch (err) { $("#profile-mfa-status").textContent = err.message; }
    };
    loadProfileMfa();
    const pmfaBody = () => ({
      password: $("#profile-mfa-password").value,
      code: $("#profile-mfa-code").value.trim(),
    });
    $("#profile-mfa-setup").addEventListener("click", async (e) => {
      e.target.disabled = true;
      try {
        const data = await api(`${API}/auth/mfa/setup`, {
          method: "POST",
          body: JSON.stringify({ password: $("#profile-mfa-password").value }),
        });
        $("#profile-mfa-result").innerHTML =
          `<p>Adicione no autenticador (mostrado uma única vez):</p>
           <pre class="studio-pre">${esc(data.secret_base32 || "")}\n${esc(data.otpauth_uri || "")}</pre>
           <p class="muted small">Depois digite o código gerado e clique em Ativar MFA.</p>`;
      } catch (err) { toast(err.message); }
      finally { e.target.disabled = false; }
    });
    $("#profile-mfa-enable").addEventListener("click", async (e) => {
      e.target.disabled = true;
      try {
        const data = await api(`${API}/auth/mfa/enable`, {
          method: "POST", body: JSON.stringify(pmfaBody()),
        });
        $("#profile-mfa-result").innerHTML =
          `<p><strong>MFA ativo.</strong> Guarde os códigos de recuperação
             (mostrados uma única vez):</p>
           <pre class="studio-pre">${esc((data.recovery_codes || []).join("\n"))}</pre>`;
        loadProfileMfa();
      } catch (err) { toast(err.message); }
      finally { e.target.disabled = false; }
    });
    $("#profile-mfa-disable").addEventListener("click", async (e) => {
      e.target.disabled = true;
      try {
        await api(`${API}/auth/mfa/disable`, {
          method: "POST", body: JSON.stringify(pmfaBody()),
        });
        toast("MFA desativado."); loadProfileMfa();
      } catch (err) { toast(err.message); }
      finally { e.target.disabled = false; }
    });
  }

  $("#avatar-input").addEventListener("change", async (e) => {
    const file = e.target.files[0]; if (!file) return;
    const form = new FormData(); form.append("file", file);
    try {
      const profile = await apiForm(`${API}/profile/avatar`, form);
      applyProfileToUi(profile); toast("Foto atualizada."); renderProfile();
    } catch (err) { toast(err.message); }
  });
  $("#avatar-remove")?.addEventListener("click", async () => {
    if (!confirm("Remover sua foto de perfil?")) return;
    try { applyProfileToUi(await api(`${API}/profile/avatar`, { method: "DELETE" }));
      toast("Foto removida."); renderProfile(); } catch (err) { toast(err.message); }
  });
  $("#profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const profile = await api(`${API}/profile`, { method: "PATCH",
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())) });
      applyProfileToUi(profile); toast("Perfil salvo."); renderProfile();
    } catch (err) { toast(err.message); }
  });
  $("#profile-upgrade").addEventListener("click", () => navigate("plans"));
  $("#email-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await api(`${API}/profile/email-change`, { method: "POST",
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())) });
      toast(r.message); renderProfile();
    } catch (err) { toast(err.message); }
  });
  $("#password-form").addEventListener("submit", async (e) => {
    e.preventDefault(); const f = new FormData(e.target);
    if (f.get("new_password") !== f.get("confirm_password")) {
      toast("As senhas novas não conferem."); return;
    }
    try {
      const r = await api(`${API}/profile/password`, { method: "POST", body: JSON.stringify({
        current_password: f.get("current_password"), new_password: f.get("new_password") }) });
      toast(r.message); renderProfile();
    } catch (err) { toast(err.message); }
  });
  $("#logout-others").addEventListener("click", async () => {
    try { const r = await api(`${API}/profile/sessions/logout-others`, { method: "POST" });
      toast(`${r.closed} sessão(ões) encerrada(s).`); renderProfile();
    } catch (err) { toast(err.message); }
  });
  $("#logout-all").addEventListener("click", async () => {
    if (!confirm("Sair de todos os dispositivos, incluindo este?")) return;
    await api(`${API}/profile/sessions/logout-all`, { method: "POST" }).catch(() => {});
    location.href = localizedPath("/entrar");
  });
  $("#delete-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!confirm("Excluir sua conta e todos os dados? Não tem volta.")) return;
    try {
      await api(`${API}/profile/delete-account`, { method: "POST",
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())) });
      location.href = localizedPath("/entrar");
    } catch (err) { toast(err.message); }
  });
}

/* ---------- Boot ---------- */

/* ---------- Estúdios (imagem/vídeo/voz/design/música/3D/pesquisa/flow) ---------- */
async function pollJob(pollUrl, onUpdate, timeoutMs = 15 * 60 * 1000) {
  const started = Date.now();
  for (;;) {
    const data = await api(pollUrl);
    if (onUpdate) onUpdate(data);
    if (data.status === "completed") return data;
    if (data.status === "failed") {
      throw new Error(data.error || data.stage ||
        "A tarefa falhou. Sua cota foi reembolsada; tente de novo.");
    }
    if (Date.now() - started > timeoutMs) {
      throw new Error("Está demorando mais que o esperado; a tarefa " +
        "continua em segundo plano e o resultado aparece aqui depois.");
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
}
function jobProgressHtml(id) {
  return `<div id="${id}" hidden>
    <p class="muted small" data-stage></p>
    <div class="job-progress" role="progressbar" aria-valuemin="0"
         aria-valuemax="100" aria-valuenow="0">
      <div class="job-progress-bar" style="width:0%"></div></div></div>`;
}
function showJobProgress(id, job) {
  const box = $("#" + id);
  if (!box) return;
  box.hidden = false;
  box.querySelector("[data-stage]").textContent =
    (job.stage || job.status) +
    (job.queue_position ? ` · posição na fila: ${job.queue_position}` : "") +
    ` · ${job.progress || 0}%`;
  box.querySelector(".job-progress-bar").style.width = (job.progress || 0) + "%";
  box.querySelector(".job-progress").setAttribute("aria-valuenow", job.progress || 0);
}
/* ---------- Marketplace de extensões/agentes declarativos ---------- */
async function renderMarketplace() {
  const [catalog, mine] = await Promise.all([
    api(`${API}/extensions/marketplace/catalog`),
    api(`${API}/extensions`).catch(() => ({ extensions: [] })),
  ]);
  let items = catalog.items || [];
  let quota = catalog.quota || { used: 0, limit: 0, remaining: 0 };
  const catalogSlugs = new Set(items.map((i) => i.slug));
  let custom = (mine.extensions || []).filter((x) => !catalogSlugs.has(x.ext_id));
  const filters = { q: "", kind: "", category: "", onlyInstalled: false };
  const renderedPrompts = new Map();
  const SHORT_VARS = new Set(["topicos", "quantidade", "dias", "segundos",
    "prazo", "nivel", "tom", "idioma", "rede", "empresa"]);

  $("#content").innerHTML = `
    <div class="page-head"><h2>Marketplace</h2><span class="spacer"></span>
      <span class="badge completed">declarativo · sem código arbitrário</span></div>
    <p class="muted">Agentes e extensões prontos da Pandora Astra: são
      modelos de prompt aprovados por você, sem cobrança avulsa. Instalar
      usa a cota de extensões do seu plano; enviar o prompt ao chat usa a
      sua cota diária de IA, como qualquer mensagem.</p>
    <div class="panel-box marketplace-quota" id="market-quota"></div>
    <div class="toolbar marketplace-toolbar" role="search">
      <input id="market-q" class="text-input grow" type="search"
        placeholder="Buscar agente ou extensão…" aria-label="Buscar no marketplace">
      <select id="market-kind" class="mode-select" aria-label="Tipo">
        <option value="">Agentes e extensões</option>
        ${(catalog.kinds || []).map((k) =>
          `<option value="${esc(k.id)}">${esc(k.label)}s</option>`).join("")}
      </select>
      <select id="market-category" class="mode-select" aria-label="Categoria">
        <option value="">Todas as categorias</option>
        ${(catalog.categories || []).map((c) =>
          `<option value="${esc(c)}">${esc(c)}</option>`).join("")}
      </select>
      <label class="check-line"><input id="market-installed" type="checkbox">
        Só instalados</label>
    </div>
    <div class="marketplace-grid" id="market-grid"></div>
    <div id="market-custom"></div>`;

  const drawQuota = () => {
    const pct = quota.limit ? Math.min(100, Math.round(quota.used / quota.limit * 100)) : 0;
    $("#market-quota").innerHTML = `
      <strong>${quota.used} de ${quota.limit} extensões instaladas</strong>
      <span class="muted small"> · plano ${esc(quota.plan_name || quota.plan_id || "")}
      · restam ${quota.remaining}</span>
      <div class="meter" role="progressbar" aria-valuenow="${quota.used}"
        aria-valuemin="0" aria-valuemax="${quota.limit}"
        aria-label="Cota de extensões instaladas"><div style="width:${pct}%"></div></div>`;
  };

  const varField = (slug, tpl, v) => `
    <label class="field">${esc(v.replace(/_/g, " "))}
      ${SHORT_VARS.has(v)
        ? `<input data-market-var="${esc(v)}" maxlength="200">`
        : `<textarea data-market-var="${esc(v)}" rows="3" maxlength="8000"></textarea>`}
    </label>`;

  const usePanel = (item) => `
    <div class="marketplace-use" data-use-panel="${esc(item.slug)}" hidden>
      ${item.prompt_templates.map((tpl) => `
        <div class="marketplace-template" data-template="${esc(tpl.id)}">
          <strong>${esc(tpl.title)}</strong>
          ${tpl.variables.map((v) => varField(item.slug, tpl, v)).join("")}
          <div class="row-actions">
            <button class="btn btn-sm btn-primary" type="button"
              data-market-render="${esc(item.slug)}"
              data-template-id="${esc(tpl.id)}">Gerar prompt</button>
            <button class="btn btn-sm" type="button" hidden
              data-market-send="${esc(item.slug)}"
              data-template-id="${esc(tpl.id)}">Enviar para nova conversa</button>
          </div>
          <pre class="studio-pre" data-render-result hidden></pre>
        </div>`).join("")}
    </div>`;

  const cardHtml = (item) => {
    const quotaFull = !item.installed && quota.remaining <= 0;
    const blocked = !item.installed && !item.plan_allowed;
    return `
    <article class="card marketplace-card" data-market-card="${esc(item.slug)}">
      <div class="marketplace-card-head">
        <span class="service-icon" aria-hidden="true">${esc(item.icon || "◈")}</span>
        <div class="grow"><h3>${esc(item.name)}</h3>
          <span class="muted small">${esc(item.author)} · v${esc(item.version)}</span></div>
      </div>
      <div class="marketplace-badges">
        <span class="badge mode">${esc(item.kind_label)}</span>
        <span class="badge">${esc(item.category)}</span>
        <span class="badge">plano ${esc(item.min_plan_name)}+</span>
        ${item.installed
          ? `<span class="badge ${item.enabled ? "completed" : "archived"}">${item.enabled ? "instalado · ativo" : "instalado · desativado"}</span>`
          : ""}
        ${item.update_available ? `<span class="badge running">atualização disponível</span>` : ""}
      </div>
      <p class="muted small marketplace-desc">${esc(item.description)}</p>
      <p class="muted small">Inclui: ${item.prompt_templates.map((t) => esc(t.title)).join(" · ")}<br>
        Permissão: ${item.permissions_detail.map((p) =>
          `<span title="${esc(p.description)}">${esc(p.id)}</span>`).join(", ")}</p>
      <div class="row-actions marketplace-actions">
        ${item.installed ? `
          <button class="btn btn-sm btn-primary" type="button"
            data-market-use="${esc(item.slug)}" aria-expanded="false"
            ${item.enabled ? "" : "disabled title=\"Ative para usar\""}>Usar</button>
          <button class="btn btn-sm" type="button" aria-pressed="${item.enabled}"
            data-market-toggle="${esc(item.slug)}">${item.enabled ? "Desativar" : "Ativar"}</button>
          ${item.update_available ? `<button class="btn btn-sm" type="button"
            data-market-install="${esc(item.slug)}">Atualizar</button>` : ""}
          <button class="btn btn-sm btn-danger" type="button"
            data-market-remove="${esc(item.slug)}">Remover</button>`
        : blocked ? `
          <button class="btn btn-sm" type="button" disabled>Requer plano ${esc(item.min_plan_name)}</button>
          <button class="btn btn-sm btn-primary" type="button" data-market-plans>Ver planos</button>`
        : quotaFull ? `
          <button class="btn btn-sm" type="button" disabled>Limite do plano atingido</button>
          <button class="btn btn-sm btn-primary" type="button" data-market-plans>Ver planos</button>`
        : `<button class="btn btn-sm btn-primary" type="button"
            data-market-install="${esc(item.slug)}">Instalar</button>`}
      </div>
      ${item.installed && item.enabled ? usePanel(item) : ""}
    </article>`;
  };

  const drawCustom = () => {
    $("#market-custom").innerHTML = custom.length ? `
      <h3 class="section-title">Suas extensões fora do catálogo</h3>
      <div class="list">${custom.map((x) => `
        <div class="row-item"><span class="grow"><strong>${esc(x.name)}</strong>
          <span class="badge ${x.enabled ? "completed" : "archived"}">${x.enabled ? "ativa" : "desativada"}</span>
          <span class="muted small">${esc(x.ext_id)} · v${esc(x.version)}</span></span>
          <button class="btn btn-sm" type="button" data-custom-toggle="${x.id}"
            data-enabled="${x.enabled ? 1 : 0}">${x.enabled ? "Desativar" : "Ativar"}</button>
          <button class="btn btn-sm btn-danger" type="button"
            data-custom-remove="${x.id}">Remover</button>
        </div>`).join("")}</div>` : "";
  };

  const draw = () => {
    drawQuota();
    const q = filters.q.trim().toLowerCase();
    const visible = items.filter((i) =>
      (!q || [i.name, i.description, i.category, (i.tags || []).join(" ")]
        .join(" ").toLowerCase().includes(q)) &&
      (!filters.kind || i.kind === filters.kind) &&
      (!filters.category || i.category === filters.category) &&
      (!filters.onlyInstalled || i.installed));
    $("#market-grid").innerHTML = visible.length
      ? visible.map(cardHtml).join("")
      : `<div class="empty">Nenhum item encontrado com esses filtros.</div>`;
    drawCustom();
  };

  const replaceItem = (fresh) => {
    items = items.map((i) => (i.slug === fresh.slug ? fresh : i));
  };
  const busyBtn = async (btn, fn) => {
    btn.disabled = true;
    try { await fn(); } catch (err) { toast(err.message); draw(); }
  };

  $("#market-q").addEventListener("input", (e) => { filters.q = e.target.value; draw(); });
  $("#market-kind").addEventListener("change", (e) => { filters.kind = e.target.value; draw(); });
  $("#market-category").addEventListener("change", (e) => { filters.category = e.target.value; draw(); });
  $("#market-installed").addEventListener("change", (e) => {
    filters.onlyInstalled = e.target.checked; draw();
  });

  $("#market-grid").addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn || btn.disabled) return;
    if (btn.hasAttribute("data-market-plans")) { navigate("plans"); return; }
    const installSlug = btn.dataset.marketInstall;
    if (installSlug) {
      busyBtn(btn, async () => {
        const data = await api(
          `${API}/extensions/marketplace/${encodeURIComponent(installSlug)}/install`,
          { method: "POST", body: JSON.stringify({}) });
        replaceItem(data.item);
        if (data.created) { quota.used += 1; quota.remaining = Math.max(0, quota.remaining - 1); }
        toast(`${data.item.name} ${data.created ? "instalado" : "atualizado"}.`);
        draw();
      });
      return;
    }
    const toggleSlug = btn.dataset.marketToggle;
    if (toggleSlug) {
      const item = items.find((i) => i.slug === toggleSlug);
      busyBtn(btn, async () => {
        const data = await api(
          `${API}/extensions/marketplace/${encodeURIComponent(toggleSlug)}`,
          { method: "PATCH", body: JSON.stringify({ enabled: !item.enabled }) });
        replaceItem(data.item);
        toast(data.item.enabled ? `${data.item.name} ativado.` : `${data.item.name} desativado.`);
        draw();
      });
      return;
    }
    const removeSlug = btn.dataset.marketRemove;
    if (removeSlug) {
      const item = items.find((i) => i.slug === removeSlug);
      if (!confirm(`Remover "${item.name}" da sua conta?`)) return;
      busyBtn(btn, async () => {
        await api(`${API}/extensions/marketplace/${encodeURIComponent(removeSlug)}`,
          { method: "DELETE" });
        const fresh = await api(`${API}/extensions/marketplace/catalog`);
        items = fresh.items || items; quota = fresh.quota || quota;
        filters.onlyInstalled = true;
        const cb = $("#market-installed"); if (cb) cb.checked = true;
        toast(`${item.name} removido.`);
        draw();
      });
      return;
    }
    const useSlug = btn.dataset.marketUse;
    if (useSlug) {
      const panel = document.querySelector(
        `[data-use-panel="${CSS.escape(useSlug)}"]`);
      if (panel) {
        panel.hidden = !panel.hidden;
        btn.setAttribute("aria-expanded", String(!panel.hidden));
        panel.querySelector("input, textarea")?.focus();
      }
      return;
    }
    const renderSlug = btn.dataset.marketRender;
    if (renderSlug) {
      const item = items.find((i) => i.slug === renderSlug);
      const box = btn.closest(".marketplace-template");
      const variables = {};
      box.querySelectorAll("[data-market-var]").forEach((field) => {
        variables[field.dataset.marketVar] = field.value.trim();
      });
      busyBtn(btn, async () => {
        const data = await api(
          `${API}/extensions/${item.installation_id}/prompts/${encodeURIComponent(btn.dataset.templateId)}/render`,
          { method: "POST", body: JSON.stringify({ variables }) });
        renderedPrompts.set(`${renderSlug}:${btn.dataset.templateId}`, data.rendered);
        const pre = box.querySelector("[data-render-result]");
        pre.textContent = data.rendered;
        pre.hidden = false;
        box.querySelector("[data-market-send]").hidden = false;
        btn.disabled = false;
      });
      return;
    }
    const sendSlug = btn.dataset.marketSend;
    if (sendSlug) {
      const rendered = renderedPrompts.get(`${sendSlug}:${btn.dataset.templateId}`);
      if (rendered) newConversation(rendered).catch((err) => toast(err.message));
    }
  });

  $("#market-custom").addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn || btn.disabled) return;
    if (btn.dataset.customToggle) {
      busyBtn(btn, async () => {
        const data = await api(`${API}/extensions/${btn.dataset.customToggle}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: btn.dataset.enabled !== "1" }),
        });
        custom = custom.map((x) => (x.id === data.extension.id ? data.extension : x));
        draw();
      });
    } else if (btn.dataset.customRemove) {
      if (!confirm("Remover esta extensão da sua conta?")) return;
      busyBtn(btn, async () => {
        await api(`${API}/extensions/${btn.dataset.customRemove}`, { method: "DELETE" });
        custom = custom.filter((x) => String(x.id) !== btn.dataset.customRemove);
        quota.used = Math.max(0, quota.used - 1); quota.remaining += 1;
        toast("Extensão removida.");
        draw();
      });
    }
  });

  draw();
}

function capBadge(cap) {
  if (!cap) return "";
  return cap.status === "available"
    ? `<span class="badge completed">disponível</span>`
    : `<span class="badge failed">indisponível</span>`;
}
function capReason(cap) {
  return cap && cap.status !== "available" && cap.reason
    ? `<p class="muted small">${esc(cap.reason)}${cap.stage ? " Etapa: " + esc(cap.stage) : ""}</p>` : "";
}

async function renderStudios() {
  $("#content").innerHTML = stateBoxHtml("loading", "Carregando estúdios…");
  let caps = {};
  try {
    const data = await api(`${API}/capabilities`);
    caps = Object.fromEntries((data.capabilities || []).map((c) => [c.id, c]));
  } catch (err) { toast(err.message); }
  const dis = (id) => caps[id] && caps[id].status !== "available" ? "disabled" : "";
  $("#content").innerHTML = `
    <div class="page-head"><h2>Estúdios</h2></div>
    <p class="muted">Ferramentas de criação da Pandora Astra, ligadas às
      APIs reais. O que estiver indisponível mostra o motivo e a etapa.</p>
    <div class="studios-grid">
      <section class="panel-box" id="studio-image">
        <h3>Gerar imagem ${capBadge(caps.image)}</h3>
        <p class="muted small">PNG ultra-realista: GPT-6.3 dirige o prompt
          e o motor local gera na GPU A10. Rápido = FLUX.2 Klein 4B;
          qualidade máxima = Qwen-Image-2512 FP8; edição =
          Qwen-Image-Edit-2511 FP8 (envie uma imagem). Fallback SDXL é
          sempre rotulado no resultado.</p>
        ${capReason(caps.image)}
        <label class="field">Descrição da imagem
          <textarea id="img-prompt" rows="2" maxlength="2000"
            placeholder="Ex.: um farol roxo sobre o mar ao pôr do sol"></textarea></label>
        <label class="field">Motor
          <select id="img-mode">
            <option value="auto">Automático (qualidade / edição)</option>
            <option value="speed">Rápido · FLUX.2 Klein 4B</option>
            <option value="quality">Qualidade máxima · Qwen-Image-2512 FP8</option>
            <option value="edit">Edição · Qwen-Image-Edit-2511 FP8</option>
            <option value="sdxl">Fallback · SDXL</option>
          </select></label>
        <label class="field">Imagem para editar (opcional)
          <input id="img-edit-file" type="file" accept="image/png,image/jpeg,image/webp"></label>
        <label class="field">Tamanho
          <select id="img-size">
            <option value="1024x1024">Quadrada 1024×1024</option>
            <option value="1328x1328">Quadrada máxima 1328×1328 (Qwen)</option>
            <option value="1664x928">Horizontal máxima 1664×928 (Qwen)</option>
            <option value="928x1664">Vertical máxima 928×1664 (Qwen)</option>
            <option value="832x1216">Retrato 832×1216</option>
            <option value="1216x832">Paisagem 1216×832</option>
            <option value="768x1344">Vertical 9:16 · 768×1344</option>
            <option value="1344x768">Horizontal 16:9 · 1344×768</option>
          </select></label>
        <button class="btn btn-primary" id="img-generate" type="button" ${dis("image")}>Gerar imagem</button>
        ${jobProgressHtml("img-progress")}
        <div id="img-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-video">
        <h3>Criar vídeo ${capBadge(caps.video)}</h3>
        <p class="muted small">Vídeo IA: descreva e o GPT-6.3 escreve o
          roteiro, o SDXL gera as cenas na GPU e a montagem sai em
          1920×1080/1080×1920 com movimento e transições. Ou monte por
          slides de texto abaixo.</p>
        ${capReason(caps.video)}
        <label class="field">Descreva o vídeo (IA)
          <textarea id="vid-ai-prompt" rows="3" maxlength="2000"
            placeholder="Ex.: comercial de uma pizzaria artesanal, forno a lenha, queijo derretendo, família feliz"></textarea></label>
        <label class="field">Cenas
          <select id="vid-ai-scenes">
            <option value="3">3 cenas</option>
            <option value="5" selected>5 cenas</option>
            <option value="8">8 cenas</option>
          </select></label>
        <label class="field"><span><input id="vid-ai-narration" type="checkbox" checked>
          Narração por voz</span></label>
        <label class="field"><span><input id="vid-ai-captions" type="checkbox" checked>
          Legendas nas cenas</span></label>
        <button class="btn btn-primary" id="vid-ai-generate" type="button" ${dis("video")}>Gerar vídeo com IA</button>
        <hr>
        <p class="muted small"><strong>Wan2.2 (principal):</strong> clipe
          de movimento real ~5s em 720P/24fps, texto ou imagem de
          primeiro frame, dirigido pelo GPT-6.3 e gerado na GPU.
          Sem áudio. Se o Wan estiver indisponível, sai o vídeo IA
          atual acima, rotulado como fallback.</p>
        <label class="field">Descreva o clipe Wan2.2
          <textarea id="vid-wan-prompt" rows="3" maxlength="2000"
            placeholder="Ex.: uma raposa correndo na neve ao amanhecer, câmera acompanhando de lado"></textarea></label>
        <label class="field">Imagem de primeiro frame (opcional)
          <input id="vid-wan-image" type="file" accept="image/png,image/jpeg,image/webp"></label>
        <label class="field">Formato Wan2.2
          <select id="vid-wan-format">
            <option value="16:9">16:9 · 1280×704</option>
            <option value="9:16">9:16 · 704×1280</option>
          </select></label>
        <button class="btn btn-primary" id="vid-wan-generate" type="button" ${dis("video")}>Gerar clipe Wan2.2</button>
        <hr>
        <label class="field">Título
          <input id="vid-title" maxlength="120" value="Meu vídeo"></label>
        <label class="field">Slides (uma legenda por linha, máx. 30)
          <textarea id="vid-slides" rows="4" maxlength="4000"
            placeholder="Abertura&#10;O problema&#10;A solução"></textarea></label>
        <label class="field">Formato
          <select id="vid-format">
            <option value="16:9">16:9 (horizontal)</option>
            <option value="9:16">9:16 (vertical)</option>
            <option value="1:1">1:1 (quadrado)</option>
          </select></label>
        <label class="field">Narração (opcional, vira voz no vídeo)
          <textarea id="vid-narration" rows="2" maxlength="2000"></textarea></label>
        <button class="btn" id="vid-generate" type="button" ${dis("video")}>Criar vídeo de slides</button>
        ${jobProgressHtml("vid-progress")}
        <div id="vid-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-voice">
        <h3>Voz ${capBadge(caps.voice)}</h3>
        <p class="muted small">Texto vira áudio WAV real para baixar.</p>
        ${capReason(caps.voice)}
        <label class="field">Texto
          <textarea id="tts-text" rows="3" maxlength="2000"
            placeholder="Escreva o que a voz deve falar…"></textarea></label>
        <button class="btn btn-primary" id="tts-generate" type="button" ${dis("voice")}>Gerar voz</button>
        <div id="tts-result" class="studio-result"></div>
        <h4>Transcrever áudio ${capBadge(caps.transcribe)}</h4>
        ${capReason(caps.transcribe)}
        <label class="field">Arquivo de áudio
          <input id="stt-file" type="file" accept="audio/*"></label>
        <button class="btn" id="stt-send" type="button" ${dis("transcribe")}>Transcrever</button>
        <div id="stt-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-design">
        <h3>Canvas / Design ${capBadge(caps.design)}</h3>
        <p class="muted small">Editor visual, cartaz por descrição e
          exportação PNG/SVG/PDF.</p>
        ${capReason(caps.design)}
        <a class="btn btn-primary" href="/assets/canvas-editor.html"
           target="_blank" rel="noopener">Abrir editor Canvas</a>
        <label class="field">Cartaz por descrição (IA)
          <textarea id="poster-prompt" rows="2" maxlength="2000"
            placeholder="Ex.: cartaz de pizzaria com fundo escuro e letras douradas"></textarea></label>
        <button class="btn" id="poster-generate" type="button">Gerar cartaz</button>
        <div id="design-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-music">
        <h3>Música ${capBadge(caps.music)}</h3>
        <p class="muted small">${esc(caps.music?.description || "Música em WAV.")}</p>
        ${caps.music?.reason ? `<p class="muted small">${esc(caps.music.reason)}</p>` : ""}
        <label class="field">Descreva a música (IA)
          <textarea id="music-prompt" rows="2" maxlength="1000"
            placeholder="Ex.: funk brasileiro, guitarra, metais, 105 bpm, vocal masculino"></textarea></label>
        <label class="field">Letra (opcional; vazio = instrumental)
          <textarea id="music-lyrics" rows="3" maxlength="4000"
            placeholder="[verse]&#10;...&#10;[chorus]&#10;..."></textarea></label>
        <label class="field">Duração IA (segundos)
          <input id="music-duration" type="number" min="5" max="180" value="30"></label>
        <label class="field">Modo
          <select id="music-provider">
            <option value="auto">Automático (IA se instalada; senão procedural rotulado)</option>
            <option value="generative">Só IA generativa</option>
            <option value="procedural">Só procedural (código, não é IA)</option>
          </select></label>
        <label class="field">Estilo (procedural / base do prompt)
          <select id="music-style">
            <option value="pop">Pop</option><option value="lofi">Lo-fi</option>
            <option value="ambiente">Ambiente</option><option value="jazz">Jazz</option>
            <option value="classica">Clássica</option>
            <option value="eletronica">Eletrônica</option>
          </select></label>
        <button class="btn btn-primary" id="music-generate" type="button">Gerar música</button>
        <div id="music-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-3d">
        <h3>Estúdio 3D ${capBadge(caps.studio3d)}</h3>
        <p class="muted small">Cenas 3D editáveis, exportação GLTF/OBJ.</p>
        <a class="btn btn-primary" href="/assets/estudio-3d.html"
           target="_blank" rel="noopener">Abrir Estúdio 3D</a>
        <button class="btn" id="scene-default" type="button">Baixar cena de exemplo (GLTF)</button>
        <div id="scene-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-research">
        <h3>Pesquisa ${capBadge(caps.research)}</h3>
        <p class="muted small">Busca nos seus projetos, artefatos e
          memórias e monta um relatório com fontes.</p>
        ${caps.research?.web && !caps.research.web.configured
          ? `<p class="muted small">${esc(caps.research.web.message)}</p>` : ""}
        <label class="field">O que pesquisar
          <input id="research-query" maxlength="300"
            placeholder="Ex.: contrato, orçamento, jogo 3D…"></label>
        <button class="btn btn-primary" id="research-run" type="button">Pesquisar e gerar relatório</button>
        ${caps.research?.web?.configured ? `<button class="btn" id="research-web" type="button">Pesquisa web</button>` : ""}
        <div id="research-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-automation">
        <h3>Automações ${capBadge(caps.automation)}</h3>
        <p class="muted small">Uma automação gera o relatório/resumo de um
          documento seu — com a IA GPT-6.3 Astra quando configurada (se a
          IA falhar, o relatório avisa e usa resumo extrativo, sem fingir).
          Rode agora ou agende diário/semanal: o agendador do servidor
          executa sozinho e cada execução fica no histórico, com o
          relatório salvo em Artefatos. Consome a cota diária de
          automações do seu plano; falha reembolsa.</p>
        ${capReason(caps.automation)}
        <label class="field">Nome da automação
          <input id="auto-name" maxlength="160"
            placeholder="Ex.: Resumo semanal de vendas"></label>
        <label class="field">Documento de origem (seus artefatos)
          <select id="auto-source"><option value="">— colar texto abaixo —</option></select></label>
        <label class="field">…ou cole o texto do documento
          <textarea id="auto-text" rows="4" maxlength="50000"
            placeholder="Cole aqui o documento que a automação vai resumir/relatar"></textarea></label>
        <label class="field">Instrução (opcional)
          <input id="auto-instruction" maxlength="1000"
            placeholder="Ex.: destacar valores e prazos"></label>
        <label class="field">Agendamento
          <select id="auto-schedule">
            <option value="manual">Manual (só quando eu executar)</option>
            <option value="daily">Diário (automático)</option>
            <option value="weekly">Semanal (automático)</option>
          </select></label>
        <button class="btn btn-primary" id="auto-create" type="button">Criar automação</button>
        <div id="auto-list" class="studio-result"></div>
        <div id="auto-result" class="studio-result"></div>
      </section>

      <section class="panel-box flow-editor-panel" id="studio-flow">
        <h3>Flow / Agentes — editor visual ${capBadge(caps.flow)}</h3>
        <p class="muted small">Arraste os nós, ligue a saída de um na
          entrada do próximo e execute: as conexões definem a ordem das
          etapas (o número em cada nó). Execução sequencial, sem
          ramificação: a condição para o fluxo ou pula o próximo nó.
          Variáveis: <code>{{input}}</code>, <code>{{previous}}</code>,
          <code>{{steps.N}}</code>.</p>
        ${capReason(caps.flow)}
        <div class="fe-toolbar">
          <label class="field fe-grow">Nome do fluxo
            <input id="fe-name" maxlength="160" value="Meu fluxo"></label>
          <label class="field">Agendamento
            <select id="fe-schedule">
              <option value="manual">Manual</option>
              <option value="daily">Diário</option>
              <option value="weekly">Semanal</option>
            </select></label>
          <label class="field fe-grow">Fluxos salvos
            <select id="fe-saved"><option value="">— nenhum carregado —</option></select></label>
        </div>
        <div class="fe-actions">
          <button class="btn" id="fe-new" type="button">Novo</button>
          <button class="btn" id="fe-load" type="button">Carregar</button>
          <button class="btn" id="fe-save" type="button">Salvar</button>
          <button class="btn btn-danger" id="fe-delete" type="button">Excluir</button>
          <button class="btn btn-ghost" id="fe-layout" type="button">Organizar</button>
          <span class="muted small" id="fe-status" role="status"></span>
        </div>
        <div class="fe-palette" id="fe-palette" aria-label="Adicionar nó"></div>
        <div class="fe-canvas-wrap">
          <div class="fe-canvas" id="fe-canvas">
            <svg class="fe-edges" id="fe-edges" width="1600" height="900"
                 aria-hidden="true"></svg>
          </div>
        </div>
        <p class="muted small">Ligar: arraste do ponto de saída (direita do
          nó) até outro nó, ou toque no ponto e depois no nó de destino.
          Clique numa conexão ou nó e use Excluir seleção (ou tecla
          Delete). Setas do teclado movem o nó selecionado.</p>
        <div id="fe-inspector" class="fe-inspector"></div>
        <div class="fe-runbar">
          <label class="field fe-grow">Entrada do fluxo ({{input}})
            <input id="fe-input" maxlength="8000"
              placeholder="Ex.: gerar relatório mensal"></label>
          <button class="btn btn-primary" id="fe-run" type="button">Salvar e executar</button>
        </div>
        ${jobProgressHtml("flow-progress")}
        <div id="flow-result" class="studio-result"></div>
        <h4>Histórico de execuções deste fluxo</h4>
        <div id="flow-history" class="studio-result">
          <p class="muted small">Carregue ou salve um fluxo para ver o
            histórico (status, tempo e relatório de cada execução).</p>
        </div>
      </section>

      <section class="panel-box" id="studio-prompts">
        <h3>Biblioteca de prompts ${capBadge(caps.prompt_library)}</h3>
        <label class="field">Título
          <input id="prompt-title" maxlength="160"></label>
        <label class="field">Prompt
          <textarea id="prompt-content" rows="2" maxlength="8000"></textarea></label>
        <button class="btn btn-primary" id="prompt-save" type="button">Salvar prompt</button>
        <div id="prompt-list" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-office">
        <h3>Exportar Office ${capBadge(caps.office)}</h3>
        <p class="muted small">Documento avulso vira DOCX/XLSX/PPTX/PDF/CSV.
          Artefatos também têm botão DOCX na lista de Artefatos.</p>
        <label class="field">Título
          <input id="office-title" maxlength="160" value="Documento"></label>
        <label class="field">Conteúdo (Markdown ou texto)
          <textarea id="office-content" rows="4" maxlength="20000"
            placeholder="# Título&#10;Texto do documento…"></textarea></label>
        <label class="field">Formato
          <select id="office-format">
            <option value="docx">DOCX (Word)</option>
            <option value="xlsx">XLSX (Excel)</option>
            <option value="pptx">PPTX (PowerPoint)</option>
            <option value="pdf">PDF</option>
            <option value="csv">CSV</option>
          </select></label>
        <button class="btn btn-primary" id="office-export" type="button">Exportar e baixar</button>
        <div id="office-result" class="studio-result"></div>
      </section>
      <section class="panel-box" id="studio-workspaces">
        <h3>Workspaces</h3>
        <p class="muted small">Vários espaços de trabalho; projetos e
          conversas novos nascem no workspace ativo. Atalho: Ctrl+K.</p>
        <div id="ws-list" class="studio-result"></div>
        <label class="field">Novo workspace
          <input id="ws-name" maxlength="120" placeholder="Ex.: Cliente X"></label>
        <button class="btn btn-primary" id="ws-create" type="button">Criar e ativar</button>
      </section>

      <section class="panel-box" id="studio-local-ai">
        <h3>IA local</h3>
        <p class="muted small">Conecte um servidor de IA seu (Ollama/LM
          Studio, API compatível). A chave, se houver, vai só na requisição
          e nunca é guardada. Atenção: localhost aponta para o servidor
          da Astra, não para o seu PC; para o seu PC use o IP da rede.</p>
        <label class="field">Nome
          <input id="lai-name" maxlength="80" placeholder="Ex.: Meu Ollama" autocomplete="off"></label>
        <label class="field">Endereço base
          <input id="lai-url" maxlength="300" placeholder="Ex.: http://192.168.0.10:11434/v1" type="url" autocomplete="off"></label>
        <label class="field">Modelo padrão
          <input id="lai-model" maxlength="200" placeholder="Ex.: llama3.1" autocomplete="off"></label>
        <button class="btn btn-primary" id="lai-create" type="button">Cadastrar endpoint</button>
        <div id="lai-list" class="studio-result"></div>
        <label class="field">Conversar com o endpoint ativo
          <textarea id="lai-chat-text" rows="2" maxlength="4000"
            placeholder="Pergunte algo ao seu modelo local…"></textarea></label>
        <button class="btn" id="lai-chat" type="button">Enviar ao modelo local</button>
        <div id="lai-chat-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-extensions">
        <h3>Extensões</h3>
        <p class="muted small">Extensões declarativas com permissões
          aprovadas por você (sem código arbitrário no servidor).</p>
        <button class="btn btn-primary" id="ext-marketplace" type="button">Abrir Marketplace de agentes e extensões</button>
        <button class="btn" id="ext-example" type="button">Ver manifesto de exemplo</button>
        <button class="btn btn-primary" id="ext-install-example" type="button">Instalar exemplo</button>
        <label class="field">Manifesto JSON (instalar extensão sua)
          <textarea id="ext-manifest" rows="4" maxlength="20000"
            placeholder='{"id":"minha.ext","name":"Minha extensão","version":"1.0.0","permissions":[],"contributes":{"prompt_templates":[],"tools":[]}}'></textarea></label>
        <button class="btn" id="ext-install" type="button">Instalar do manifesto</button>
        <div id="ext-list" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-security">
        <h3>Segurança (MFA e e-mail)</h3>
        <div id="mfa-status" class="studio-result">
          <p class="muted small">Consultando estado…</p></div>
        <label class="field">Sua senha (para ativar/desativar MFA)
          <input id="mfa-password" type="password" autocomplete="current-password"></label>
        <label class="field">Código do autenticador
          <input id="mfa-code" maxlength="32" inputmode="numeric"></label>
        <div class="row-actions" style="flex-wrap:wrap">
          <button class="btn" id="mfa-setup" type="button">Configurar MFA (OWNER)</button>
          <button class="btn btn-primary" id="mfa-enable" type="button">Ativar MFA</button>
          <button class="btn" id="mfa-disable" type="button">Desativar</button>
          <button class="btn" id="email-resend" type="button">Reenviar verificação de e-mail</button>
        </div>
        <div id="mfa-result" class="studio-result"></div>
      </section>

      <section class="panel-box" id="studio-quality">
        <h3>Qualidade e performance</h3>
        <p class="muted small">Avaliação de qualidade dos seus projetos e,
          para o OWNER, performance/observabilidade do servidor.</p>
        <button class="btn btn-primary" id="quality-checks" type="button">Ver verificações de qualidade</button>
        <label class="field">Projeto para avaliar
          <select id="quality-project"></select></label>
        <div class="row-actions" style="flex-wrap:wrap">
          <button class="btn" id="quality-evaluate" type="button">Avaliar projeto</button>
          <button class="btn" id="quality-improve" type="button">Plano de melhoria automática</button>
          <button class="btn" id="quality-perf" type="button">Performance (OWNER)</button>
          <button class="btn" id="quality-alerts" type="button">Alertas (OWNER)</button>
          <button class="btn" id="backup-status" type="button">Backup (OWNER)</button>
        </div>
        <div id="quality-result" class="studio-result"></div>
      </section>
    </div>`;

  const busy = async (btn, fn) => {
    btn.disabled = true;
    try { await fn(); } catch (err) { toast(err.message); }
    finally { btn.disabled = false; }
  };

  $("#img-generate").addEventListener("click", (e) => busy(e.target, async () => {
    const prompt = $("#img-prompt").value.trim();
    if (!prompt) throw new Error("Descreva a imagem.");
    // Direção GPT-6.3 roda antes de enfileirar (até ~30s): o timeout
    // padrão de 20s abortava a chamada e a imagem "não gerava".
    const mode = $("#img-mode").value;
    const editFile = $("#img-edit-file").files?.[0];
    let job;
    if (editFile) {
      const form = new FormData();
      form.append("file", editFile);
      form.append("prompt", prompt);
      form.append("mode", mode === "auto" || mode === "quality" ? "edit" : mode);
      form.append("size", $("#img-size").value);
      job = await apiForm(`${API}/images/edit`, form);
    } else {
      if (mode === "edit") throw new Error("Escolha uma imagem para editar.");
      job = await api(`${API}/images/generate`, {
        method: "POST",
        signal: AbortSignal.timeout(90000),
        body: JSON.stringify({ prompt, size: $("#img-size").value, mode }),
      });
    }
    showJobProgress("img-progress", job);
    const done = await pollJob(job.poll_url,
      (j) => showJobProgress("img-progress", j));
    const img = done.result?.image || {};
    const res = img.resources || {};
    const engineNote = img.engine_label
      ? `${esc(img.engine_label)}${img.fallback ? " (fallback rotulado)" : ""} · `
      : "";
    const upscaleNote = `<p class="muted small">${engineNote}${img.width}×${img.height}`
      + (img.upscale?.applied ? ` · ${esc(img.upscale.method)}${img.upscale.ai_upscale ? " (IA)" : " (não é IA)"} sobre ${img.upscale.original_width}×${img.upscale.original_height}` : "")
      + (res.vram_peak_mb ? ` · VRAM pico ${(res.vram_peak_mb / 1024).toFixed(1)}/${res.vram_total_mb ? (res.vram_total_mb / 1024).toFixed(0) : "?"} GB` : "")
      + (res.worker_rss_mb ? ` · RAM worker ${(res.worker_rss_mb / 1024).toFixed(1)} GB` : "")
      + (res.model_cached ? " · modelo em cache" : "") + "</p>";
    $("#img-result").innerHTML = `
      <img class="studio-img" src="${API}/images/jobs/${done.id}/file.png"
           alt="${esc(prompt)}">
      ${upscaleNote}
      <a class="btn btn-primary" href="${API}/images/jobs/${done.id}/download.png">Baixar PNG</a>`;
    toast("Imagem pronta.");
  }));

  const showVideoResult = (done) => {
    const r = done.result || {};
    const url = r.download_url;
    const notes = [
      r.script_source ? `Roteiro: ${r.script_source === "gpt-6.3" ? "GPT-6.3" : "reserva (sem IA)"}` : "",
      r.montage ? `Montagem: ${r.montage}` : "",
      r.video_encoder ? `Encoder: ${r.video_encoder} (${r.encoder_hardware || ""})` : "",
      r.resources?.vram_peak_mb
        ? `GPU ${r.resources.gpu || ""} · VRAM pico ${(r.resources.vram_peak_mb / 1024).toFixed(1)}/${r.resources.vram_total_mb ? (r.resources.vram_total_mb / 1024).toFixed(0) : "?"} GB · batch ${r.resources.batch_size || "-"} · RAM worker ${r.resources.worker_rss_mb ? (r.resources.worker_rss_mb / 1024).toFixed(1) + " GB" : "-"}${r.resources.model_cached ? " · modelo em cache" : ""}`
        : "",
      r.label ? `Motor: ${r.label}` : "",
      r.mode ? `Modo: ${r.mode === "i2v" ? "imagem→vídeo" : "texto→vídeo"} · ${r.width || ""}×${r.height || ""} · ${r.frames || ""} frames/${r.fps || ""}fps · ${r.steps || ""} steps` : "",
      r.director_source ? `Direção: ${r.director_source === "gpt-6.3" ? "GPT-6.3" : "reserva (sem IA)"}` : "",
      r.audio_note || "",
      r.wan_fallback_reason ? `Fallback (Wan2.2 não gerou): ${r.wan_fallback_reason}` : "",
      r.director_fallback_reason || "",
      r.script_fallback_reason || "", r.montage_fallback_reason || "",
      r.narration_fallback_reason || "", r.caption_fallback_reason || "",
      r.encoder_fallback_reason || "",
    ].filter(Boolean);
    $("#vid-result").innerHTML = url
      ? `<video class="studio-img" controls src="${esc(url)}"></video>
         ${notes.map((n) => `<p class="muted small">${esc(n)}</p>`).join("")}
         <a class="btn btn-primary" href="${esc(url)}">Baixar MP4</a>`
      : `<p class="muted">Vídeo pronto em Artefatos.</p>`;
  };

  $("#vid-ai-generate").addEventListener("click", (e) => busy(e.target, async () => {
    const prompt = $("#vid-ai-prompt").value.trim();
    if (prompt.length < 3) throw new Error("Descreva o vídeo que você quer.");
    const job = await api(`${API}/media/video-ai`, {
      method: "POST",
      signal: AbortSignal.timeout(60000),
      body: JSON.stringify({
        prompt,
        title: $("#vid-title").value.trim() === "Meu vídeo"
          ? "" : $("#vid-title").value.trim(),
        format: $("#vid-format").value,
        scenes: Number($("#vid-ai-scenes").value) || 5,
        narration: $("#vid-ai-narration").checked,
        captions: $("#vid-ai-captions").checked,
      }),
    });
    if (job.sdxl_available === false) {
      toast("GPU de imagem indisponível: cenas procedurais rotuladas.");
    }
    showJobProgress("vid-progress", job);
    const done = await pollJob(job.poll_url,
      (j) => showJobProgress("vid-progress", j), 30 * 60 * 1000);
    showVideoResult(done);
    toast("Vídeo IA pronto.");
  }));

  $("#vid-wan-generate").addEventListener("click", (e) => busy(e.target, async () => {
    const prompt = $("#vid-wan-prompt").value.trim();
    if (prompt.length < 3) throw new Error("Descreva o clipe Wan2.2.");
    let imageBase64 = null;
    const file = $("#vid-wan-image").files[0];
    if (file) {
      if (file.size > 8 * 1024 * 1024) throw new Error("Imagem acima de 8 MB.");
      imageBase64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error("Não consegui ler a imagem."));
        reader.readAsDataURL(file);
      });
    }
    const job = await api(`${API}/media/video-wan`, {
      method: "POST",
      signal: AbortSignal.timeout(60000),
      body: JSON.stringify({
        prompt,
        title: $("#vid-title").value.trim() === "Meu vídeo"
          ? "" : $("#vid-title").value.trim(),
        format: $("#vid-wan-format").value,
        provider: "auto",
        image_base64: imageBase64,
        narration: $("#vid-ai-narration").checked,
        captions: $("#vid-ai-captions").checked,
      }),
    });
    if (job.wan_available === false) {
      toast("Wan2.2 indisponível: vídeo IA atual como fallback rotulado.");
    }
    showJobProgress("vid-progress", job);
    const done = await pollJob(job.poll_url,
      (j) => showJobProgress("vid-progress", j), 90 * 60 * 1000);
    showVideoResult(done);
    toast(done.result?.provider === "wan2.2-ti2v-5b"
      ? "Clipe Wan2.2 pronto." : "Vídeo pronto (fallback rotulado).");
  }));

  $("#vid-generate").addEventListener("click", (e) => busy(e.target, async () => {
    let lines = $("#vid-slides").value.split("\n").map((s) => s.trim()).filter(Boolean);
    if (!lines.length) throw new Error("Escreva pelo menos um slide.");
    if (lines.length > 30) {
      toast("Máximo de 30 slides: usando os 30 primeiros.");
      lines = lines.slice(0, 30);
    }
    const job = await api(`${API}/media/video`, {
      method: "POST",
      // Direção GPT-6.3 síncrona no servidor (até ~30s) > timeout 20s.
      signal: AbortSignal.timeout(90000),
      body: JSON.stringify({
        title: $("#vid-title").value.trim() || "Meu vídeo",
        format: $("#vid-format").value,
        slides: lines.map((caption) => ({
          caption: caption.slice(0, 2000), seconds: 3 })),
        narration_text: $("#vid-narration").value.trim().slice(0, 2000),
      }),
    });
    showJobProgress("vid-progress", job);
    const done = await pollJob(job.poll_url,
      (j) => showJobProgress("vid-progress", j));
    showVideoResult(done);
    toast("Vídeo pronto.");
  }));

  $("#tts-generate").addEventListener("click", (e) => busy(e.target, async () => {
    const text = $("#tts-text").value.trim();
    if (!text) throw new Error("Escreva o texto da voz.");
    const resp = await fetch(`${API}/media/tts`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => null);
      throw new Error(data?.error?.message || `Erro HTTP ${resp.status}`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    $("#tts-result").innerHTML =
      `<audio controls src="${url}"></audio>
       <a class="btn btn-primary" href="${url}" download="voz.wav">Baixar WAV</a>`;
  }));

  $("#stt-send").addEventListener("click", (e) => busy(e.target, async () => {
    const file = $("#stt-file").files[0];
    if (!file) throw new Error("Escolha um arquivo de áudio.");
    const form = new FormData();
    form.append("file", file);
    const data = await apiForm(`${API}/media/transcribe`, form);
    $("#stt-result").innerHTML =
      `<p>${esc(data.text || data.transcript || JSON.stringify(data))}</p>`;
  }));

  $("#poster-generate").addEventListener("click", (e) => busy(e.target, async () => {
    const prompt = $("#poster-prompt").value.trim();
    if (prompt.length < 3) throw new Error("Descreva o cartaz.");
    const data = await api(`${API}/design/generate-poster`, {
      method: "POST", body: JSON.stringify({ prompt }),
    });
    const design = data.design || data;
    $("#design-result").innerHTML = `
      <p>Cartaz criado: <strong>${esc(design.name || "Design")}</strong></p>
      <a class="btn btn-primary"
         href="${API}/design/designs/${design.id}/export?format=png">Baixar PNG</a>
      <a class="btn" href="/assets/canvas-editor.html" target="_blank"
         rel="noopener">Editar no Canvas</a>`;
  }));

  $("#music-generate").addEventListener("click", (e) => busy(e.target, async () => {
    let data = await api(`${API}/music/generate`, {
      method: "POST",
      body: JSON.stringify({
        provider: $("#music-provider").value,
        prompt: $("#music-prompt").value.trim(),
        lyrics: $("#music-lyrics").value.trim(),
        duration_seconds: Number($("#music-duration").value) || 30,
        style: $("#music-style").value, bars: 8,
      }),
    });
    // Job assíncrono (ACE-Step leva minutos): polling com progresso real.
    while (data.poll_url && !["completed", "failed", "cancelled"].includes(data.status)) {
      $("#music-result").innerHTML = `
        <p>${esc(data.stage || "Gerando música…")} — ${data.progress || 0}%</p>
        <progress max="100" value="${data.progress || 0}" style="width:100%"></progress>
        <p class="muted small">Pode fechar esta tela: a faixa fica em Música quando concluir.</p>`;
      await new Promise((r) => setTimeout(r, 2000));
      data = await api(data.poll_url);
    }
    if (data.status === "failed") throw new Error(data.error || "Falha na geração de música.");
    data = data.result || data;
    const track = data.track || data;
    const url = `${API}/music/tracks/${track.id}/download`;
    $("#music-result").innerHTML = `
      <p><strong>${esc(track.title || "Faixa")}</strong>
        <span class="muted small">${esc(data.label || track.label || "")}</span></p>
      ${data.fallback_reason ? `<p class="muted small">Fallback procedural: ${esc(data.fallback_reason)}</p>` : ""}
      <audio controls src="${url}"></audio>
      <a class="btn btn-primary" href="${url}">Baixar WAV</a>`;
  }));

  $("#scene-default").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/studio3d/default-scene`);
    const resp = await fetch(`${API}/studio3d/export`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({ scene: data.scene, format: "gltf" }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => null);
      throw new Error(err?.error?.message || `Erro HTTP ${resp.status}`);
    }
    const url = URL.createObjectURL(await resp.blob());
    $("#scene-result").innerHTML =
      `<a class="btn btn-primary" href="${url}" download="cena-3d.gltf">Baixar GLTF</a>`;
  }));

  $("#research-run").addEventListener("click", (e) => busy(e.target, async () => {
    const query = $("#research-query").value.trim();
    if (query.length < 2) throw new Error("Escreva o que pesquisar.");
    const data = await api(`${API}/research/report`, {
      method: "POST", body: JSON.stringify({ query }),
    });
    $("#research-result").innerHTML = `
      <p><strong>${esc(data.title || "Relatório")}</strong> ·
        ${data.total_matches ?? 0} resultado(s) em
        ${data.documents_scanned ?? 0} documento(s).</p>
      <pre class="studio-pre">${esc((data.markdown || "").slice(0, 4000))}</pre>
      ${data.artifact ? `<button class="btn" id="research-artifact"
        type="button">Abrir relatório em Artefatos</button>` : ""}`;
    $("#research-artifact")?.addEventListener("click", () =>
      navigate("artifact", { artifactId: data.artifact.id }));
  }));

  $("#research-web")?.addEventListener("click", (e) => busy(e.target, async () => {
    const query = $("#research-query").value.trim();
    if (query.length < 2) throw new Error("Escreva o que pesquisar.");
    const data = await api(`${API}/research/web-search`, {
      method: "POST", body: JSON.stringify({ query }) });
    $("#research-result").innerHTML = (data.results || []).map((r) =>
      `<p><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a><br>${esc(r.snippet || "")}</p>`).join("")
      || "<p>Nenhum resultado.</p>";
  }));
  /* ---------- Editor visual de Flow (arrastar e conectar) ----------
     Nós reais do backend: ai_prompt, document, automation,
     condition_contains, wait. Conexões (edges) definem a ordem de
     execução; o backend valida (ciclo/duplicada = 422) e aplica as
     cotas flow_run/ai_message/automation_run de sempre. */
  const FE_TYPES = {
    ai_prompt: { label: "IA / chat", icon: "✦" },
    document: { label: "Documento", icon: "▤" },
    automation: { label: "Automação", icon: "⚙" },
    condition_contains: { label: "Condição", icon: "◇" },
    wait: { label: "Espera", icon: "◷" },
  };
  const FE_MODES = ["flash", "economy", "balanced", "pro", "ultra", "auto"];
  const fe = { id: null, nodes: [], edges: [], selected: null,
               selectedEdge: -1, pendingFrom: null, counter: 0,
               automations: [], availability: {}, dirty: false };
  const feCanvas = $("#fe-canvas");
  const feNode = (id) => fe.nodes.find((n) => n.id === id);
  const feStatus = (msg) => { $("#fe-status").textContent = msg; };

  function feDefaults(type) {
    const base = { id: `n${++fe.counter}_${Date.now().toString(36)}`,
                   type, name: FE_TYPES[type].label,
                   x: 40 + (fe.nodes.length % 4) * 230,
                   y: 60 + Math.floor(fe.nodes.length / 4) * 150 };
    if (type === "ai_prompt")
      return { ...base, prompt: "Responda sobre: {{input}}",
               mode: "balanced" };
    if (type === "document")
      return { ...base, title: "Resultado", template: "{{previous}}" };
    if (type === "automation")
      return { ...base,
               automation_id: fe.automations[0]?.id || null };
    if (type === "condition_contains")
      return { ...base, text: "{{previous}}", contains: "sim",
               case_sensitive: false, on_false: "stop" };
    return { ...base, seconds: 5 };
  }
  function feOrder() {
    // Mesma ordenação topológica estável do backend.
    const preds = new Map(fe.nodes.map((n) => [n.id, new Set()]));
    fe.edges.forEach((e) => preds.get(e.to)?.add(e.from));
    const done = new Set(), ordered = [], pending = [...fe.nodes];
    while (pending.length) {
      const ready = pending.filter((n) =>
        [...preds.get(n.id)].every((p) => done.has(p)));
      if (!ready.length) return fe.nodes; // ciclo: backend rejeita
      ordered.push(ready[0]); done.add(ready[0].id);
      pending.splice(pending.indexOf(ready[0]), 1);
    }
    return ordered;
  }
  function feWouldCycle(from, to) {
    const next = new Map(fe.nodes.map((n) => [n.id, []]));
    fe.edges.forEach((e) => next.get(e.from)?.push(e.to));
    const seen = new Set(), stack = [to];
    while (stack.length) {
      const cur = stack.pop();
      if (cur === from) return true;
      if (seen.has(cur)) continue;
      seen.add(cur); stack.push(...(next.get(cur) || []));
    }
    return false;
  }
  function feSummary(node) {
    if (node.type === "ai_prompt") return node.prompt || "";
    if (node.type === "document") return node.title || "";
    if (node.type === "automation") {
      const a = fe.automations.find((x) => x.id === node.automation_id);
      return a ? a.name : "escolha uma automação";
    }
    if (node.type === "condition_contains")
      return `contém “${node.contains || ""}”`;
    return `${node.seconds ?? 0}s`;
  }
  function feEdgePath(a, b) {
    const x1 = a.x + 190, y1 = a.y + 34, x2 = b.x, y2 = b.y + 34;
    const bend = Math.max(40, Math.abs(x2 - x1) / 2);
    return `M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`;
  }
  function feRenderEdges(temp) {
    const svg = $("#fe-edges");
    svg.innerHTML = fe.edges.map((e, i) => {
      const a = feNode(e.from), b = feNode(e.to);
      if (!a || !b) return "";
      return `<path class="fe-edge${i === fe.selectedEdge ? " selected" : ""}"
        data-edge="${i}" d="${feEdgePath(a, b)}"></path>`;
    }).join("") + (temp
      ? `<path class="fe-edge temp" d="${temp}"></path>` : "");
    svg.querySelectorAll("[data-edge]").forEach((p) =>
      p.addEventListener("click", (ev) => {
        ev.stopPropagation();
        fe.selectedEdge = Number(p.dataset.edge);
        fe.selected = null; feRender();
      }));
  }
  function feRender() {
    feCanvas.querySelectorAll(".fe-node").forEach((el) => el.remove());
    const order = feOrder();
    const stepOf = new Map(order.map((n, i) => [n.id, i + 1]));
    fe.nodes.forEach((node) => {
      const el = document.createElement("div");
      el.className = "fe-node" +
        (node.id === fe.selected ? " selected" : "") +
        (node.id === fe.pendingFrom ? " pending" : "") +
        (node.runState ? ` run-${node.runState}` : "");
      el.dataset.nodeId = node.id;
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      el.setAttribute("aria-label",
        `Etapa ${stepOf.get(node.id)}: ${node.name}`);
      el.style.left = node.x + "px"; el.style.top = node.y + "px";
      el.innerHTML = `
        <span class="fe-port fe-port-in" title="Entrada"></span>
        <div class="fe-node-head">
          <span class="fe-step">${stepOf.get(node.id)}</span>
          <span class="fe-node-type">${FE_TYPES[node.type].icon}
            ${esc(FE_TYPES[node.type].label)}</span>
        </div>
        <div class="fe-node-name">${esc(node.name)}</div>
        <div class="fe-node-summary">${esc(feSummary(node).slice(0, 80))}</div>
        <span class="fe-port fe-port-out" title="Saída: arraste para ligar"></span>`;
      feCanvas.appendChild(el);
      feBindNode(el, node);
    });
    feRenderEdges();
    feRenderInspector();
  }
  function feSelect(id) {
    fe.selected = id; fe.selectedEdge = -1; feRender();
    feCanvas.querySelector(`[data-node-id="${id}"]`)?.focus();
  }
  function feConnect(from, to) {
    if (from === to) return toast("Um nó não pode ligar nele mesmo.");
    if (fe.edges.some((e) => e.from === from && e.to === to))
      return toast("Essa conexão já existe.");
    if (feWouldCycle(from, to))
      return toast("Essa ligação criaria um ciclo; o fluxo é sequencial.");
    fe.edges.push({ from, to });
    fe.dirty = true; fe.pendingFrom = null;
    feStatus("Conexão criada (não salvo).");
    feRender();
  }
  function feBindNode(el, node) {
    el.addEventListener("click", (ev) => {
      if (ev.target.classList.contains("fe-port-out")) return;
      if (fe.pendingFrom && fe.pendingFrom !== node.id) {
        feConnect(fe.pendingFrom, node.id); return;
      }
      feSelect(node.id);
    });
    el.addEventListener("keydown", (ev) => {
      const step = ev.shiftKey ? 20 : 5;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0],
                      ArrowUp: [0, -step], ArrowDown: [0, step] };
      if (moves[ev.key]) {
        ev.preventDefault();
        node.x = Math.max(0, Math.min(1400, node.x + moves[ev.key][0]));
        node.y = Math.max(0, Math.min(820, node.y + moves[ev.key][1]));
        fe.dirty = true; feRender();
        feCanvas.querySelector(`[data-node-id="${node.id}"]`)?.focus();
      }
    });
    el.addEventListener("pointerdown", (ev) => {
      if (ev.target.classList.contains("fe-port-out")) {
        ev.preventDefault(); ev.stopPropagation();
        feStartConnect(ev, node); return;
      }
      if (ev.button !== 0 && ev.pointerType === "mouse") return;
      const startX = ev.clientX - node.x, startY = ev.clientY - node.y;
      let moved = false;
      const move = (e2) => {
        const nx = Math.max(0, Math.min(1400, e2.clientX - startX));
        const ny = Math.max(0, Math.min(820, e2.clientY - startY));
        if (Math.abs(nx - node.x) + Math.abs(ny - node.y) > 2) moved = true;
        node.x = nx; node.y = ny;
        el.style.left = nx + "px"; el.style.top = ny + "px";
        feRenderEdges();
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
        if (moved) { fe.dirty = true; feStatus("Posição alterada (não salvo)."); }
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    });
  }
  function feStartConnect(ev, node) {
    const rect = feCanvas.getBoundingClientRect();
    const toCanvas = (e2) => ({ x: e2.clientX - rect.left,
                                y: e2.clientY - rect.top });
    let dragged = false;
    const move = (e2) => {
      dragged = true;
      const p = toCanvas(e2);
      feRenderEdges(feEdgePath(node, { x: p.x, y: p.y - 34 }));
    };
    const up = (e2) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      feRenderEdges();
      const target = document.elementFromPoint(e2.clientX, e2.clientY)
        ?.closest?.(".fe-node");
      if (target && target.dataset.nodeId !== node.id) {
        feConnect(node.id, target.dataset.nodeId);
      } else if (!dragged) {
        fe.pendingFrom = fe.pendingFrom === node.id ? null : node.id;
        feStatus(fe.pendingFrom
          ? "Agora toque no nó de destino para ligar." : "");
        feRender();
      }
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }
  function feField(label, inner) {
    return `<label class="field">${label}${inner}</label>`;
  }
  function feRenderInspector() {
    const box = $("#fe-inspector");
    const node = feNode(fe.selected);
    if (fe.selectedEdge >= 0 && fe.edges[fe.selectedEdge]) {
      const e = fe.edges[fe.selectedEdge];
      box.innerHTML = `<p class="muted small">Conexão:
        <strong>${esc(feNode(e.from)?.name || e.from)}</strong> →
        <strong>${esc(feNode(e.to)?.name || e.to)}</strong></p>
        <button class="btn btn-danger" id="fe-del-selection"
          type="button">Excluir conexão</button>`;
    } else if (!node) {
      box.innerHTML = `<p class="muted small">Selecione um nó para editar
        os campos dele, ou adicione um nó na paleta acima.</p>`;
      return;
    } else {
      let fields = feField("Nome da etapa",
        `<input data-fe="name" maxlength="120" value="${esc(node.name)}">`);
      if (node.type === "ai_prompt") {
        fields += feField("Prompt (use {{input}} / {{previous}})",
          `<textarea data-fe="prompt" rows="3" maxlength="8000">${esc(node.prompt || "")}</textarea>`);
        fields += feField("Modo da IA",
          `<select data-fe="mode">${FE_MODES.map((m) =>
            `<option value="${m}"${m === node.mode ? " selected" : ""}>${m}</option>`).join("")}</select>`);
      } else if (node.type === "document") {
        fields += feField("Título do documento",
          `<input data-fe="title" maxlength="160" value="${esc(node.title || "")}">`);
        fields += feField("Conteúdo (template)",
          `<textarea data-fe="template" rows="3" maxlength="50000">${esc(node.template || "")}</textarea>`);
      } else if (node.type === "automation") {
        fields += fe.automations.length
          ? feField("Automação existente",
              `<select data-fe="automation_id">${fe.automations.map((a) =>
                `<option value="${a.id}"${a.id === node.automation_id ? " selected" : ""}>${esc(a.name)}</option>`).join("")}</select>`)
          : `<p class="muted small">Você ainda não tem automações.
             Crie uma na área de Automações para usar este nó.</p>`;
      } else if (node.type === "condition_contains") {
        fields += feField("Texto a testar",
          `<input data-fe="text" maxlength="8000" value="${esc(node.text || "{{previous}}")}">`);
        fields += feField("Contém o trecho",
          `<input data-fe="contains" maxlength="500" value="${esc(node.contains || "")}">`);
        fields += feField("Se não contiver",
          `<select data-fe="on_false">
             <option value="stop"${node.on_false === "stop" ? " selected" : ""}>Parar o fluxo aqui</option>
             <option value="skip_next"${node.on_false === "skip_next" ? " selected" : ""}>Pular o próximo nó</option>
           </select>`);
        fields += `<label class="field fe-check">
          <input type="checkbox" data-fe="case_sensitive"
            ${node.case_sensitive ? "checked" : ""}>
          Diferenciar maiúsculas/minúsculas</label>`;
      } else if (node.type === "wait") {
        fields += feField("Esperar (segundos, 0–3600)",
          `<input data-fe="seconds" type="number" min="0" max="3600"
             step="any" value="${esc(node.seconds ?? 0)}">`);
      }
      box.innerHTML = `<h4>${esc(FE_TYPES[node.type].label)} —
          ${esc(node.name)}</h4><div class="fe-inspector-grid">${fields}</div>
        <div class="fe-actions">
          <button class="btn" id="fe-duplicate" type="button">Duplicar nó</button>
          <button class="btn btn-danger" id="fe-del-selection"
            type="button">Excluir nó</button>
        </div>`;
      box.querySelectorAll("[data-fe]").forEach((input) =>
        input.addEventListener("input", () => {
          const key = input.dataset.fe;
          node[key] = input.type === "checkbox" ? input.checked
            : key === "seconds" ? Number(input.value)
            : key === "automation_id" ? Number(input.value)
            : input.value;
          fe.dirty = true;
          const el = feCanvas.querySelector(
            `[data-node-id="${node.id}"] .fe-node-summary`);
          if (el) el.textContent = feSummary(node).slice(0, 80);
          const nameEl = feCanvas.querySelector(
            `[data-node-id="${node.id}"] .fe-node-name`);
          if (nameEl) nameEl.textContent = node.name;
        }));
      $("#fe-duplicate")?.addEventListener("click", () => {
        const copy = JSON.parse(JSON.stringify(node));
        copy.id = `n${++fe.counter}_${Date.now().toString(36)}`;
        copy.name = (node.name + " (cópia)").slice(0, 120);
        copy.x = Math.min(1400, node.x + 40);
        copy.y = Math.min(820, node.y + 90);
        delete copy.runState;
        fe.nodes.push(copy); fe.dirty = true; feSelect(copy.id);
      });
    }
    $("#fe-del-selection")?.addEventListener("click", feDeleteSelection);
  }
  function feDeleteSelection() {
    if (fe.selectedEdge >= 0) {
      fe.edges.splice(fe.selectedEdge, 1);
      fe.selectedEdge = -1;
    } else if (fe.selected) {
      fe.edges = fe.edges.filter((e) =>
        e.from !== fe.selected && e.to !== fe.selected);
      fe.nodes = fe.nodes.filter((n) => n.id !== fe.selected);
      fe.selected = null;
    } else return;
    fe.dirty = true; feStatus("Excluído (não salvo)."); feRender();
  }
  feCanvas.addEventListener("click", (ev) => {
    if (ev.target === feCanvas || ev.target.id === "fe-edges") {
      fe.selected = null; fe.selectedEdge = -1; fe.pendingFrom = null;
      feRender();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (!document.body.contains(feCanvas)) return;
    if ((ev.key === "Delete" || ev.key === "Backspace") &&
        !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")) {
      ev.preventDefault(); feDeleteSelection();
    }
  });
  function feDefinition() {
    if (!fe.nodes.length)
      throw new Error("Adicione ao menos um nó ao fluxo.");
    const bad = fe.nodes.find((n) =>
      n.type === "automation" && !n.automation_id);
    if (bad) throw new Error(
      `A etapa “${bad.name}” precisa de uma automação existente.`);
    return {
      schedule: $("#fe-schedule").value,
      edges: fe.edges.map((e) => ({ from: e.from, to: e.to })),
      nodes: fe.nodes.map((n) => {
        const { runState, ...clean } = n;
        return clean;
      }),
    };
  }
  async function feSave() {
    const payload = { name: $("#fe-name").value.trim() || "Meu fluxo",
                      definition: feDefinition() };
    const saved = fe.id
      ? await api(`${API}/flows/${fe.id}`,
          { method: "PUT", body: JSON.stringify(payload) })
      : await api(`${API}/flows`,
          { method: "POST", body: JSON.stringify(payload) });
    fe.id = saved.id; fe.dirty = false;
    feApplyDefinition(saved.definition, saved.name);
    feStatus(`Salvo às ${new Date().toLocaleTimeString("pt-BR")}.`);
    await feRefreshSaved();
    $("#fe-saved").value = String(saved.id);
    feLoadHistory();
    return saved;
  }
  function feApplyDefinition(definition, name) {
    if (name) $("#fe-name").value = name;
    $("#fe-schedule").value = definition.schedule || "manual";
    fe.nodes = (definition.nodes || []).map((n, i) => ({
      ...n,
      id: n.id || `n${i + 1}`,
      x: typeof n.x === "number" ? n.x : 40 + (i % 4) * 230,
      y: typeof n.y === "number" ? n.y : 60 + Math.floor(i / 4) * 150,
    }));
    fe.edges = (definition.edges || []).filter((e) =>
      feNode(e.from) && feNode(e.to));
    if (!fe.edges.length && fe.nodes.length > 1) {
      // Fluxo antigo sem conexões: mostra a cadeia da ordem salva.
      fe.edges = fe.nodes.slice(1).map((n, i) =>
        ({ from: fe.nodes[i].id, to: n.id }));
    }
    fe.selected = null; fe.selectedEdge = -1; fe.pendingFrom = null;
    feRender();
  }
  async function feRefreshSaved() {
    try {
      const data = await api(`${API}/flows`);
      const flows = data.flows || [];
      $("#fe-saved").innerHTML =
        `<option value="">— ${flows.length} fluxo(s) salvo(s) —</option>` +
        flows.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`)
          .join("");
      if (fe.id) $("#fe-saved").value = String(fe.id);
    } catch (err) { feStatus(err.message); }
  }
  function feNew() {
    fe.id = null; fe.dirty = false;
    $("#fe-name").value = "Meu fluxo";
    const ai = feDefaults("ai_prompt");
    ai.x = 40; ai.y = 80;
    const doc = feDefaults("document");
    doc.x = 320; doc.y = 80;
    fe.nodes = [ai, doc];
    fe.edges = [{ from: ai.id, to: doc.id }];
    fe.selected = ai.id; fe.selectedEdge = -1;
    feStatus("Novo fluxo (não salvo).");
    feRender();
  }
  $("#fe-new").addEventListener("click", feNew);
  $("#fe-save").addEventListener("click", (e) =>
    busy(e.target, async () => { await feSave(); toast("Fluxo salvo."); }));
  $("#fe-load").addEventListener("click", (e) => busy(e.target, async () => {
    const id = $("#fe-saved").value;
    if (!id) throw new Error("Escolha um fluxo salvo para carregar.");
    const flow = await api(`${API}/flows/${id}`);
    fe.id = flow.id; fe.dirty = false;
    feApplyDefinition(flow.definition, flow.name);
    feStatus(`Carregado: ${flow.name}`);
    feLoadHistory();
  }));
  $("#fe-delete").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const id = fe.id || $("#fe-saved").value;
      if (!id) throw new Error("Nenhum fluxo salvo selecionado.");
      if (!confirm("Excluir este fluxo salvo?")) return;
      await api(`${API}/flows/${id}`, { method: "DELETE" });
      feNew(); await feRefreshSaved();
      toast("Fluxo excluído.");
    }));
  $("#fe-layout").addEventListener("click", () => {
    feOrder().forEach((node, i) => {
      node.x = 40 + (i % 4) * 260;
      node.y = 60 + Math.floor(i / 4) * 170;
    });
    fe.dirty = true; feRender();
  });
  const FE_STATUS_PT = { completed: "✓ concluída", failed: "✕ falhou",
    skipped: "— pulada", running: "… executando", queued: "… na fila" };
  const feDuration = (ms) => ms == null ? "" :
    ms < 1000 ? ` · ${ms} ms` : ` · ${(ms / 1000).toFixed(1).replace(".", ",")} s`;
  function feRenderReport(job) {
    const steps = job.result?.steps || [];
    const sum = job.result?.summary || {
      total: steps.length,
      completed: steps.filter((x) => x.status === "completed").length,
      failed: steps.filter((x) => x.status === "failed").length,
      skipped: steps.filter((x) => x.status === "skipped").length };
    const head = job.status === "failed"
      ? `<p><strong>✕ Fluxo falhou</strong> — ${esc(job.result?.error ||
          job.error || job.stage || "erro desconhecido")}</p>
         <p class="muted small">A cota desta execução foi reembolsada.
           Etapas já concluídas mantêm o consumo real delas.</p>`
      : `<p><strong>✓ Fluxo concluído</strong> — ${sum.completed} de
           ${sum.total} etapa(s) concluída(s)${sum.skipped
             ? `, ${sum.skipped} pulada(s)` : ""}${feDuration(
             job.result?.duration_ms)}.</p>`;
    $("#flow-result").innerHTML = head +
      (job.result?.stopped_reason
        ? `<p class="muted small">${esc(job.result.stopped_reason)}</p>` : "") +
      steps.map((st) => `<p class="muted small"><strong>${st.index}.
        ${esc(st.name)}</strong> — ${FE_STATUS_PT[st.status] || esc(st.status)}${feDuration(st.duration_ms)}${st.error
          ? `: ${esc(st.error)}` : ""}${st.artifact_id
          ? ` · <button class="btn btn-sm" type="button"
              data-flow-artifact="${st.artifact_id}">Ver documento gerado</button>`
          : ""}</p>` +
        (st.output ? `<pre class="studio-pre">${esc(
          String(st.output).slice(0, 2000))}</pre>` : "")).join("") +
      (job.result?.quota_note
        ? `<p class="muted small">${esc(job.result.quota_note)}</p>` : "");
    document.querySelectorAll("[data-flow-artifact]").forEach((b) =>
      b.addEventListener("click", () => navigate("artifacts")));
  }
  async function feLoadHistory() {
    const box = $("#flow-history");
    if (!fe.id) return;
    try {
      const data = await api(`${API}/flows/${fe.id}/runs`);
      const runs = data.runs || [];
      box.innerHTML = runs.length ? runs.map((r) => {
        const sum = r.result?.summary;
        return `<p class="muted small">${fmtDate(r.created_at)} —
          <strong>${FE_STATUS_PT[r.status] || esc(r.status)}</strong>${sum
            ? ` (${sum.completed}/${sum.total} etapas)` : ""}${feDuration(
            r.result?.duration_ms)}
          <button class="btn btn-sm" type="button"
            data-flow-run="${r.id}">Ver relatório</button></p>`;
      }).join("") : `<p class="muted small">Nenhuma execução ainda.
        Clique em “Salvar e executar”.</p>`;
      box.querySelectorAll("[data-flow-run]").forEach((b) =>
        b.addEventListener("click", async () => {
          feRenderReport(await api(`${API}/flows/runs/${b.dataset.flowRun}`));
          $("#flow-result").scrollIntoView({ behavior: "smooth" });
        }));
    } catch (err) { box.textContent = err.message; }
  }
  $("#fe-run").addEventListener("click", (e) => busy(e.target, async () => {
    const saved = await feSave();
    const order = feOrder();
    order.forEach((n) => { n.runState = null; });
    feRender();
    const job = await api(`${API}/flows/${saved.id}/run`, {
      method: "POST",
      body: JSON.stringify({ input: $("#fe-input").value }),
    });
    showJobProgress("flow-progress", job);
    let lastJob = job;
    let done;
    try {
      done = await pollJob(job.poll_url, (j) => {
        lastJob = j;
        showJobProgress("flow-progress", j);
        const match = /Etapa (\d+)\//.exec(j.stage || "");
        if (match) {
          const current = order[Number(match[1]) - 1];
          order.forEach((n) => {
            if (n.runState === "running") n.runState = "completed";
          });
          if (current) current.runState = "running";
          feRender();
        }
      });
    } catch (err) {
      // Falha também mostra o relatório completo por etapa (não some).
      const steps = lastJob.result?.steps || [];
      steps.forEach((st, k) => { if (order[k]) order[k].runState = st.status; });
      feRender();
      if (steps.length) feRenderReport(lastJob);
      await feLoadHistory();
      throw err;
    }
    const steps = done.result?.steps || [];
    steps.forEach((st, k) => { if (order[k]) order[k].runState = st.status; });
    feRender();
    feRenderReport(done);
    await feLoadHistory();
    toast("Fluxo concluído.");
  }));
  (async () => {
    try {
      const [types, automations] = await Promise.all([
        api(`${API}/flows/node-types`).catch(() => null),
        api(`${API}/automations`).catch(() => null),
      ]);
      fe.automations = automations?.automations || [];
      (types?.node_types || []).forEach((t) => {
        fe.availability[t.type] = t;
      });
    } catch { /* paleta usa os tipos reais conhecidos */ }
    $("#fe-palette").innerHTML = Object.entries(FE_TYPES).map(
      ([type, meta]) => {
        const info = fe.availability[type];
        const off = info && info.available === false;
        return `<button class="btn btn-sm" type="button" data-fe-add="${type}"
          ${off ? "disabled" : ""}
          title="${esc(off ? (info.reason || "Indisponível") :
            `Adicionar nó ${meta.label}`)}">+ ${meta.icon} ${meta.label}${
            off ? " (indisponível)" : ""}</button>`;
      }).join("");
    document.querySelectorAll("[data-fe-add]").forEach((btn) =>
      btn.addEventListener("click", () => {
        if (fe.nodes.length >= 50)
          return toast("Máximo de 50 nós por fluxo.");
        const node = feDefaults(btn.dataset.feAdd);
        const last = feOrder().at(-1);
        fe.nodes.push(node);
        if (last) fe.edges.push({ from: last.id, to: node.id });
        fe.dirty = true;
        feStatus("Nó adicionado e ligado ao fim da cadeia (não salvo).");
        feSelect(node.id);
      }));
    feNew();
    await feRefreshSaved();
  })();

  /* ---------- Automações (painel real: criar/executar/agendar) ---------- */
  const AUTO_SCHEDULE_PT = { manual: "Manual", daily: "Diário (automático)",
    weekly: "Semanal (automático)" };
  const AUTO_SOURCE_PT = { ai: "IA GPT-6.3 Astra",
    extractive: "resumo extrativo (sem IA)" };
  async function autoRefreshSources() {
    try {
      const data = await api(`${API}/artifacts?type=document`);
      const docs = (data.artifacts || []).slice(0, 100);
      $("#auto-source").innerHTML =
        `<option value="">— colar texto abaixo —</option>` +
        docs.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
    } catch { /* colar texto continua disponível */ }
  }
  async function autoLoadList() {
    const box = $("#auto-list");
    try {
      const data = await api(`${API}/automations`);
      const list = data.automations || [];
      fe.automations = list;
      box.innerHTML = list.length ? `<h4>Suas automações (${list.length})</h4>` +
        list.map((a) => `<div class="row-item"><span class="grow">
          <strong>${esc(a.name)}</strong>
          <span class="muted small">${a.enabled ? "ativa" : "desativada"} ·
            ${AUTO_SCHEDULE_PT[a.schedule] || esc(a.schedule)}${a.next_run_at
              ? ` · próxima: ${fmtDate(a.next_run_at)}` : ""}${a.last_run_at
              ? ` · última: ${fmtDate(a.last_run_at)}` : " · nunca executou"}</span></span>
          <button class="btn btn-sm btn-primary" type="button" data-auto-run="${a.id}"
            ${a.enabled ? "" : "disabled"}>Executar agora</button>
          <button class="btn btn-sm" type="button" data-auto-history="${a.id}">Histórico</button>
          <button class="btn btn-sm" type="button" data-auto-toggle="${a.id}"
            data-enabled="${a.enabled ? 1 : 0}">${a.enabled ? "Desativar" : "Ativar"}</button>
          <button class="btn btn-sm btn-danger" type="button" data-auto-delete="${a.id}">Excluir</button>
        </div>`).join("")
        : `<p class="muted small">Nenhuma automação ainda. Crie a primeira
             acima: escolha um documento (ou cole o texto), dê um nome e
             clique em “Criar automação”. Depois use “Executar agora”.</p>`;
      box.querySelectorAll("[data-auto-run]").forEach((b) =>
        b.addEventListener("click", () => busy(b, async () => {
          $("#auto-result").innerHTML =
            `<p class="muted small">Executando… gerando o relatório.</p>`;
          const data2 = await api(`${API}/automations/${b.dataset.autoRun}/run`,
            { method: "POST", signal: AbortSignal.timeout(180000) });
          autoRenderRun(data2.run);
          await autoLoadList();
          toast("Automação concluída: relatório gerado.");
        })));
      box.querySelectorAll("[data-auto-history]").forEach((b) =>
        b.addEventListener("click", () => busy(b, async () => {
          const data2 = await api(`${API}/automations/${b.dataset.autoHistory}`);
          const runs = data2.runs || [];
          $("#auto-result").innerHTML = `<h4>Histórico — ${esc(data2.automation.name)}</h4>` +
            (runs.length ? runs.map((r) => `<p class="muted small">
              ${fmtDate(r.started_at)} — <strong>${r.status === "completed"
                ? "✓ concluída" : r.status === "failed" ? "✕ falhou" : esc(r.status)}</strong>
              · disparo: ${r.trigger === "scheduled" ? "agendado" :
                r.trigger === "flow" ? "pelo Flow" : "manual"}${r.source
                ? ` · método: ${AUTO_SOURCE_PT[r.source] || esc(r.source)}` : ""}${r.error
                ? ` · erro: ${esc(r.error)}` : ""}
              ${r.result_text ? `<button class="btn btn-sm" type="button"
                data-auto-report="${r.id}">Ver relatório</button>` : ""}</p>`).join("")
              : `<p class="muted small">Nenhuma execução ainda.</p>`);
          $("#auto-result").querySelectorAll("[data-auto-report]").forEach((rb) =>
            rb.addEventListener("click", () => {
              const run = runs.find((r) => String(r.id) === rb.dataset.autoReport);
              if (run) autoRenderRun(run);
            }));
        })));
      box.querySelectorAll("[data-auto-toggle]").forEach((b) =>
        b.addEventListener("click", () => busy(b, async () => {
          await api(`${API}/automations/${b.dataset.autoToggle}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: b.dataset.enabled !== "1" }),
          });
          await autoLoadList();
        })));
      box.querySelectorAll("[data-auto-delete]").forEach((b) =>
        b.addEventListener("click", () => busy(b, async () => {
          if (!confirm("Excluir esta automação e o histórico dela?")) return;
          await api(`${API}/automations/${b.dataset.autoDelete}`,
            { method: "DELETE" });
          $("#auto-result").innerHTML = "";
          await autoLoadList();
          toast("Automação excluída.");
        })));
    } catch (err) { box.textContent = err.message; }
  }
  function autoRenderRun(run) {
    if (!run) return;
    $("#auto-result").innerHTML =
      `<p><strong>${run.status === "completed" ? "✓ Relatório gerado" :
        "✕ A automação falhou"}</strong>${run.source
        ? ` · método: ${AUTO_SOURCE_PT[run.source] || esc(run.source)}` : ""}` +
      `${run.finished_at ? ` · ${fmtDate(run.finished_at)}` : ""}</p>` +
      (run.error ? `<p class="muted small">Erro: ${esc(run.error)}.
        A cota desta execução foi reembolsada.</p>` : "") +
      (run.result_text ? `<pre class="studio-pre">${esc(
        String(run.result_text).slice(0, 6000))}</pre>` : "") +
      (run.result_artifact_id ? `<button class="btn btn-sm" type="button"
        id="auto-open-artifact">Abrir em Artefatos</button>` : "");
    $("#auto-open-artifact")?.addEventListener("click",
      () => navigate("artifacts"));
  }
  $("#auto-create").addEventListener("click", (e) => busy(e.target, async () => {
    const name = $("#auto-name").value.trim();
    if (!name) throw new Error("Dê um nome à automação.");
    let artifactId = Number($("#auto-source").value) || null;
    const text = $("#auto-text").value.trim();
    if (!artifactId) {
      if (!text) throw new Error(
        "Escolha um documento de origem ou cole o texto do documento.");
      const created = await api(`${API}/artifacts`, {
        method: "POST",
        body: JSON.stringify({ name: `Documento — ${name}`,
          type: "document", content: text }),
      });
      artifactId = created.artifact.id;
    }
    const data = await api(`${API}/automations`, {
      method: "POST",
      body: JSON.stringify({ name, artifact_id: artifactId,
        instruction: $("#auto-instruction").value.trim(),
        schedule: $("#auto-schedule").value }),
    });
    toast(data.automation.schedule === "manual"
      ? "Automação criada. Use “Executar agora” na lista."
      : `Automação criada e agendada (${AUTO_SCHEDULE_PT[data.automation.schedule]}).`);
    $("#auto-text").value = "";
    await autoRefreshSources();
    await autoLoadList();
  }));
  autoRefreshSources();
  autoLoadList();

  const loadPrompts = async () => {
    try {
      const data = await api(`${API}/office/prompts`);
      const prompts = data.prompts || [];
      $("#prompt-list").innerHTML = prompts.length
        ? `<div class="list">${prompts.slice(0, 20).map((p) => `
            <div class="row-item"><span class="grow">
              <strong>${esc(p.title)}</strong>
              <span class="muted small">${esc((p.content || "").slice(0, 80))}</span>
            </span>
            <button class="btn btn-sm" data-use-prompt="${p.id}" type="button">Usar no chat</button>
            </div>`).join("")}</div>`
        : `<p class="muted small">Nenhum prompt salvo ainda.</p>`;
      document.querySelectorAll("[data-use-prompt]").forEach((b) =>
        b.addEventListener("click", async () => {
          const data2 = await api(
            `${API}/office/prompts/${b.dataset.usePrompt}/use`,
            { method: "POST" });
          await newConversation(data2.prompt?.content || "");
        }));
    } catch (err) { $("#prompt-list").textContent = err.message; }
  };
  loadPrompts();
  $("#prompt-save").addEventListener("click", (e) => busy(e.target, async () => {
    const title = $("#prompt-title").value.trim();
    const content = $("#prompt-content").value.trim();
    if (!title || !content) throw new Error("Informe título e prompt.");
    await api(`${API}/office/prompts`, {
      method: "POST", body: JSON.stringify({ title, content }),
    });
    toast("Prompt salvo.");
    loadPrompts();
  }));

  $("#office-export").addEventListener("click", (e) => busy(e.target, async () => {
    const content = $("#office-content").value.trim();
    if (!content) throw new Error("Escreva o conteúdo do documento.");
    const format = $("#office-format").value;
    const resp = await fetch(`${API}/office/export`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({
        title: $("#office-title").value.trim() || "Documento",
        content, format,
      }),
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => null);
      throw new Error(data?.error?.message || `Erro HTTP ${resp.status}`);
    }
    const url = URL.createObjectURL(await resp.blob());
    $("#office-result").innerHTML =
      `<a class="btn btn-primary" href="${url}"
          download="documento.${format}">Baixar ${format.toUpperCase()}</a>`;
  }));


  const loadWorkspaces = async () => {
    try {
      const data = await api(`${API}/workspaces`);
      const list = data.workspaces || [];
      $("#ws-list").innerHTML = list.length
        ? `<div class="list">${list.map((w) => `
            <div class="row-item"><span class="grow">
              <strong>${esc(w.name)}</strong>
              ${w.is_active ? `<span class="badge completed">ativo</span>` : ""}
            </span>
            ${w.is_active ? "" : `<button class="btn btn-sm" data-ws-switch="${w.id}" type="button">Ativar</button>`}
            </div>`).join("")}</div>`
        : `<p class="muted small">Nenhum workspace.</p>`;
      document.querySelectorAll("[data-ws-switch]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api(`${API}/workspaces/${b.dataset.wsSwitch}/switch`,
            { method: "POST" });
          toast("Workspace ativo trocado.");
          loadWorkspaces();
        }));
    } catch (err) { $("#ws-list").textContent = err.message; }
  };
  loadWorkspaces();
  $("#ws-create").addEventListener("click", (e) => busy(e.target, async () => {
    const name = $("#ws-name").value.trim();
    if (!name) throw new Error("Informe o nome do workspace.");
    await api(`${API}/workspaces`, {
      method: "POST", body: JSON.stringify({ name, switch: true }),
    });
    toast("Workspace criado e ativado.");
    loadWorkspaces();
  }));

  const loadLocalAi = async () => {
    try {
      const data = await api(`${API}/local-ai`);
      const list = data.endpoints || data.items || [];
      $("#lai-list").innerHTML = list.length
        ? `<div class="list">${list.map((ep) => `
            <div class="row-item"><span class="grow">
              <strong>${esc(ep.name)}</strong>
              <span class="muted small">${esc(ep.base_url)} · ${esc(ep.default_model || "")}</span>
            </span>
            <button class="btn btn-sm" data-lai-test="${ep.id}" type="button">Testar</button>
            <button class="btn btn-sm" data-lai-use="${ep.id}" type="button">Usar no chat</button>
            </div>`).join("")}</div>`
        : `<p class="muted small">Nenhum endpoint local cadastrado.</p>`;
      document.querySelectorAll("[data-lai-test]").forEach((b) =>
        b.addEventListener("click", async () => {
          try {
            const r = await api(
              `${API}/local-ai/endpoints/${b.dataset.laiTest}/test`,
              { method: "POST" });
            toast(r.message || "Endpoint respondeu.");
          } catch (err) { toast(err.message); }
        }));
    } catch (err) { $("#lai-list").textContent = err.message; }
  };
  loadLocalAi();
  let laiActiveId = null;
  document.addEventListener("click", (e) => {
    const b = e.target.closest?.("[data-lai-use]");
    if (b) { laiActiveId = +b.dataset.laiUse; toast("Endpoint selecionado para o chat local."); }
  });
  $("#lai-chat").addEventListener("click", (e) => busy(e.target, async () => {
    const text = $("#lai-chat-text").value.trim();
    if (!text) throw new Error("Escreva a mensagem para o modelo local.");
    let endpointId = laiActiveId;
    if (!endpointId) {
      const data = await api(`${API}/local-ai`);
      const list = data.endpoints || data.items || [];
      if (!list.length) throw new Error("Cadastre um endpoint local primeiro.");
      endpointId = (list.find((x) => x.is_default) || list[0]).id;
    }
    const r = await api(`${API}/local-ai/endpoints/${endpointId}/chat`, {
      method: "POST",
      body: JSON.stringify({ messages: [{ role: "user", content: text }] }),
    });
    const reply = r.reply || r.content || r.message ||
      r.choices?.[0]?.message?.content || JSON.stringify(r);
    $("#lai-chat-result").innerHTML = `<pre class="studio-pre">${esc(String(reply).slice(0, 4000))}</pre>`;
  }));
  $("#lai-create").addEventListener("click", (e) => busy(e.target, async () => {
    for (const id of ["lai-name","lai-url","lai-model"]) {
      if (!$("#"+id).value.trim()) { $("#"+id).focus();
        throw new Error("Preencha nome, endereço e modelo."); }
    }
    await api(`${API}/local-ai/endpoints`, {
      method: "POST",
      body: JSON.stringify({
        name: $("#lai-name").value.trim(),
        base_url: $("#lai-url").value.trim(),
        default_model: $("#lai-model").value.trim(),
        make_default: true,
      }),
    });
    toast("Endpoint local cadastrado.");
    ["lai-name","lai-url","lai-model"].forEach((id) => $("#"+id).value = "");
    loadLocalAi();
  }));

  const loadExtensions = async () => {
    try {
      const data = await api(`${API}/extensions`);
      const list = data.extensions || data.items || [];
      $("#ext-list").innerHTML = list.length
        ? `<div class="list">${list.map((x) => `
            <div class="row-item"><span class="grow">
              <strong>${esc(x.name || x.id)}</strong>
              <span class="badge">${x.enabled ? "ativa" : "desativada"}</span>
            </span>
            <button class="btn btn-sm" data-ext-toggle="${x.id}" data-enabled="${x.enabled ? 1 : 0}" type="button">${x.enabled ? "Desativar" : "Ativar"}</button>
            <button class="btn btn-sm" data-ext-remove="${x.id}" type="button">Remover</button>
            </div>`).join("")}</div>`
        : `<p class="muted small">Nenhuma extensão instalada.</p>`;
      document.querySelectorAll("[data-ext-toggle]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api(`${API}/extensions/${b.dataset.extToggle}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: b.dataset.enabled !== "1" }),
          });
          loadExtensions();
        }));
      document.querySelectorAll("[data-ext-remove]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api(`${API}/extensions/${b.dataset.extRemove}`,
            { method: "DELETE" });
          toast("Extensão removida.");
          loadExtensions();
        }));
    } catch (err) { $("#ext-list").textContent = err.message; }
  };
  loadExtensions();
  const installExtension = async (manifest) => {
    await api(`${API}/extensions`, {
      method: "POST",
      body: JSON.stringify({
        manifest,
        granted_permissions: manifest.permissions || [],
      }),
    });
    toast("Extensão instalada.");
    loadExtensions();
  };
  $("#ext-marketplace").addEventListener("click", () => navigate("marketplace"));
  $("#ext-example").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/extensions/example`);
    $("#ext-manifest").value = JSON.stringify(data.manifest, null, 2);
    toast("Manifesto de exemplo carregado no campo abaixo.");
  }));
  $("#ext-install-example").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(`${API}/extensions/example`);
      await installExtension(data.manifest);
    }));
  $("#ext-install").addEventListener("click", (e) => busy(e.target, async () => {
    let manifest;
    try { manifest = JSON.parse($("#ext-manifest").value); }
    catch { throw new Error("Manifesto JSON inválido."); }
    await installExtension(manifest);
  }));

  const loadMfa = async () => {
    try {
      const st = await api(`${API}/auth/mfa/status`);
      $("#mfa-status").innerHTML = `
        <p>MFA: <strong>${st.enabled ? "ativo" : "não ativado"}</strong>
        ${st.is_owner ? "" : `<span class="muted small">(configuração é do OWNER)</span>`}<br>
        E-mail verificado: <strong>${st.email_verified ? "sim" : "não"}</strong></p>`;
    } catch (err) { $("#mfa-status").textContent = err.message; }
  };
  loadMfa();
  const mfaBody = () => ({
    password: $("#mfa-password").value,
    code: $("#mfa-code").value.trim(),
  });
  $("#mfa-setup").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/auth/mfa/setup`, {
      method: "POST", body: JSON.stringify({ password: $("#mfa-password").value }),
    });
    $("#mfa-result").innerHTML = `
      <p>Adicione no autenticador (mostrado uma única vez):</p>
      <pre class="studio-pre">${esc(data.secret_base32 || "")}
${esc(data.otpauth_uri || "")}</pre>
      <p class="muted small">Depois digite o código gerado e clique em Ativar MFA.</p>`;
  }));
  $("#mfa-enable").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/auth/mfa/enable`, {
      method: "POST", body: JSON.stringify(mfaBody()),
    });
    $("#mfa-result").innerHTML = `
      <p><strong>MFA ativo.</strong> Guarde os códigos de recuperação
        (mostrados uma única vez):</p>
      <pre class="studio-pre">${esc((data.recovery_codes || []).join("\n"))}</pre>`;
    loadMfa();
  }));
  $("#mfa-disable").addEventListener("click", (e) => busy(e.target, async () => {
    await api(`${API}/auth/mfa/disable`, {
      method: "POST", body: JSON.stringify(mfaBody()),
    });
    toast("MFA desativado.");
    loadMfa();
  }));
  $("#email-resend").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/auth/email-verification/resend`,
      { method: "POST" });
    toast(data.message || "Verificação enviada.");
  }));

  $("#quality-checks").addEventListener("click", (e) => busy(e.target, async () => {
    const data = await api(`${API}/quality/checks`);
    const checks = data.checks || data.items || [];
    $("#quality-result").innerHTML = checks.length
      ? `<div class="list">${checks.map((c) => `
          <div class="row-item"><span class="grow">
            <strong>${esc(c.name || c.id)}</strong>
            <span class="muted small">${esc(c.description || "")}</span>
          </span></div>`).join("")}</div>`
      : `<pre class="studio-pre">${esc(JSON.stringify(data, null, 2).slice(0, 3000))}</pre>`;
  }));

  const loadQualityProjects = async () => {
    try {
      const data = await api(`${API}/projects`);
      const list = data.projects || [];
      $("#quality-project").innerHTML = list.length
        ? list.map((pr) =>
            `<option value="${pr.id}">${esc(pr.name)}</option>`).join("")
        : `<option value="">Nenhum projeto ainda</option>`;
    } catch (err) { $("#quality-result").textContent = err.message; }
  };
  loadQualityProjects();
  const qualityProjectId = () => {
    const id = +($("#quality-project").value || 0);
    if (!id) throw new Error("Crie um projeto primeiro para avaliar.");
    return id;
  };
  $("#quality-evaluate").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(
        `${API}/quality/projects/${qualityProjectId()}/evaluate`,
        { method: "POST", body: JSON.stringify({}) });
      const r = data.report || {};
      $("#quality-result").innerHTML =
        `<p><strong>Nota ${esc(String(r.score ?? "-"))}</strong> · ${esc(r.overall_status || "")}</p>` +
        (r.checks || []).map((c) =>
          `<p class="muted small">${esc(c.title || c.id)}: ${esc(c.status)} — ${esc(c.message || "")}</p>`).join("");
    }));
  $("#quality-improve").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(
        `${API}/quality/projects/${qualityProjectId()}/improvement-plan`,
        { method: "POST", body: JSON.stringify({}) });
      const plan = data.improvement_plan || {};
      $("#quality-result").innerHTML =
        `<p>Nota atual <strong>${esc(String(plan.current_score ?? "-"))}</strong>` +
        ` → projetada <strong>${esc(String(plan.projected_score_if_all_fixed ?? "-"))}</strong> corrigindo tudo.</p>` +
        ((plan.actions || []).length
          ? plan.actions.map((a) =>
              `<p class="muted small">${a.order}. [${esc(a.priority)}] ${esc(a.action)} (+${esc(String(a.gain_score))} pts)</p>`).join("")
          : `<p class="muted small">Nenhuma ação pendente: projeto aprovado nas verificações.</p>`);
    }));
  $("#quality-perf").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(`${API}/quality/performance/run`, {
        method: "POST",
        body: JSON.stringify({ iterations: 10, warmup: 2 }),
      });
      $("#quality-result").innerHTML =
        `<pre class="studio-pre">${esc(JSON.stringify(data.report?.endpoints || data.report || data, null, 2).slice(0, 3000))}</pre>`;
    }));
  $("#quality-alerts").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(`${API}/admin/observability/alerts`);
      const a = data.alerts || {};
      $("#quality-result").innerHTML = a.healthy
        ? `<p>Sem alertas ativos (${esc(String(a.requests_total ?? 0))} requisições medidas).</p>`
        : (a.alerts || []).map((x) =>
            `<p class="muted small">[${esc(x.severity)}] ${esc(x.message)}</p>`).join("");
    }));
  $("#backup-status").addEventListener("click", (e) =>
    busy(e.target, async () => {
      const data = await api(`${API}/admin/backup/status`);
      $("#quality-result").innerHTML =
        `<p>Chave configurada: <strong>${data.key_configured ? "sim" : "não"}</strong> · ` +
        `Destino: <strong>${esc(data.destination_label || data.destination_kind || "VM")}</strong> · ` +
        `Agendamento: <strong>${esc(data.schedule || "diário")}</strong> · Retenção: <strong>${esc(String(data.retention ?? 14))} cópias</strong></p>` +
        ((data.recent_backups || []).map((b) =>
          `<p class="muted small">${esc(b.name)} · ${esc(String(b.size_bytes))} bytes · ${esc(b.modified_at)}</p>`).join("") ||
          `<p class="muted small">Nenhum backup listado no destino.</p>`);
    }));

  if (state.studioSection) {
    document.getElementById(state.studioSection)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
    state.studioSection = null;
  }
}

/* ---------- Notificações ---------- */
async function refreshNotifBadge() {
  try {
    const data = await api(`${API}/notifications/unread-count`);
    const n = data.unread_count || 0;
    document.querySelectorAll(".notif-badge").forEach((el) => {
      el.textContent = n > 99 ? "99+" : String(n);
      el.hidden = n === 0;
    });
  } catch { /* sino silencioso se a rota não responder */ }
}
async function renderNotifications() {
  $("#content").innerHTML = stateBoxHtml("loading", "Carregando notificações…");
  const data = await api(`${API}/notifications`);
  const items = data.notifications || [];
  let prefs = { jobs: true, subscription: true, system: true };
  try {
    prefs = (await api(`${API}/notifications/preferences`)).preferences || prefs;
  } catch { /* mantém padrão */ }
  $("#content").innerHTML = `
    <div class="page-head"><h2>Notificações</h2><span class="spacer"></span>
      <button class="btn" id="notif-read-all" type="button">Marcar todas como lidas</button></div>
    <section class="panel-box" aria-label="Preferências de notificação">
      <h3>Receber avisos de</h3>
      ${[["jobs", "Tarefas concluídas/falhas"],
         ["subscription", "Assinatura e pagamentos"],
         ["system", "Sistema"]].map(([key, label]) => `
        <label class="field"><input type="checkbox" data-notif-pref="${key}"
          ${prefs[key] ? "checked" : ""}> ${label}</label>`).join("")}
    </section>
    ${items.length ? `<div class="list">${items.map((n) => `
      <div class="row-item">
        <span class="grow">
          <strong>${esc(n.title)}</strong>
          ${n.read_at || n.is_read ? "" : `<span class="badge running">nova</span>`}
          <div class="muted small">${esc(n.body || "")}</div>
          <div class="muted small">${fmtDate(n.created_at)}</div>
        </span>
        <span class="row-actions">
          <button class="btn btn-sm" data-notif-read="${n.id}" type="button">Lida</button>
          <button class="btn btn-sm" data-notif-archive="${n.id}" type="button">Arquivar</button>
        </span>
      </div>`).join("")}</div>`
      : `<div class="empty">Nenhuma notificação por aqui.</div>`}`;
  document.querySelectorAll("[data-notif-pref]").forEach((box) =>
    box.addEventListener("change", async () => {
      await api(`${API}/notifications/preferences`, {
        method: "PUT",
        body: JSON.stringify({ [box.dataset.notifPref]: box.checked }),
      });
      toast("Preferência de notificação salva.");
    }));
  $("#notif-read-all").addEventListener("click", async () => {
    await api(`${API}/notifications/read-all`, { method: "POST" });
    refreshNotifBadge();
    renderNotifications();
  });
  document.querySelectorAll("[data-notif-read]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`${API}/notifications/${b.dataset.notifRead}/read`,
        { method: "POST" });
      refreshNotifBadge();
      renderNotifications();
    }));
  document.querySelectorAll("[data-notif-archive]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`${API}/notifications/${b.dataset.notifArchive}/archive`,
        { method: "POST" });
      refreshNotifBadge();
      renderNotifications();
    }));
  refreshNotifBadge();
}

/* ---------- Executável na tela do projeto ---------- */
async function loadExecutablePanel(projectId) {
  const box = $("#executable-panel");
  if (!box) return;
  let caps;
  try {
    caps = await api(`${API}/builder/executable-capabilities`);
  } catch (err) {
    box.innerHTML = `<h3>Gerar executável</h3>
      <p class="muted small">Não foi possível consultar as plataformas: ${esc(err.message)}</p>`;
    return;
  }
  const platforms = caps.platforms || {};
  const labels = { windows: "Windows (.exe)", android: "Android (.apk)",
                   macos: "macOS (.app)" };
  box.innerHTML = `
    <h3>Gerar executável</h3>
    <p class="muted small">Transforma este projeto em programa instalável.
      Build assíncrono com progresso; baixe o arquivo ao concluir.</p>
    <div class="row-actions" style="flex-wrap:wrap">
      ${Object.keys(labels).map((id) => {
        const p = platforms[id] || { available: false, reason: "Sem informação." };
        return `<button class="btn ${id === "windows" ? "btn-primary" : ""}"
          data-build-platform="${id}" type="button"
          ${p.available ? "" : "disabled"}
          title="${esc(p.reason || "")}">${labels[id]}${p.available ? "" : " — indisponível"}</button>`;
      }).join("")}
    </div>
    ${Object.keys(labels).filter((id) => !platforms[id]?.available)
      .map((id) => `<p class="muted small">${labels[id]}: ${esc(platforms[id]?.reason || "")}</p>`).join("")}
    ${jobProgressHtml("exe-progress")}
    <div id="exe-result" class="studio-result"></div>
    <div id="exe-history"></div>`;
  const loadHistory = async () => {
    try {
      const data = await api(`${API}/builder/projects/${projectId}/executables`);
      const builds = data.builds || [];
      $("#exe-history").innerHTML = builds.length
        ? `<h4>Builds anteriores</h4><div class="list">${builds.slice(0, 10).map((b) => `
            <div class="row-item"><span class="grow">
              <strong>${esc(b.detail || "Build")}</strong>
              <span class="badge ${esc(b.status)}">${esc(b.status)}</span>
              <span class="muted small">${fmtDate(b.created_at)}</span>
            </span>
            ${b.status === "completed" && b.result?.download_url
              ? `<a class="btn btn-sm btn-primary" href="${esc(b.result.download_url)}">Baixar</a>` : ""}
            </div>`).join("")}</div>` : "";
    } catch { /* histórico é complementar */ }
  };
  loadHistory();
  box.querySelectorAll("[data-build-platform]").forEach((b) =>
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        const job = await api(
          `${API}/builder/projects/${projectId}/build-executable`, {
            method: "POST",
            body: JSON.stringify({ platform: b.dataset.buildPlatform }),
          });
        showJobProgress("exe-progress", job);
        const done = await pollJob(job.poll_url,
          (j) => showJobProgress("exe-progress", j));
        const r = done.result || {};
        $("#exe-result").innerHTML = `
          <p><strong>Build pronto:</strong> ${esc(r.filename || "executável")}
            ${r.size_bytes ? `· ${fmtBytes(r.size_bytes)}` : ""}
            ${r.sha256 ? `<br><span class="muted small">SHA-256: ${esc(r.sha256)}</span>` : ""}</p>
          <a class="btn btn-primary" href="${esc(r.download_url || job.poll_url + "/download")}">Baixar executável</a>`;
        toast("Executável pronto para baixar.");
        loadHistory();
      } catch (err) { toast(err.message); }
      finally { b.disabled = false; }
    }));
}

/* ---------- Modo visitante: chat direto, limite pequeno ---------- */
let guestSending = false, guestAbort = null;
function guestPaint(status) {
  // Estado multi-modelo pode vir no status do visitante.
  applyModelCatalog(status);
  const box = $("#guest-messages");
  if (box) {
    // Visitante: copiar/compartilhar em cada mensagem; gostei, ouvir
    // e regenerar são da conta (feedback/TTS têm cota por plano).
    box.innerHTML = (status.messages || []).map((m, i) =>
      msgHtml(m, { guest: true, key: `g${i}` })).join("");
    box.scrollTop = box.scrollHeight;
  }
  const rem = $("#guest-remaining");
  if (rem) rem.textContent = status.remaining > 0
    ? `${status.remaining} de ${status.limit} mensagens de teste restantes` : "";
  const limitBox = $("#guest-limit-box");
  if (limitBox) limitBox.hidden = status.remaining > 0;
  const input = $("#guest-input"), send = $("#guest-send");
  if (input) input.disabled = status.remaining <= 0;
  if (send) send.disabled = status.remaining <= 0;
}
async function showGuest() {
  showOnly("#guest-view");
  const guestMode = $("#guest-mode");
  if (guestMode) guestMode.value = state.chatMode;
  refreshModelSelectors();
  // /models pode ser público no backend multi-modelo; se exigir conta,
  // o estado honesto (base ativa, demais pendentes) já está no seletor
  // e o /guest/status acima também pode trazer o catálogo.
  loadModels().catch(() => {});
  try { guestPaint(await api("/api/v1/guest/status")); } catch {}
  $("#guest-input")?.focus();
}
async function guestSend() {
  if (guestSending) return;
  const input = $("#guest-input");
  const text = input.value.trim();
  if (!text) return;
  guestSending = true;
  guestAbort = new AbortController();
  const guestStop = $("#guest-stop");
  if (guestStop) guestStop.hidden = false;
  input.value = "";
  const box = $("#guest-messages");
  box.insertAdjacentHTML("beforeend",
    `<div class="msg user"><div class="msg-role">Você</div><div class="msg-body">${formatMsgContent(text)}</div><div class="msg-meta">modelo ${esc(effectiveChatModel().label)}</div></div>
     <div class="msg assistant" id="guest-thinking"><div class="msg-role">Pandora Astra</div><div class="msg-body">Pensando…</div><div class="msg-meta"></div></div>`);
  box.scrollTop = box.scrollHeight;
  try {
    const resp = await fetch("/api/v1/guest/chat/stream", {
      method: "POST", credentials: "same-origin", signal: guestAbort.signal,
      headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra" },
      body: JSON.stringify({ content: text,
        mode: $("#guest-mode")?.value || state.chatMode,
        model: effectiveModelPayload() }),
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => null);
      const err = new Error(data?.error?.message || `Erro HTTP ${resp.status}`);
      err.code = data?.error?.error_code;
      throw err;
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "", answer = "";
    const thinking = $("#guest-thinking .msg-body");
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n");
      buffer = events.pop();
      for (const block of events) {
        const dataLine = block.split("\n").find((l) => l.startsWith("data: "));
        if (!dataLine) continue;
        const data = JSON.parse(dataLine.slice(6));
        if (data.sources || data.failures) {
          const notes = [
            ...(data.sources || []).map((s) => `Fonte lida: ${s.title} — ${s.final_url}`),
            ...(data.failures || []).map((f) => `Link não lido: ${f.url} (${f.message})`),
          ];
          if (notes.length && thinking && !thinking.parentElement.querySelector(".msg-sources")) {
            thinking.insertAdjacentHTML("afterend",
              `<div class="msg-sources">${notes.map((n) => esc(n)).join("<br>")}</div>`);
          }
        }
        const respModel = data.model || data.model_id || data.deployment;
        if (respModel && thinking) {
          const meta = thinking.parentElement.querySelector(".msg-meta");
          if (meta) {
            const provider = providerLabel(data.provider
                || data.model_provider)
              || chatModelByValue(respModel)?.provider;
            meta.textContent = "modelo " + modelLabel(respModel)
              + (provider ? " · " + provider : "");
          }
        }
        if (data.delta) { answer += data.delta; if (thinking) thinking.innerHTML = formatMsgContent(answer); }
        if (data.error) throw new Error(data.error);
      }
      box.scrollTop = box.scrollHeight;
    }
    if (!answer.trim()) {
      throw new Error("O modelo não devolveu texto desta vez. "
        + "Tente de novo — esta tentativa não contou nas suas "
        + "mensagens de teste.");
    }
  } catch (err) {
    if (err.name === "AbortError") {
      toast("Geração interrompida.");
    } else if (err.code === "guest_limit") {
      $("#guest-thinking")?.remove();
      const limitBox = $("#guest-limit-box");
      if (limitBox) { limitBox.hidden = false; limitBox.scrollIntoView({ behavior: "smooth" }); }
    } else toast(err.message);
  } finally {
    guestSending = false;
    guestAbort = null;
    const guestStop = $("#guest-stop");
    if (guestStop) guestStop.hidden = true;
    try { guestPaint(await api("/api/v1/guest/status")); } catch {}
  }
}
bindModelSelect("guest-model");
bindModeSelect("guest-mode");
refreshModelSelectors();
$("#guest-send")?.addEventListener("click", guestSend);
$("#guest-stop")?.addEventListener("click", () => guestAbort?.abort());
$("#guest-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); guestSend(); }
});

async function boot() {
  if (routePath() === "/verificar-email") {
    const token = new URLSearchParams(location.search).get("token") || "";
    showOnly("#login-view");
    try {
      const r = await api("/api/v1/auth/email-verification/confirm", {
        method: "POST", body: JSON.stringify({ token }) });
      toast(r.message || "E-mail verificado. Entre na sua conta.");
    } catch (err) { toast(err.message); }
    history.replaceState(null, "", localizedPath("/entrar"));
  }
  if (routePath() === "/confirmar-email") {
    const token = new URLSearchParams(location.search).get("token") || "";
    showOnly("#login-view");
    try {
      const r = await api("/api/v1/profile/email-change/confirm", {
        method: "POST", body: JSON.stringify({ token }) });
      toast(r.message + " Entre com o novo e-mail.");
    } catch (err) { toast(err.message); }
    history.replaceState(null, "", localizedPath("/entrar"));
  }
  try {
    const me = await api("/api/v1/auth/me");
    state.user = me.user;
    state.workspace = me.workspace;
    state.modelsChecked = false; // /models exige conta: reler logado
  } catch {
    const path = routePath();
    if (path === "/termos" || path === "/privacidade") { showLegal(path.slice(1)); return false; }
    if (path === "/planos") {
      /* Planos é público (sitemap/manifest): visitante vê preços e
         cotas; assinar leva ao cadastro (openCheckoutModal). */
      showOnly(null);
      $("#shell").classList.add("public-shell");
      await navigate("plans");
      return false;
    }
    if (path === "/cadastro") showOnly("#register-view");
    else if (path === "/recuperar-senha") showOnly("#recovery-view");
    else if (path === "/entrar" || path === "/login") showOnly("#login-view");
    else { history.replaceState(null, "", localizedPath("/")); await showGuest(); }
    return false;
  }
  if (routePath() === "/termos" || routePath() === "/privacidade") {
    showLegal(routePath().slice(1)); return true;
  }
  showOnly(null);
  $("#shell").classList.remove("public-shell");
  const navAdmin = $("#nav-admin");
  if (navAdmin) navAdmin.hidden = state.user.role !== "OWNER";
  if (["/entrar", "/login", "/cadastro", "/recuperar-senha"].includes(routePath()))
    history.replaceState(null, "", localizedPath("/"));
  $("#user-name").textContent = state.user.name;
  $("#user-name").title = state.user.name || "";
  $("#user-plan").textContent = "Plano " + state.user.plan_id +
    (state.user.role === "OWNER" ? " · proprietário" : "");
  $("#user-plan").title = $("#user-plan").textContent;
  refreshUserChip();
  if (state.user.theme) applyTheme(state.user.theme);
  if (state.user.default_mode) setChatMode(state.user.default_mode);
  $("#workspace-name").textContent = state.workspace?.name || "";
  state.provider = await api("/api/v1/providers/status").catch(() => null);
  updateProviderChip();
  refreshNotifBadge();
  navigate(routePath() === "/planos" ? "plans"
    : routePath() === "/perfil" ? "profile"
    : routePath() === "/admin" && state.user.role === "OWNER" ? "admin" : "home");
  return true;
}

/* ---------- Recuperação de senha (envia link por e-mail) ---------- */
let recoverySubmitting = false;
$("#recovery-form")?.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (recoverySubmitting) return;
  const email = $("#recovery-email").value.trim();
  const errEl = $("#recovery-error");
  const okEl = $("#recovery-ok");
  const btn = $("#recovery-submit");
  errEl.hidden = true;
  okEl.hidden = true;
  recoverySubmitting = true;
  btn.disabled = true;
  btn.textContent = "Enviando…";
  try {
    const resp = await api("/api/v1/auth/forgot-password", {
      method: "POST", body: JSON.stringify({ email }),
    });
    okEl.textContent = resp.message ||
      "Se existir uma conta com esse e-mail, enviamos um link de redefinição para ele.";
    okEl.hidden = false;
    btn.textContent = "Link solicitado ✓";
  } catch (err) {
    errEl.textContent = err.message;
    errEl.hidden = false;
    recoverySubmitting = false;
    btn.disabled = false;
    btn.textContent = "Enviar link de redefinição";
  }
});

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
    const resetResult = await api("/api/v1/auth/reset-password", {
      method: "POST", body: JSON.stringify({ token, password }),
    });
    if (resetResult?.mfa_required) {
      okEl.textContent = resetResult.message;
      okEl.hidden = false;
      history.replaceState(null, "", localizedPath("/entrar"));
      showOnly("#login-view");
      $("#login-mfa-label").hidden = false;
      return;
    }
    okEl.textContent = "Senha redefinida. Entrando…";
    okEl.hidden = false;
    history.replaceState(null, "", localizedPath("/")); // tira o token da barra de endereço
    if (!(await boot())) location.href = localizedPath("/");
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
    errEl.textContent = "Link incompleto. Peça um novo link na tela Esqueci minha senha.";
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
if (routePath() === "/redefinir-senha") {
  initReset();
} else {
  boot();
}

document.addEventListener("pandora-lang-change", () => {
  if (state.view === "plans") navigate("plans");
});

/* Sino de notificações + PWA (service worker só da casca pública). */
$("#btn-notifications")?.addEventListener("click", () => navigate("notifications"));
window.PandoraNavigate = navigate;
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}
