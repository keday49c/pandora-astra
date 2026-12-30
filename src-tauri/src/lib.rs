//! Pandora Astra — shell Tauri 2 (app cliente multiplataforma).
//!
//! Empacota o frontend estático atual (../frontend) sem alterá-lo.
//! As chamadas relativas `/api/...` são redirecionadas para o servidor
//! https://astra.lamayoai.com por um initialization_script; nenhum
//! segredo vai no pacote — GPT-6.3, motores pesados, pagamentos e
//! banco continuam no servidor.
//!
//! PENDÊNCIA CONHECIDA (backend, quando a Azure voltar): liberar CORS
//! para a origem do Tauri (`tauri://localhost` no Linux/macOS,
//! `http://tauri.localhost` no Windows) e permitir o cookie de sessão
//! cross-site (`SameSite=None; Secure`) ou emitir token para o app —
//! sem isso o login por cookie não atravessa do app para a API.

use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

/// Origem pública do servidor da Astra.
const API_ORIGIN: &str = "https://astra.lamayoai.com";

/// Script injetado antes de qualquer script da página:
/// 1. restaura a rota SPA guardada pelo interceptador de navegação
///    (o frontend decide a tela por `location.pathname`);
/// 2. reescreve fetch/XMLHttpRequest/EventSource de `/api/...`
///    para a origem pública, forçando `credentials: "include"`
///    (o frontend usa "same-origin", que não enviaria o cookie);
/// 3. corrige atributos src/href `/api/...` criados dinamicamente
///    (players de áudio/vídeo, downloads, imagens de artefatos).
const INIT_SCRIPT: &str = r#"
(function () {
  "use strict";
  var API_ORIGIN = "https://astra.lamayoai.com";
  window.__PANDORA_APP__ = true;

  // 1. Rota SPA restaurada antes de o app.js ler location.pathname.
  try {
    var rota = sessionStorage.getItem("pa-route");
    if (rota) {
      sessionStorage.removeItem("pa-route");
      history.replaceState(null, "", rota);
    }
  } catch (e) { /* sessionStorage indisponível: segue na home */ }

  function rewrite(url) {
    if (typeof url !== "string") return null;
    if (url.indexOf("/api/") === 0) return API_ORIGIN + url;
    return null;
  }

  // 2a. fetch
  var origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input
      : (input && typeof input.url === "string" ? input.url : null);
    var novo = url ? rewrite(url) : null;
    if (!novo) return origFetch(input, init);
    init = Object.assign({}, init || {}, { credentials: "include" });
    // Servidor fora do ar não pode travar a abertura do app: GETs de
    // API (ex.: /auth/me no boot) ganham teto de 10s. POSTs de
    // geração longa e downloads ficam sem teto.
    var metodo = (init.method || (input && input.method) || "GET").toUpperCase();
    if (metodo === "GET" && !init.signal && novo.indexOf("/download") === -1
        && window.AbortSignal && AbortSignal.timeout) {
      init.signal = AbortSignal.timeout(10000);
    }
    if (typeof input === "string") return origFetch(novo, init);
    return origFetch(new Request(novo, input), init);
  };

  // 2b. XMLHttpRequest
  var origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    var novo = rewrite(url);
    if (novo) {
      this.withCredentials = true;
      arguments[1] = novo;
    }
    return origOpen.apply(this, arguments);
  };

  // 2c. EventSource (streaming, se usado)
  if (window.EventSource) {
    var OrigES = window.EventSource;
    window.EventSource = function (url, config) {
      var novo = rewrite(url);
      return new OrigES(novo || url,
        novo ? Object.assign({}, config || {}, { withCredentials: true }) : config);
    };
    window.EventSource.prototype = OrigES.prototype;
  }

  // 3. src/href dinâmicos apontando para /api/...
  function fixEl(el) {
    ["src", "href"].forEach(function (attr) {
      var v = el.getAttribute && el.getAttribute(attr);
      var novo = v ? rewrite(v) : null;
      if (novo) el.setAttribute(attr, novo);
    });
  }
  function fixTree(root) {
    if (!root || root.nodeType !== 1) return;
    fixEl(root);
    root.querySelectorAll("[src^='/api/'], [href^='/api/']").forEach(fixEl);
  }
  document.addEventListener("DOMContentLoaded", function () {
    fixTree(document.body);
    new MutationObserver(function (muts) {
      muts.forEach(function (m) {
        m.addedNodes.forEach(fixTree);
        if (m.type === "attributes") fixEl(m.target);
      });
    }).observe(document.body, {
      childList: true, subtree: true,
      attributes: true, attributeFilter: ["src", "href"]
    });
  });
})();
"#;

/// Abre URL externa no navegador do sistema (links externos e o
/// início do login Google não podem substituir a interface do app).
fn open_external(url: &str) {
    #[cfg(target_os = "linux")]
    let _ = std::process::Command::new("xdg-open").arg(url).spawn();
    #[cfg(target_os = "macos")]
    let _ = std::process::Command::new("open").arg(url).spawn();
    #[cfg(target_os = "windows")]
    let _ = std::process::Command::new("cmd")
        .args(["/C", "start", "", url])
        .spawn();
    #[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows")))]
    let _ = url;
}

pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let handle = app.handle().clone();
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Pandora Astra")
                .inner_size(1280.0, 800.0)
                .min_inner_size(360.0, 560.0)
                .initialization_script(INIT_SCRIPT)
                .on_navigation(move |url| {
                    let scheme = url.scheme();
                    let host = url.host_str().unwrap_or("");
                    let local = scheme == "tauri"
                        || host == "tauri.localhost"
                        || host == "localhost";
                    if !local {
                        // Link externo: navegador do sistema, app intacto.
                        if scheme == "http" || scheme == "https" {
                            open_external(url.as_str());
                        }
                        return false;
                    }
                    let path = url.path().to_string();
                    if path.starts_with("/api/") {
                        // Ex.: /api/v1/auth/google/start — abre fora;
                        // a sessão não volta sozinha para o app
                        // (pendência: deep link de retorno do OAuth).
                        open_external(&format!("{API_ORIGIN}{path}"));
                        return false;
                    }
                    // Arquivo real do pacote (tem extensão) ou raiz: segue.
                    let last = path.rsplit('/').next().unwrap_or("");
                    if path == "/" || last.contains('.') {
                        return true;
                    }
                    // Rota SPA (/entrar, /planos, /en/...): o pacote só
                    // tem index.html. Guarda a rota e recarrega a raiz;
                    // o INIT_SCRIPT restaura o pathname antes do app.js.
                    let rota = match url.query() {
                        Some(q) => format!("{path}?{q}"),
                        None => path,
                    };
                    if let Some(win) = handle.get_webview_window("main") {
                        let js = format!(
                            "try{{sessionStorage.setItem('pa-route',{});}}catch(e){{}}location.replace('/');",
                            serde_json::to_string(&rota).unwrap_or_else(|_| "\"/\"".into())
                        );
                        let _ = win.eval(&js);
                    }
                    false
                })
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("erro ao executar o Pandora Astra");
}
