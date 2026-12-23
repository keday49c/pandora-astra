/* Pandora Astra — service worker (PWA, seção 65).
 *
 * Cache SELETIVO só da casca pública do app (HTML/CSS/JS/logo/offline).
 * NUNCA cacheia /api/ nem qualquer dado do usuário: requisições de API
 * e métodos não-GET passam direto para a rede, sem tocar no cache.
 * Navegação é network-first (conteúdo sempre fresco quando online) e
 * cai para /offline.html quando não há rede.
 */
const CACHE = "pandora-shell-v1";
const SHELL = [
  "/offline.html",
  "/styles.css",
  "/app.js",
  "/manifest.webmanifest",
  "/assets/logo.svg",
  "/assets/favicon.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return; // escrita: sempre rede
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/health")) {
    return; // API e health: nunca cachear dados do usuário
  }

  if (request.mode === "navigate") {
    // Network-first: página fresca online; offline.html sem rede.
    event.respondWith(
      fetch(request).catch(() => caches.match("/offline.html"))
    );
    return;
  }

  if (SHELL.includes(url.pathname)) {
    // Casca: stale-while-revalidate (rápido, atualiza em segundo plano).
    event.respondWith(
      caches.match(request).then((cached) => {
        const refresh = fetch(request).then((response) => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE).then((cache) => cache.put(request, copy));
          }
          return response;
        }).catch(() => cached);
        return cached || refresh;
      })
    );
  }
  // Qualquer outra coisa: rede direta, sem cache.
});
