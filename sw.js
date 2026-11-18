const CACHE_NAME = 'spotmatt-pwa-v3';

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  const isFontOrigin =
    url.origin === 'https://fonts.googleapis.com' || url.origin === 'https://fonts.gstatic.com';

  // Jamais d'interception des appels API Python
  if (url.pathname.startsWith('/api/') || url.pathname === '/api') return;
  if (request.method !== 'GET') return;
  if (url.origin !== self.location.origin && !isFontOrigin) return;
  // Ne jamais gérer le SW lui-même
  if (url.pathname.endsWith('/sw.js')) return;

  // Cache-first pour les polices Google Fonts (Outfit & Material Icons) hors-ligne
  if (isFontOrigin) {
    event.respondWith(
      caches.match(request).then((cached) => {
        if (cached) return cached;
        return fetch(request)
          .then((res) => {
            if (res && (res.status === 200 || res.type === 'opaque')) {
              const clone = res.clone();
              caches.open(CACHE_NAME).then((c) => c.put(request, clone)).catch(() => {});
            }
            return res;
          })
          .catch(() => Response.error());
      })
    );
    return;
  }

  // Network-first : toujours la version fraîche, cache seulement en secours hors-ligne
  event.respondWith(
    fetch(request)
      .then((res) => {
        if (res && res.status === 200) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(request, clone)).catch(() => {});
        }
        return res;
      })
      .catch(async () => {
        const cached = await caches.match(request);
        if (cached) return cached;
        if (request.mode === 'navigate') {
          const shell = await caches.match(self.registration.scope);
          if (shell) return shell;
        }
        return Response.error();
      })
  );
});
