/* 接班的 Service Worker。
 *
 * 只做两件事：让弱网/断网时不白屏，让「加到主屏幕」有资格。
 *
 * 策略是**网络优先**，不是缓存优先。这个项目有一条既有契约：
 * 服务端一更新、手机刷新就能看到（家属端 APK 的说明里就这么写的）。
 * 缓存优先会把这条契约悄悄破掉——护理员刷到旧页面，还以为没生效。
 * 所以：在线永远回源，只有真的连不上才拿上一次存下来的那一份。
 *
 * 三条硬规则：
 *   1. /api/ 一律不碰。带身份、带 CSRF、随时在变，缓存它就是缓存别人的账。
 *   2. sw.js 自己不进缓存，否则改了这个文件下不来。
 *   3. 只缓存同源 GET，且只收 2xx。
 */
const VERSION = "jieban-v1";

/* 预缓存：只放壳和最常用的样式。JS 模块太多、改得太勤，
   交给运行时按需缓存——第一次在线打开过的，之后断网也在。 */
const SHELL = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/assets/favicon.svg",
  "/assets/styles/tokens.css",
  "/assets/styles/app.css",
  "/assets/styles/nurse.css",
  "/assets/styles/elder.css",
  "/assets/styles/family.css",
  "/assets/styles/admin.css",
  "/assets/icons/icon-192.png",
  "/assets/icons/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(VERSION)
      // 逐个加：任何一个 404 都不该让整次安装失败（addAll 是一条绳上的）
      .then((cache) => Promise.all(SHELL.map((url) => cache.add(url).catch(() => null))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;
  if (url.pathname === "/sw.js") return;

  event.respondWith(networkFirst(req));
});

async function networkFirst(req) {
  const cache = await caches.open(VERSION);
  try {
    const res = await fetch(req);
    // 只收同源的 2xx 基本响应；opaque / 206 存进去只会变成一颗哑弹。
    if (res && res.ok && res.type === "basic") {
      cache.put(req, res.clone());
    }
    return res;
  } catch (err) {
    const hit = await cache.match(req);
    if (hit) return hit;
    // 断网时直接点开 /nurse，路径对不上缓存的 /。回壳，让页面自己说「暂时打不开」，
    // 比浏览器那只恐龙清楚。
    if (req.mode === "navigate") {
      const shell = (await cache.match("/")) || (await cache.match("/index.html"));
      if (shell) return shell;
    }
    throw err;
  }
}
