/* 会话与视图的唯一来源。

   页面不各自 fetch：登录后拿到 me + csrf，进哪一页由角色决定；
   每次动作的服务端回包直接带着新视图，长轮询发现变化再拉一次。
   订阅者只关心「视图变了」，不关心是谁让它变的。 */
import { get, post, setCsrf, handleUnauthorized } from "./api.js";

export const store = {
  me: null,          // { kind, role, name, title, bed, residentName }
  org: null,
  view: null,
  csrf: "",
  _listeners: new Set(),
  _stopped: true,
  _rev: 0,
  _timer: null,

  on(fn) {
    this._listeners.add(fn);
    return () => this._listeners.delete(fn);
  },

  emit() {
    for (const fn of this._listeners) {
      try { fn(this.view); } catch (exc) { console.error(exc); }
    }
  },

  async loadMe() {
    const data = await get("/api/me");
    this.me = data.session;
    this.org = data.org;
    this.csrf = data.csrf;
    setCsrf(data.csrf);
    return data;
  },

  async loadView() {
    const data = await get("/api/view");
    this.view = data.view;
    this.emit();
    return this.view;
  },

  async act(action, payload) {
    const data = await post("/api/act", Object.assign({ action }, payload || {}));
    if (data.view) {
      this.view = data.view;
      this.emit();
    }
    return data;
  },

  async login(username, password) {
    const data = await post("/api/auth/login", { username, password });
    this.csrf = data.csrf;
    setCsrf(data.csrf);
    return data;
  },

  async logout() {
    try { await post("/api/auth/logout", {}); } catch (exc) { /* 已经过期也一样 */ }
    this.me = null;
    this.view = null;
    setCsrf("");
  },

  /* 跟着服务端的变化走。首帧只对齐版本号，不触发重渲染。 */
  startWatch() {
    if (!this._stopped || !this.me) return;
    this._stopped = false;
    this._rev = 0;
    const loop = async () => {
      while (!this._stopped) {
        try {
          const data = await get("/api/wait?rev=" + encodeURIComponent(this._rev));
          if (this._stopped) return;
          if (this._rev === 0) { this._rev = data.rev; continue; }
          if (data.rev !== this._rev) {
            this._rev = data.rev;
            await this.loadView();
          }
        } catch (exc) {
          if (this._stopped) return;
          await new Promise((done) => setTimeout(done, 2000));
        }
      }
    };
    loop();
  },

  stopWatch() {
    this._stopped = true;
    if (this._timer) clearTimeout(this._timer);
  },

  /* 当前页面对输入框有焦点时，不要整体重渲染——否则打字打到一半就断了。 */
  isTyping() {
    const node = document.activeElement;
    return !!node && (node.tagName === "INPUT" || node.tagName === "TEXTAREA" || node.isContentEditable);
  },
};

handleUnauthorized(() => {
  store.stopWatch();
  if (location.pathname !== "/login" && !location.pathname.startsWith("/join")) {
    location.replace("/login");
  }
});
