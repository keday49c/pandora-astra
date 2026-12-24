// Página /baixar: mostra versão, tamanho e SHA-256 reais do instalador
// publicado (GET /api/v1/downloads/windows) ou o estado honesto.
(function () {
  // Respeita o tema salvo no app (claro/escuro); padrão escuro.
  try {
    var theme = localStorage.getItem("pandora-theme");
    if (theme === "light" || theme === "dark") {
      document.documentElement.dataset.theme = theme;
    }
  } catch (e) { /* sem localStorage: mantém o padrão */ }
  var box = document.getElementById("download-box");
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fmtSize(bytes) {
    if (bytes == null) return "—";
    var mb = bytes / (1024 * 1024);
    return mb >= 1 ? mb.toFixed(1).replace(".", ",") + " MB (" + bytes + " bytes)"
                   : Math.ceil(bytes / 1024) + " KB (" + bytes + " bytes)";
  }
  fetch("/api/v1/downloads/windows")
    .then(function (r) { return r.json(); })
    .then(function (info) {
      if (!info.available) {
        box.innerHTML = '<p class="banner"><strong>Instalador ainda não publicado.</strong> ' +
          esc(info.reason || "") + "</p>";
        return;
      }
      box.innerHTML =
        '<p><a class="btn btn-primary" href="' + esc(info.download_url) + '" download>' +
        "Baixar " + esc(info.file) + "</a></p>" +
        '<p class="muted small">Versão ' + esc(info.version) + " · Windows 64 bits · " +
        fmtSize(info.size_bytes) + "<br>SHA-256: <code style=\"word-break:break-all\">" +
        esc(info.sha256) + "</code></p>";
    })
    .catch(function () {
      box.innerHTML = '<p class="banner">Não foi possível verificar o instalador agora. Tente recarregar a página.</p>';
    });
})();
