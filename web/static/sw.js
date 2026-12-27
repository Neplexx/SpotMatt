const CACHE_NAME = 'spotmatt-pwa-v4';
const COVER_CACHE = 'spotmatt-covers-v1';
const MAX_COVERS = 300;
const NETWORK_TIMEOUT_MS = 2500;

self.addEventListener('install', (event) => {
  const scopeUrl = self.registration.scope;
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll([scopeUrl, `${scopeUrl}manifest.webmanifest`]).catch(() => {}))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  const keep = new Set([CACHE_NAME, COVER_CACHE]);
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => !keep.has(k)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

async function trimCoverCache() {
  const cache = await caches.open(COVER_CACHE);
  const keys = await cache.keys();
  if (keys.length > MAX_COVERS) {
    const excess = keys.slice(0, keys.length - MAX_COVERS);
    await Promise.all(excess.map((req) => cache.delete(req)));
  }
}

function fetchWithTimeout(request, ms) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('network-timeout')), ms);
    fetch(request).then(
      (res) => { clearTimeout(timer); resolve(res); },
      (err) => { clearTimeout(timer); reject(err); }
    );
  });
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  if (url.pathname.startsWith('/api/') || url.pathname === '/api') return;
  if (request.method !== 'GET') return;
  if (url.pathname.endsWith('/sw.js')) return;

  const isFontOrigin =
    url.origin === 'https://fonts.googleapis.com' || url.origin === 'https://fonts.gstatic.com';
  const isCoverOrigin = url.origin === 'https://i.scdn.co';

  if (url.origin !== self.location.origin && !isFontOrigin && !isCoverOrigin) return;

  // Pochettes Spotify : cache-first plafonné (~300 images)
  if (isCoverOrigin) {
    event.respondWith(
      caches.open(COVER_CACHE).then(async (cache) => {
        const cached = await cache.match(request);
        if (cached) return cached;
        try {
          const res = await fetch(request);
          if (res && (res.status === 200 || res.type === 'opaque')) {
            cache.put(request, res.clone()).then(trimCoverCache).catch(() => {});
          }
          return res;
        } catch {
          return Response.error();
        }
      })
    );
    return;
  }

  // Assets immutables SvelteKit & polices : cache-first instantané
  const isImmutable = url.pathname.includes('/_app/immutable/');
  if (isFontOrigin || isImmutable) {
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

  // Pages & autres ressources locales : network-first avec délai court
  event.respondWith(
    fetchWithTimeout(request, NETWORK_TIMEOUT_MS)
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
