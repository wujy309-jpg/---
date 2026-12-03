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
      ['交班', 'nurse-li', '李秀莲（早班护理员）· 口述交班、生成交接单、确认接班'],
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
    <section><h3>交接单 handovers（每位一张）</h3>
      ${list(Object.values(raw.handovers || {}), h =>
        `<div class="row"><span class="k">${esc(h.bedLabel)}</span> ${h.items3.length} 项 · ${esc(h.by)} ${esc(h.at)}${h.todoMissing ? ' <span class="e">[④ 未确认]</span>' : ''}</div>`, '还没生成')}
    </section>
    <section><h3>会话 sessions（正在交的几位）</h3>
      ${list(Object.values(raw.sessions || {}), s =>
        `<div class="row"><span class="k">${esc(s.bedKey)}</span> step ${s.step}${s.draft ? ' <span class="e">[待补录]</span>' : ''}${s.sheet ? ' <span class="e">[已出单]</span>' : ''} · ${esc((s.slots && s.slots.anomaly || []).join('、') || '（空）')}</div>`, '暂无')}
    </section>
    <section><h3>通知发件箱 outbox（${(raw.outbox || []).length}）</h3>
      ${list([...(raw.outbox || [])].reverse(), o =>
        `<div class="row"><span class="t">${esc(o.at)}</span>
          <span class="k">${esc(o.channel)}</span> → ${esc(o.to)} · ${esc(o.title)}
          <span class="e">[${esc(o.status)}${o.attempts ? ' · ' + o.attempts + ' 次' : ''}${o.sentLabel ? ' · ' + esc(o.sentLabel) + ' 发出' : ''}]</span>
          ${o.error ? `<br><span class="e">失败：${esc(o.error)}</span>` : ''}
          <button class="mini" data-retry="${o.id}">重发</button></div>`, '暂无')}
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

/* 演示台词。它是控制台的数据，不是领域层的常量——所以状态机不会知道
   「护理员该说什么」。as 指定代演身份，服务端按那个身份的权限校验。 */
const SCRIPT = [
  { who: 'nurse-li', tag: '交班', text: '三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。', act: { action: 'nurse.say' } },
  { who: 'nurse-li', tag: '回答追问', text: '更黄就叫护士。', act: { action: 'nurse.say' } },
  { who: 'nurse-li', tag: '跳过追问', text: '', act: { action: 'nurse.skip' } },
  { who: 'nurse-li', tag: '其余正常', text: '都正常。', act: { action: 'nurse.say' } },
  { who: 'elder-wang', tag: '床边 · 问妈妈', text: '我妈怎么还不来接我？', act: { action: 'elder.say' } },
  { who: 'elder-wang', tag: '床边 · 问用药', text: '我今天能吃两片吗？', act: { action: 'elder.say' } },
];

const scriptBox = document.getElementById('script');
scriptBox.innerHTML = SCRIPT.map((s, i) =>
  `<button data-i="${i}"><span class="w">${esc(s.who)}</span>${esc(s.tag)}${s.text ? ` · ${esc(s.text.slice(0, 22))}${s.text.length > 22 ? '…' : ''}` : ''}</button>`).join('');
scriptBox.onclick = async ev => {
  const btn = ev.target.closest('button');
  if (!btn) return;
  const s = SCRIPT[Number(btn.dataset.i)];
  try {
    await JB.act({ ...s.act, ...(s.text ? { text: s.text } : {}), as: s.who });
    await paint();
  } catch (e) { alert(e.message); }
};

document.getElementById('feed').addEventListener('click', async ev => {
  const btn = ev.target.closest('[data-retry]');
  if (!btn) return;
  try {
    await JB.act({ action: 'outbox.retry', id: Number(btn.dataset.retry) });
    await paint();
  } catch (e) { alert(e.message); }
});

paint();
JB.watch(paint);
setInterval(paint, 10000);   // 兜底：长轮询断了也不至于停在旧数据上
