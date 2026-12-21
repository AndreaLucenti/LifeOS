// Service worker di Life OS: rende la pagina installabile e utilizzabile anche senza rete.
// La pagina va sempre chiesta prima alla rete; la copia salvata si usa solo quando la rete manca, oppure
// quando il server risponde 304 (non è cambiata). Lo stesso per /api/profilo.js, il profilo dell'utente collegato.
// Login e salvataggi (/accesso, il resto di /api) non passano mai dalla cache.
//
// Perché la domanda «è cambiata?» la fa questo file e non il browser da solo: Cloudflare toglie l'ETag dalle
// risposte HTML, quindi il browser non saprebbe cosa chiedere. L'ETag del server è W/"<primi 32 caratteri esadecimali
// dello SHA-256 della pagina servita>": qui lo si ricalcola sulla copia in cache e lo si manda in If-None-Match.
const VERSIONE = "lifeos-v2";
const ALTRI = ["manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/icon-maskable-512.png", "icons/apple-touch-icon.png", "icons/favicon-32.png",
               "vendor/gsap.min.js", "vendor/Flip.min.js", "vendor/lenis.min.js"];
const PAGINA = "./";

const impronta = buf => crypto.subtle.digest("SHA-256", buf)
  .then(h => Array.from(new Uint8Array(h), b => b.toString(16).padStart(2, "0")).join("").slice(0, 32));

// Mette in cache la pagina con la sua impronta nell'intestazione X-Lifeos-Versione.
async function salvaPagina(r) {
  const buf = await r.arrayBuffer();
  const h = new Headers(r.headers);
  h.set("X-Lifeos-Versione", await impronta(buf));
  await (await caches.open(VERSIONE)).put(PAGINA, new Response(buf, { status: 200, headers: h }));
}

self.addEventListener("install", e => {
  e.waitUntil((async () => {
    const c = await caches.open(VERSIONE);
    await Promise.all(ALTRI.map(u => c.add(new Request(u, { credentials: "same-origin" })).catch(() => {})));
    // La pagina: si tiene quella della versione precedente (la prossima apertura la riconvalida), così
    // aggiornare il service worker non fa riscaricare la pagina.
    const vecchia = await caches.match(PAGINA);
    if (vecchia && vecchia.headers.get("X-Lifeos-Versione")) await c.put(PAGINA, vecchia);
    else await fetch(PAGINA, { credentials: "same-origin", redirect: "manual" })
      .then(r => r.ok && r.type === "basic" ? salvaPagina(r) : null).catch(() => {});
    const profilo = await caches.match("api/profilo.js");
    if (profilo) await c.put("api/profilo.js", profilo);
    await self.skipWaiting();
  })());
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSIONE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname === "/api/profilo.js") {
    // rete prima; offline l'ultimo profilo arrivato (la pagina poi usa la sua copia locale più recente)
    e.respondWith(fetch(req).then(r => {
      if (r.ok && r.headers.get("X-Lifeos-Profilo")) { const copia = r.clone(); caches.open(VERSIONE).then(c => c.put("api/profilo.js", copia)); }
      return r;
    }).catch(() => caches.match("api/profilo.js").then(r => r || Response.error())));
    return;
  }
  if (/^\/(api|accesso)(\/|$)/.test(url.pathname)) return;
  if (req.mode === "navigate") {
    if (url.pathname !== "/" && url.pathname !== "/index.html") return;
    e.respondWith((async () => {
      const copia = await caches.match(PAGINA);
      const v = copia && copia.headers.get("X-Lifeos-Versione");
      let r;
      try {
        // Il server controlla comunque la sessione: senza login risponde con il rinvio, mai con 304.
        r = await fetch(req.url, { credentials: "same-origin", redirect: "manual", cache: "no-store",
                                   headers: v ? { "If-None-Match": `W/"${v}"` } : {} });
      } catch (err) {
        return copia || Response.error();   // offline
      }
      if (r.status === 304 && copia) return copia;
      if (r.ok && r.type === "basic") e.waitUntil(salvaPagina(r.clone()));
      return r;   // pagina nuova, rinvio al login (opaqueredirect) o errore
    })());
    return;
  }
  // icone, manifest, GSAP e Lenis: dalla cache, aggiornati in sottofondo
  e.respondWith(caches.match(req).then(hit => {
    const rete = fetch(req).then(r => { if (r.ok) { const copia = r.clone(); caches.open(VERSIONE).then(c => c.put(req, copia)); } return r; });
    return hit || rete;
  }));
});
