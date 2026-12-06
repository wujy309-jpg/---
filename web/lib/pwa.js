/* PWA 注册。
 *
 * 只在安全上下文里注册：https，或者 localhost。内网 http://10.x.x.x 下
 * navigator.serviceWorker 根本不存在——那是浏览器的规矩，不是我们的判断。
 * 注册不上就静默跳过，一行代码都不影响交班本身。
 */
export function initPwa() {
  if (!("serviceWorker" in navigator)) return;
  if (!window.isSecureContext) return;
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch((err) => {
      // 不该因为装不上 SW 就让护理员交不了班；留一句给排查的人。
      console.warn("PWA 注册失败：", (err && err.message) || err);
    });
  });
}

/** 有没有被装成独立应用（主屏幕打开、没有地址栏） */
export function isStandalone() {
  return (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
    window.navigator.standalone === true;
}
