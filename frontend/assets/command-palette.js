/* Pandora Astra — Command Palette (seção 50), standalone, sem dependências.
 *
 * Uso (integração no index.html, depois de /app.js):
 *   <script src="/assets/command-palette.js"></script>
 * Opcional, para abrir projeto/conversa direto na SPA:
 *   window.PandoraNavigate = navigate;   // no app.js
 * Sem isso, a navegação clica nos botões [data-view] existentes e a
 * abertura de projeto/conversa dispara o evento
 * "pandora:palette-open" ({type:"project"|"conversation", id}).
 *
 * Ctrl/Cmd+K abre/fecha, Esc fecha, ↑/↓ navega, Enter executa.
 * Comandos: navegação, ações (nova conversa/projeto, tema) e slash
 * (/inicio, /projetos, /nova-conversa, /novo-projeto, /planos, /perfil,
 * /config, /tema, /ajuda). Busca projetos/conversas/workspaces via
 * GET /api/v1/workspaces/search?q= (só conteúdo do próprio usuário).
 * Extensível: PandoraCommandPalette.register({id,title,hint,keywords,run}).
 */
(function () {
  "use strict";
  if (window.PandoraCommandPalette) return;

  var API = "/api/v1";
  var state = { open: false, items: [], selected: 0, query: "", seq: 0 };
  var extraCommands = [];

  function api(path, options) {
    options = options || {};
    return fetch(path, {
      method: options.method || "GET",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "PandoraAstra" },
      body: options.body ? JSON.stringify(options.body) : undefined,
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          var msg = (data && data.error && data.error.message) || ("Erro HTTP " + resp.status);
          throw new Error(msg);
        }
        return data;
      });
    });
  }

  function navigate(view, params) {
    if (typeof window.PandoraNavigate === "function") {
      window.PandoraNavigate(view, params || {});
      return true;
    }
    var btn = document.querySelector('[data-view="' + view + '"]');
    if (btn && !params) { btn.click(); return true; }
    return false;
  }

  function openItem(type, id) {
    if (type === "project" && navigate("project", { projectId: id })) return;
    if (type === "conversation" && navigate("chat", { conversationId: id })) return;
    document.dispatchEvent(new CustomEvent("pandora:palette-open", {
      detail: { type: type, id: id },
    }));
  }

  function toast(message) {
    var el = document.querySelector("#toast");
    if (el) { el.textContent = message; el.hidden = false; }
  }

  var NAV = [
    ["home", "Início", "/inicio"], ["conversations", "Conversas", "/conversas"],
    ["code", "Programação", "/codigo"], ["projects", "Projetos", "/projetos"],
    ["artifacts", "Artefatos", "/artefatos"], ["studios", "Estúdios", "/estudios"],
    ["notifications", "Notificações", "/notificacoes"], ["tasks", "Tarefas", "/tarefas"],
    ["usage", "Consumo", "/consumo"], ["plans", "Planos", "/planos"],
    ["profile", "Meu perfil", "/perfil"], ["settings", "Configurações", "/config"],
  ];

  function baseCommands() {
    var commands = NAV.map(function (n) {
      return {
        id: "nav-" + n[0], group: "Navegação", title: "Ir para " + n[1],
        hint: n[2], keywords: n[1].toLowerCase() + " " + n[2],
        run: function () { navigate(n[0]); },
      };
    });
    commands.push(
      { id: "act-new-conversation", group: "Ações", title: "Nova conversa",
        hint: "/nova-conversa", keywords: "nova conversa chat /nova-conversa",
        run: function () {
          api(API + "/conversations", { method: "POST", body: { title: "Nova conversa" } })
            .then(function (d) { openItem("conversation", d.conversation.id); })
            .catch(function (e) { toast(e.message); });
        } },
      { id: "act-new-project", group: "Ações", title: "Novo projeto",
        hint: "/novo-projeto", keywords: "novo projeto criar /novo-projeto",
        run: function () {
          var name = window.prompt("Nome do projeto:");
          if (!name || !name.trim()) return;
          api(API + "/projects", { method: "POST", body: { name: name.trim() } })
            .then(function (d) { openItem("project", d.project.id); })
            .catch(function (e) { toast(e.message); });
        } },
      { id: "act-theme", group: "Ações", title: "Alternar tema claro/escuro",
        hint: "/tema", keywords: "tema claro escuro dark light /tema",
        run: function () {
          var btn = document.querySelector("#theme-toggle");
          if (btn) btn.click();
        } },
      { id: "act-help", group: "Ações", title: "Ajuda da command palette",
        hint: "/ajuda", keywords: "ajuda atalhos teclado /ajuda",
        run: function () {
          toast("Ctrl+K abre a palette. ↑/↓ navega, Enter executa, Esc fecha. "
            + "Digite / para comandos slash ou busque projetos e conversas.");
        } }
    );
    return commands.concat(extraCommands);
  }

  function normalize(text) {
    return String(text || "").toLowerCase()
      .normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  }

  function filterCommands(query) {
    var q = normalize(query.trim());
    var all = baseCommands();
    if (!q) return all;
    return all.filter(function (c) {
      return normalize(c.title + " " + c.keywords + " " + c.hint).indexOf(q) !== -1;
    });
  }

  /* ---------- DOM (estilo próprio, tema por variáveis com fallback) ---------- */
  var root, input, list;

  function build() {
    if (root) return;
    var style = document.createElement("style");
    style.textContent =
      ".pa-palette-backdrop{position:fixed;inset:0;background:rgba(0,0,0,.55);"
      + "z-index:9998;display:flex;align-items:flex-start;justify-content:center;padding:12vh 16px 16px}"
      + ".pa-palette{width:min(640px,100%);background:var(--surface,#12141c);color:var(--text,#f2f3f7);"
      + "border:1px solid var(--border,#2a2e3d);border-radius:14px;box-shadow:0 24px 64px rgba(0,0,0,.5);overflow:hidden}"
      + ".pa-palette input{width:100%;box-sizing:border-box;padding:16px 18px;font-size:16px;"
      + "background:transparent;border:0;outline:0;color:inherit;border-bottom:1px solid var(--border,#2a2e3d)}"
      + ".pa-palette-list{max-height:52vh;overflow:auto;padding:6px}"
      + ".pa-palette-group{padding:8px 12px 4px;font-size:11px;text-transform:uppercase;"
      + "letter-spacing:.08em;opacity:.55}"
      + ".pa-palette-item{display:flex;justify-content:space-between;gap:12px;width:100%;"
      + "box-sizing:border-box;padding:10px 12px;border:0;border-radius:9px;background:transparent;"
      + "color:inherit;font-size:14px;text-align:left;cursor:pointer}"
      + ".pa-palette-item[aria-selected='true']{background:var(--accent-soft,rgba(124,92,255,.18))}"
      + ".pa-palette-hint{opacity:.55;font-size:12px;white-space:nowrap}"
      + ".pa-palette-empty{padding:18px;text-align:center;opacity:.65;font-size:14px}"
      + ".pa-palette-foot{padding:8px 14px;font-size:12px;opacity:.55;"
      + "border-top:1px solid var(--border,#2a2e3d)}";
    document.head.appendChild(style);

    root = document.createElement("div");
    root.className = "pa-palette-backdrop";
    root.hidden = true;
    root.innerHTML =
      '<div class="pa-palette" role="dialog" aria-modal="true" aria-label="Command palette">'
      + '<input type="text" placeholder="Buscar comandos, projetos e conversas… ( / para slash )" '
      + 'aria-label="Buscar comandos, projetos e conversas" autocomplete="off">'
      + '<div class="pa-palette-list" role="listbox"></div>'
      + '<div class="pa-palette-foot">↑↓ navegar · Enter executar · Esc fechar · Ctrl+K alternar</div>'
      + "</div>";
    document.body.appendChild(root);
    input = root.querySelector("input");
    list = root.querySelector(".pa-palette-list");

    root.addEventListener("mousedown", function (e) {
      if (e.target === root) close();
    });
    input.addEventListener("input", function () { refresh(input.value); });
    input.addEventListener("keydown", onKeydown);
  }

  function render() {
    list.innerHTML = "";
    if (!state.items.length) {
      var empty = document.createElement("div");
      empty.className = "pa-palette-empty";
      empty.textContent = "Nada encontrado.";
      list.appendChild(empty);
      return;
    }
    var lastGroup = null;
    state.items.forEach(function (item, index) {
      if (item.group !== lastGroup) {
        lastGroup = item.group;
        var group = document.createElement("div");
        group.className = "pa-palette-group";
        group.textContent = item.group;
        list.appendChild(group);
      }
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pa-palette-item";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", index === state.selected ? "true" : "false");
      var title = document.createElement("span");
      title.textContent = item.title;
      var hint = document.createElement("span");
      hint.className = "pa-palette-hint";
      hint.textContent = item.hint || "";
      btn.appendChild(title);
      btn.appendChild(hint);
      btn.addEventListener("mouseenter", function () {
        state.selected = index; renderSelection();
      });
      btn.addEventListener("click", function () { execute(index); });
      list.appendChild(btn);
    });
    renderSelection();
  }

  function renderSelection() {
    var buttons = list.querySelectorAll(".pa-palette-item");
    buttons.forEach(function (btn, index) {
      btn.setAttribute("aria-selected", index === state.selected ? "true" : "false");
      if (index === state.selected) btn.scrollIntoView({ block: "nearest" });
    });
  }

  function refresh(query) {
    state.query = query;
    var seq = ++state.seq;
    var commands = filterCommands(query);
    state.items = commands;
    state.selected = 0;
    render();
    var q = query.trim();
    if (q.length < 2 || q.charAt(0) === "/") return; // slash = só comandos
    api(API + "/workspaces/search?q=" + encodeURIComponent(q) + "&limit=8")
      .then(function (data) {
        if (seq !== state.seq || !state.open) return; // resposta velha
        var found = [];
        (data.projects || []).forEach(function (p) {
          found.push({ group: "Projetos", title: p.name, hint: "projeto",
            run: function () { openItem("project", p.id); } });
        });
        (data.conversations || []).forEach(function (c) {
          found.push({ group: "Conversas", title: c.title, hint: "conversa",
            run: function () { openItem("conversation", c.id); } });
        });
        (data.workspaces || []).forEach(function (w) {
          found.push({ group: "Workspaces", title: "Trocar para " + w.name,
            hint: "workspace",
            run: function () {
              api(API + "/workspaces/" + w.id + "/switch", { method: "POST" })
                .then(function () {
                  toast("Workspace ativo: " + w.name);
                  document.dispatchEvent(new CustomEvent(
                    "pandora:workspace-switched", { detail: { workspaceId: w.id } }));
                  navigate("projects");
                })
                .catch(function (e) { toast(e.message); });
            } });
        });
        state.items = commands.concat(found);
        state.selected = Math.min(state.selected, Math.max(0, state.items.length - 1));
        render();
      })
      .catch(function () { /* sem sessão/busca: comandos locais seguem */ });
  }

  function execute(index) {
    var item = state.items[index];
    if (!item) return;
    close();
    item.run();
  }

  function onKeydown(e) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.selected = Math.min(state.selected + 1, state.items.length - 1);
      renderSelection();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.selected = Math.max(state.selected - 1, 0);
      renderSelection();
    } else if (e.key === "Enter") {
      e.preventDefault();
      execute(state.selected);
    } else if (e.key === "Escape") {
      e.preventDefault();
      close();
    } else if (e.key === "Tab") {
      e.preventDefault(); // mantém o foco na palette
    }
  }

  function open() {
    build();
    state.open = true;
    root.hidden = false;
    input.value = "";
    refresh("");
    input.focus();
  }

  function close() {
    state.open = false;
    state.seq += 1;
    if (root) root.hidden = true;
  }

  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && !e.altKey
        && String(e.key).toLowerCase() === "k") {
      e.preventDefault();
      if (state.open) close(); else open();
    }
  });

  window.PandoraCommandPalette = {
    open: open,
    close: close,
    isOpen: function () { return state.open; },
    register: function (command) {
      if (command && command.id && command.title
          && typeof command.run === "function") {
        extraCommands.push({
          id: command.id, group: command.group || "Comandos",
          title: command.title, hint: command.hint || "",
          keywords: command.keywords || command.title, run: command.run,
        });
      }
    },
  };
})();
