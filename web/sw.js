/* 离线缓存：只缓存外壳（HTML/JS/CSS/图标），接口一律不缓存。
   交接数据一定是最新的——缓存一份旧交接单比离线打不开更危险。 */
const CACHE = 'jb-shell-v3';
const SHELL = [
  '/', '/app.js',
  '/assets/styles/tokens.css', '/assets/styles/app.css',
  '/assets/styles/nurse.css', '/assets/styles/elder.css',
  '/assets/styles/family.css', '/assets/styles/admin.css',
  '/assets/favicon.svg', '/assets/icon.svg'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  /* 接口永远回源：宁可转圈，不可给旧数据。 */
  if (url.pathname.startsWith('/api/')) return;

  event.respondWith(
    fetch(req)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
        return res;
      })
      .catch(() => caches.match(req).then((hit) => hit || caches.match('/')))
  );
});
