/* 应用入口：认一次身份，然后按角色进对应页面。
   页面不是四份 HTML，是同一个壳 + 四个视图模块；服务端仍然按角色裁剪数据。 */
import { get } from "./lib/api.js";
import { store } from "./lib/store.js";
import { esc } from "./lib/dom.js";
import * as auth from "./views/auth.js";
import * as nurse from "./views/nurse.js";
import * as elder from "./views/elder.js";
import * as family from "./views/family.js";
import * as admin from "./views/admin.js";

const app = document.getElementById("app");
const ROLE_HOME = { nurse: "/nurse", relief: "/nurse", elder: "/elder", family: "/family", admin: "/admin" };
const MODULES = { nurse, relief: nurse, elder, family, admin };
const SHELL_ROLES = new Set(["nurse", "relief", "admin"]);

let cleanup = null;
let subs = [];

function dispose() {
  subs.forEach((off) => { try { off(); } catch (exc) { /* noop */ } });
  subs = [];
  if (cleanup) { try { cleanup(); } catch (exc) { /* noop */ } cleanup = null; }
  store.stopWatch();
}

function fatal(message) {
  app.innerHTML =
    '<div class="auth"><div class="auth-card">' +
      '<div class="auth-brand"><b>接班</b><span>暂时打不开</span></div>' +
      '<p class="auth-lead">' + esc(message || "服务器没有响应") + "</p>" +
      '<button class="btn block" onclick="location.reload()">重试</button>' +
    "</div></div>";
}

function topbar(role, home) {
  const me = store.me;
  const orgName = (store.org && (store.org.shortName || store.org.name)) || "";
  const nav = role === "admin"
    ? '<nav class="nav"><a href="/admin" data-on="1">看板与名册</a></nav>'
    : '<nav class="nav"><a href="/nurse" data-on="1">交班</a></nav>';
  return (
    '<header class="topbar">' +
      '<a class="brand" href="' + home + '">接班<small>' + esc(orgName) + "</small></a>" +
      nav +
      '<div class="spacer"></div>' +
      '<div class="clock" id="clock">--:--</div>' +
      '<div class="who"><b>' + esc(me.name) + "</b><br>" + esc(me.title || "") + "</div>" +
      '<button class="tbtn" id="logoutBtn">退出</button>' +
    "</header>"
  );
}

function paintClock() {
  const node = document.getElementById("clock");
  if (node && store.view && store.view.clock) node.textContent = store.view.clock;
}

async function renderApp() {
  dispose();
  const role = store.me.role;
  const home = ROLE_HOME[role] || "/admin";
  const shell = SHELL_ROLES.has(role);

  app.innerHTML = shell
    ? topbar(role, home) + '<main class="main" id="view"></main>'
    : '<main class="main" id="view"></main>';

  document.getElementById("logoutBtn")?.addEventListener("click", async () => {
    await store.logout();
    location.replace("/login");
  });

  const mod = MODULES[role];
  const root = document.getElementById("view");
  try {
    const maybe = mod.mount(root);
    cleanup = typeof maybe === "function" ? maybe : null;
  } catch (exc) {
    console.error(exc);
    root.innerHTML = '<div class="wrap"><div class="errline">这个页面没渲染出来：' + esc(exc.message) + "</div></div>";
    return;
  }

  subs.push(store.on(paintClock));
  paintClock();
  store.startWatch();
}

async function boot() {
  let bootstrap;
  try {
    bootstrap = await get("/api/bootstrap");
  } catch (exc) {
    fatal(exc.message);
    return;
  }

  const path = location.pathname;

  if (bootstrap.needsSetup) {
    if (path !== "/setup") {
      location.replace("/setup");
      return;
    }
    app.innerHTML = "";
    auth.mountSetup(app);
    return;
  }

  if (path === "/setup") {
    go("/login", true);
    return boot();
  }

  if (path === "/join") {
    app.innerHTML = "";
    auth.mountJoin(app, new URLSearchParams(location.search).get("code") || "");
    return;
  }

  /* 没登录就别去撞 /api/me：那会在控制台留一条没意义的 401。 */
  if (!bootstrap.signedIn) {
    if (path !== "/login") {
      location.replace("/login");
      return;
    }
    app.innerHTML = "";
    auth.mountLogin(app);
    return;
  }

  let me;
  try {
    me = await store.loadMe();
  } catch (exc) {
    if (path !== "/login") go("/login", true);
    app.innerHTML = "";
    auth.mountLogin(app);
    return;
  }

  const role = me.session.role;
  const home = ROLE_HOME[role] || "/admin";
  if (path !== home) {
    location.replace(home);
    return;
  }
  return renderApp();
}

window.addEventListener("popstate", () => { boot(); });
boot();

/* 装到桌面 + 断网也有壳。只在安全上下文（https / localhost）里注册，
   局域网 http 打开时浏览器本来就不给 Service Worker，静默跳过即可。 */
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => { /* 演示环境不装也不影响用 */ });
  });
}
