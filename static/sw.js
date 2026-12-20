// Keeps the last page on the phone (for when there is no connection) and shows alerts.
const CACHE = 'training-v2', DATA = 'training-data';
const HOME = new URL(self.registration.scope).pathname;
const WAIT_MS = 8000;

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE)
    .then(c => c.addAll(['manifest.webmanifest', 'icon-180.png', 'icon-192.png']))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(ks => Promise.all(ks.filter(k => k !== CACHE && k !== DATA).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

async function home(request) {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(HOME);
  const fresh = fetch(request).then(async r => {
    if (r.ok && r.type === 'basic' && !r.redirected) await cache.put(HOME, r.clone());
    return r.status >= 500 && saved ? saved : r; // 5xx: the dashboard program is not running
  });
  if (!saved) return fresh;
  const late = new Promise(done => setTimeout(() => done(saved), WAIT_MS));
  return Promise.race([fresh, late]).catch(() => saved);
}

self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || !u.pathname.startsWith(HOME)) return;
  const name = u.pathname.slice(HOME.length);
  if (e.request.mode === 'navigate' && name === '') e.respondWith(home(e.request));
  else if (/^(icon-\w+\.png|manifest\.webmanifest)$/.test(name))
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));
});

self.addEventListener('push', e => {
  let m = {};
  try { m = e.data.json(); } catch (err) { /* still show something: iOS requires it */ }
  e.waitUntil(self.registration.showNotification(m.title || 'Training dashboard', {
    body: m.body || 'Open the dashboard for details.', icon: 'icon-192.png', badge: 'icon-192.png'
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(ws =>
    ws.length ? ws[0].focus() : self.clients.openWindow(HOME)));
});
