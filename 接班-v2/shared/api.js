/* 四个前端应用共用的最小客户端：只做三件事——认 token、拉视图、发动作。
   每个应用自己的业务逻辑在自己的 app.js 里，这里不掺和。 */
window.JB = (function () {
  const token = new URLSearchParams(location.search).get('t') || '';

  const esc = s => String(s == null ? '' : s)
    .replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  async function j(method, path, body) {
    const opt = { method, headers: { 'Content-Type': 'application/json' } };
    if (body) opt.body = JSON.stringify(body);
    const r = await fetch(path + (path.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(token), opt);
    const data = await r.json().catch(() => ({ ok: false, error: '响应不是 JSON' }));
    if (!r.ok || data.ok === false) throw Object.assign(new Error(data.error || ('HTTP ' + r.status)), { status: r.status });
    return data;
  }

  return {
    token,
    esc,
    session: () => j('GET', '/api/session'),
    view: () => j('GET', '/api/view'),
    act: body => j('POST', '/api/act', body),
    inspect: () => j('GET', '/api/inspect'),

    /* 没有 token 或 token 不对时，页面不该白屏，要说清楚该从哪进。 */
    renderAuthError(err) {
      document.body.innerHTML =
        '<div style="max-width:640px;margin:14vh auto;padding:32px;font:16px/1.7 -apple-system,PingFang SC,sans-serif;color:#2A231D">'
        + '<h2 style="font-size:28px;margin:0 0 12px">这个设备没被授权</h2>'
        + '<p style="color:#6F6558">' + esc(err.message) + '</p>'
        + '<p style="color:#6F6558">每个端都有自己的入口和身份，不能互相打开。请用对应设备的地址访问。</p>'
        + '<pre style="background:#F4EEE0;padding:14px;border-radius:10px;overflow:auto">'
        + esc(location.origin) + '/console/</pre></div>';
    }
  };
})();
