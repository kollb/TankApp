/* TankApp Service Worker: nur die App-Shell offline (B10).
   Die Shell-Version ist die **App-Version** (beim Build gestempelt): Ein
   GUI-Update bekommt damit einen neuen Cache-Namen und meldet sich beim
   wartenden Worker an die Ansicht („Neue Version verfügbar“) — statt eines
   festen „…-v1“, das eine alte Shell unsichtbar weiterlaufen ließ.

   **Kein API-Cache.** Antworten unter `/api/` werden nie in CacheStorage
   abgelegt: Sie können Belege, `personal_stats` oder `live_advice` enthalten,
   und CacheStorage kennt weder Bearer-Token noch dessen Entzug. Ein
   abgelaufener persönlicher Stand darf nicht als aktuell erscheinen; die
   Ansicht zeigt Offline ehrlich das Alter, sie erfindet keine Preise. Ein
   früherer `tankapp-api-v1`-Cache wird beim Aktivieren abgeräumt. */
const VERSION = "__APP_VERSION__";
const SHELL = `tankapp-shell-${VERSION}`;
// Altlast aus Versionen mit API-Cache: beim Aktivieren löschen. Ohne diese
// Liste bliebe ein alter `tankapp-api-v1`-Stand liegen und `caches.match`
// könnte ihn weiter bedienen, obwohl hier bewusst nichts mehr abgelegt wird.
const LEGACY_API_CACHES = ["tankapp-api-v1"];

self.addEventListener("install", (event) => {
  // Kein automatisches skipWaiting (B10): Die neue Shell wartet, bis die
  // Ansicht sie anfordert — sonst tauscht sie sich mitten im Betrieb unter
  // der laufenden Seite aus, ohne dass jemand davon erfährt.
  event.waitUntil(
    caches
      .open(SHELL)
      .then((cache) => cache.addAll(["/", "/manifest.json", "/icon.svg"])),
  );
});

// B10: „Neu laden“ in der Ansicht fordert die Übernahme an; die Version
// beantwortet die Frage, welcher Stand dort läuft.
self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "SKIP_WAITING") {
    self.skipWaiting();
    return;
  }
  if (data.type === "VERSION" && event.source) {
    event.source.postMessage({ type: "VERSION", version: VERSION });
  }
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k !== SHELL && !LEGACY_API_CACHES.includes(k))
            .map((k) => caches.delete(k)),
        ),
      )
      .then(() =>
        Promise.all(LEGACY_API_CACHES.map((name) => caches.delete(name))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith("/api/")) {
    // API-Antworten werden nie in CacheStorage abgelegt. Das ist absichtlich
    // network-first ohne Offline-Fallback: Antworten können Belege,
    // personal_stats oder live_advice enthalten, und CacheStorage kennt weder
    // Bearer-Token noch dessen Entzug. Vor allem darf ein abgelaufenes
    // persönliches Ergebnis nicht als vermeintlich aktueller Stand erscheinen.
    // Die Netzantwort wird unverändert zurückgegeben; kein Clone übernimmt
    // ihren bereits gelesenen Body.
    event.respondWith(fetch(request));
    return;
  }

  event.respondWith(
    caches.match(request).then(
      (cached) =>
        cached ||
        fetch(request).then((response) => {
          if (response.ok && request.destination !== "document") {
            const copy = response.clone();
            caches.open(SHELL).then((cache) => cache.put(request, copy));
          }
          return response;
        }),
    ),
  );
});
