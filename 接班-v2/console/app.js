/* 演示控制台。只做三件事：给出四个入口、显示真相源、重置。
   它不属于任何一个端，也不该出现在产品截图里。 */
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const origin = location.origin;

/* 四个应用。护理端是一个应用、两个岗位——不是两个项目。 */
const APPS = [
  {
    name: '护理端', url: '/nurse/',
    desc: '一个应用，两个岗位。同一块护士站平板，换身份就换内容。',
    roles: [
      ['交班', 'nurse-li', '李秀莲（白班护理员）· 口述交班、生成交接单、确认接班'],
      ['替班', 'relief-zhou', '小周（夜班新人）· 只能问画像和更正；看不到交班四格'],
    ],
  },
  { name: '老人端', url: '/elder/', desc: '床边的 kiosk。一屏、一个按钮、没有导航。',
    roles: [[null, 'elder-wang', '3 床 王秀兰']] },
  { name: '家属端', url: '/family/', desc: '微信里点开的链接。只做两件事：看，和改一句。',
    roles: [[null, 'fam-daughter', '王老师的女儿']] },
  { name: '院长端', url: '/admin/', desc: '一页看板，只读，回答一个问题。',
    roles: [[null, 'boss', '院长']] },
];

document.getElementById('entries').innerHTML = APPS.map(a => `
  <div class="entry">
    <div class="n">${esc(a.name)}</div>
    <div class="d">${esc(a.desc)}</div>
    ${a.roles.map(([tag, tok, note]) => `
      <div class="role">
        ${tag ? `<span class="badge">${esc(tag)}</span>` : ''}
        <a class="u" href="${origin}${a.url}?t=${tok}" target="_blank" rel="noopener">${esc(origin + a.url)}?t=${esc(tok)}</a>
        <div class="note">${esc(note)}</div>
      </div>`).join('')}
  </div>`).join('');

document.getElementById('reset').onclick = async () => {
  await JB.act({ action: 'reset' });
  await paint();
};

const list = (arr, fn, none) => arr.length ? arr.map(fn).join('') : `<div class="none">${none}</div>`;

async function paint() {
  let raw;
  try { raw = (await JB.inspect()).raw; } catch (e) {
    document.getElementById('feed').innerHTML = `<div class="none">${esc(e.message)}</div>`; return;
  }
  document.getElementById('feed').innerHTML = `
    <section><h3>事件 events（只追加）</h3>
      ${list([...raw.events].reverse(), e =>
        `<div class="row"><span class="t">${esc(e.t)}</span><span class="k">${esc(e.type)}</span> ${esc(e.text)}${e.tag ? ` <span class="e">[${esc(e.tag)}]</span>` : ''}</div>`, '暂无')}
    </section>
    <section><h3>事实 facts（沉淀）</h3>
      ${list(raw.facts, f =>
        `<div class="row"><span class="k">${f.bed} 床</span> ${esc(f.dyn ? '女儿（探视）' : f.text)} <span class="e">${esc(f.src)} · ${esc(f.when)}</span> ${f.badge ? `<span class="e">[${esc(f.badge)}]</span>` : ''}</div>`, '暂无')}
    </section>
    <section><h3>待确认 pending（隔离区）</h3>
      ${list(raw.pending, p =>
        `<div class="row"><span class="t">${esc(p.t)}</span>「${esc(p.text)}」 <span class="e">${esc(p.conflict)} · ${esc(p.status)}</span></div>`, '暂无')}
    </section>
    <section><h3>审计 audit</h3>
      ${list([...raw.audit].reverse(), a =>
        `<div class="row"><span class="t">${esc(a.t)}</span>${esc(a.who)} 改 ${esc(a.target)}：${esc(a.before)} → <span class="k">${esc(a.after)}</span>${a.raw ? `<br><span class="e">原话：${esc(a.raw)}</span>` : ''}</div>`, '暂无')}
    </section>`;
}

paint();
setInterval(paint, 1500);
