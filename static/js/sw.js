// GlucoSense service worker: makes the app installable and shows an offline page when the network is down.
// Pages are always fetched fresh (they hold personal data, so they are never cached); only static files are.
const CACHE = 'glucosense-v1';
const STATIC = ['/offline', '/static/css/style.css', '/static/fonts/atkinson-400.woff2',
                '/static/fonts/atkinson-700.woff2', '/static/favicon.svg', '/static/icons/icon-192.png'];

self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(STATIC)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).catch(() => caches.match('/offline')));
  } else if (new URL(req.url).pathname.startsWith('/static/')) {
    e.respondWith(caches.match(req).then(hit => hit || fetch(req)));
  }
});
