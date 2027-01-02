// TG Stream Service Worker - PWA Offline Support
const CACHE_NAME = 'tgstream-v3';
const ASSET_CACHE = 'tgstream-assets-v3';
const API_CACHE = 'tgstream-api-v3';

// Assets to cache on install (app shell)
const PRECACHE_ASSETS = [
  '/',
  '/manifest.json',
  '/assets/styles/theme.css',
  '/assets/styles/studio.css',
  '/assets/styles/hls.css',
  '/assets/styles/login.css',
  '/assets/styles/admin.css',
  '/assets/scripts/common.js',
  '/assets/scripts/hls.js',
  '/assets/tgstream-icon.png',
  '/assets/tgstream-wordmark.png',
  '/assets/channel_fallback.png',
  '/assets/main_bot.jpg',
  '/assets/helper_bot.jpg',
  '/assets/worker_bot.jpg',
  'https://cdn.jsdelivr.net/npm/hls.js@1.5.18/dist/hls.min.js'
];

// Cache strategies
const CACHE_STRATEGIES = {
  // Cache first, fallback to network - for static assets
  cacheFirst: async (request, cacheName) => {
    const cache = await caches.open(cacheName);
    const cached = await cache.match(request);
    if (cached) return cached;
    try {
      const response = await fetch(request);
      if (response.ok) cache.put(request, response.clone());
      return response;
    } catch {
      return new Response('Offline', { status: 503 });
    }
  },

  // Network first, fallback to cache - for API calls
  networkFirst: async (request, cacheName, maxAge = 30000) => {
    const cache = await caches.open(cacheName);
    try {
      const response = await fetch(request);
      if (response.ok) cache.put(request, response.clone());
      return response;
    } catch {
      const cached = await cache.match(request);
      if (cached) {
        // Check if cached response is stale
        const date = cached.headers.get('date');
        if (date && Date.now() - new Date(date).getTime() < maxAge) {
          return cached;
        }
      }
      return new Response(JSON.stringify({ error: 'Offline', cached: !!cached }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' }
      });
    }
  },

  // Stale while revalidate - for HLS playlists/segments
  staleWhileRevalidate: async (request, cacheName) => {
    const cache = await caches.open(cacheName);
    const cached = await cache.match(request);
    const fetchPromise = fetch(request).then(response => {
      if (response.ok) cache.put(request, response.clone());
      return response;
    }).catch(() => cached);
    return cached || fetchPromise;
  }
};

// Install - precache app shell
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(ASSET_CACHE).then(cache => cache.addAll(PRECACHE_ASSETS))
      .then(() => self.skipWaiting())
  );
});

// Activate - clean old caches
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => 
      Promise.all(keys.filter(k => ![CACHE_NAME, ASSET_CACHE, API_CACHE].includes(k)).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

// Fetch - route requests to appropriate strategy
self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);

  // Skip non-GET requests
  if (request.method !== 'GET') return;

  // Skip cross-origin (except hls.js CDN)
  if (url.origin !== location.origin && !url.href.includes('cdn.jsdelivr.net')) return;

  // Route by path
  if (url.pathname === '/' || url.pathname === '/hls' || url.pathname.startsWith('/assets/')) {
    // App shell & static assets - network first so updates apply immediately
    event.respondWith(CACHE_STRATEGIES.networkFirst(request, ASSET_CACHE, 3600000));
  }
  else if (url.pathname.startsWith('/api/v1/streams') || url.pathname.startsWith('/api/v1/admin/overview')) {
    // API overview - network first (short TTL)
    event.respondWith(CACHE_STRATEGIES.networkFirst(request, API_CACHE, 10000));
  }
  else if (url.pathname.startsWith('/api/')) {
    // Other API - network first (longer TTL)
    event.respondWith(CACHE_STRATEGIES.networkFirst(request, API_CACHE, 60000));
  }
  else if (url.pathname.startsWith('/hls/') && url.pathname.endsWith('.m3u8')) {
    // HLS playlists - stale while revalidate (fresh manifest critical)
    event.respondWith(CACHE_STRATEGIES.staleWhileRevalidate(request, CACHE_NAME));
  }
  else if (url.pathname.startsWith('/hls/') && url.pathname.endsWith('.ts')) {
    // HLS segments - cache first (immutable)
    event.respondWith(CACHE_STRATEGIES.cacheFirst(request, CACHE_NAME));
  }
  else if (url.pathname === '/manifest.json') {
    // Manifest - cache first
    event.respondWith(CACHE_STRATEGIES.cacheFirst(request, ASSET_CACHE));
  }
  else {
    // Default: network first
    event.respondWith(CACHE_STRATEGIES.networkFirst(request, CACHE_NAME));
  }
});

// Background sync for pending actions (when online)
self.addEventListener('sync', event => {
  if (event.tag === 'tgstream-sync') {
    event.waitUntil(syncPendingActions());
  }
});

async function syncPendingActions() {
  // Could queue admin actions (start/stop streams) when offline
  const cache = await caches.open(API_CACHE);
  const requests = await cache.keys();
  // Implementation for queued mutations would go here
}

// Push notifications (future)
self.addEventListener('push', event => {
  if (!event.data) return;
  const data = event.data.json();
  event.waitUntil(
    self.registration.showNotification(data.title || 'TG Stream', {
      body: data.body,
      icon: '/assets/tgstream-icon.png',
      badge: '/assets/tgstream-icon.png',
      data: data.url || '/',
      actions: data.actions || []
    })
  );
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(
    clients.matchAll({ type: 'window' }).then(clientList => {
      for (const client of clientList) {
        if (client.url === event.notification.data && 'focus' in client) {
          return client.focus();
        }
      }
      return clients.openWindow(event.notification.data || '/');
    })
  );
});