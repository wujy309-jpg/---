/* 四个前端应用共用的最小客户端：认身份、拉视图、发动作。
   每个应用自己的业务逻辑在自己的 app.js 里，这里不掺和。

   身份怎么来的：页面带着 ?t=<设备凭证> 打开 → 这里换一个会话 id →
   立刻把 URL 上的 t 抹掉 → 会话存 sessionStorage（按标签页隔离）。
   之后所有请求都带 Authorization: Bearer <会话 id>。
   所以同一个浏览器开五个标签页演示四个端，身份不会互相覆盖。 */
window.JB = (function () {
  const KEY = 'jb_sid';
  let sid = sessionStorage.getItem(KEY) || '';
  const initialToken = new URLSearchParams(location.search).get('t') || '';
  let booting = null;

  const esc = s => String(s == null ? '' : s)
    .replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function headers(extra) {
    return Object.assign({}, extra || {}, sid ? { Authorization: 'Bearer ' + sid } : {});
  }

  function stripToken() {
    if (!location.search) return;
    const q = new URLSearchParams(location.search);
    if (!q.has('t')) return;
    q.delete('t');
    const qs = q.toString();
    history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
  }

  async function bootstrap() {
    if (sid) { stripToken(); return; }
    if (!initialToken) return;              // 没有凭证：让第一次请求去拿 401，由页面说清楚
    const r = await fetch('/api/session', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: initialToken }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) {
      throw Object.assign(new Error(data.error || '设备未授权'), { status: r.status || 401 });
    }
    sid = data.sid;
    sessionStorage.setItem(KEY, sid);
    stripToken();
  }

  function ensure() {
    if (!booting) booting = bootstrap();
    return booting;
  }

  async function j(method, path, body) {
    await ensure();
    const opt = { method, headers: headers({ 'Content-Type': 'application/json' }) };
    if (body) opt.body = JSON.stringify(body);
    const r = await fetch(path, opt);
    const data = await r.json().catch(() => ({ ok: false, error: '响应不是 JSON' }));
    if (!r.ok || data.ok === false) {
      throw Object.assign(new Error(data.error || ('HTTP ' + r.status)), { status: r.status });
    }
    return data;
  }

  return {
    esc,
    headers,
    session: () => j('GET', '/api/session'),
    view: () => j('GET', '/api/view'),
    act: body => j('POST', '/api/act', body),
    inspect: () => j('GET', '/api/inspect'),
    wait: rev => j('GET', '/api/wait?rev=' + encodeURIComponent(rev)),

    /* 跟着服务端的变化走。长轮询：有改动立刻回来，没改动 20 秒后回来继续等。
       返回一个停止函数——页面切走时调用，别把连接挂在那里。
       回调只在「别人改了」时触发；第一次拿到的版本号只用来对齐，不触发渲染。 */
    watch(onChange) {
      let rev = 0, stopped = false, failures = 0;
      (async () => {
        while (!stopped) {
          try {
            const r = await j('GET', '/api/wait?rev=' + encodeURIComponent(rev));
            if (stopped) break;
            failures = 0;
            if (rev === 0) { rev = r.rev; continue; }      // 首帧只对齐
            if (r.rev !== rev) { rev = r.rev; onChange(); }
          } catch (e) {
            if (stopped) break;
            failures += 1;
            // 网络断了就退化成慢一点的轮询，别让页面看起来死掉
            await new Promise(done => setTimeout(done, Math.min(8000, 800 * failures)));
          }
        }
      })();
      return () => { stopped = true; };
    },
    logout: async () => { try { await j('POST', '/api/logout'); } catch (e) { } sessionStorage.removeItem(KEY); sid = ''; },

    /* 没有身份或身份过期时，页面不该白屏，要说清楚下一步。
       注意：地址栏里已经没有凭证了，所以这里给出的是入口页，不是带 token 的地址。 */
    renderAuthError(err) {
      const expired = /设备|凭证|会话|授權|授权/.test(err.message || '');
      document.body.innerHTML =
        '<div style="max-width:640px;margin:14vh auto;padding:32px;font:16px/1.7 -apple-system,PingFang SC,sans-serif;color:#2A231D">'
        + '<h2 style="font-size:28px;margin:0 0 12px">这个标签页没有授权</h2>'
        + '<p style="color:#6F6558">' + esc(err.message) + '</p>'
        + '<p style="color:#6F6558">' + (expired
          ? '会话过期或凭证无效。请从演示控制台重新打开这个端。'
          : '每个端都有自己的入口和身份，不能互相打开。') + '</p>'
        + '<p style="color:#6F6558">入口页：</p>'
        + '<pre style="background:#F4EEE0;padding:14px;border-radius:10px;overflow:auto">'
        + esc(location.origin) + '/</pre></div>';
    }
  };
})();
