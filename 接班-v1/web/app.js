/* =========================================================================
   「接班」v1 前端。
   只做渲染和一个动作：把用户意图 POST 给 /api/act，拿回新的状态再画。
   所有真相（三层记忆、审计、交接单、画像摘要）都在 server/，这里一份不存。
   ========================================================================= */
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const DAY = { 一: '周一', 二: '周二', 三: '周三', 四: '周四', 五: '周五', 六: '周六', 日: '周日', 天: '周日' };
const ELDER_SCRIPT = ['我妈怎么还不来接我？', '我妈怎么还不来接我？', '我今天能吃两片吗？', '我女儿今天来接我', '我妈什么时候来接我？'];

let V = null;                       // 服务端视图模型
const ui = { hint: true, drawer: true, speak: false, demo: false };

/* ---------- 与后端唯一的通道 ---------- */
async function act(body) {
  try {
    const r = await fetch('/api/act', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'act failed');
    V = j.state;
    render();
  } catch (e) {
    console.error('[接班] 后端调用失败', body, e);
    flash('后端没响应。检查终端里 python3 server/app.py 还在不在跑。');
  }
}
function go(view) { act({ action: 'view', view }); }
function speak(text) {
  if (!ui.speak || !window.speechSynthesis) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text); u.lang = 'zh-CN'; u.rate = .8; speechSynthesis.speak(u);
}
function flash(msg) {
  const box = $('hintBox');
  box.classList.remove('hidden');
  box.innerHTML = `<span class="who" style="color:var(--red)">出错了</span><span class="say">${esc(msg)}</span>`;
}

/* ---------- 提示条 ---------- */
const TABS = [['nurse', '交班 · 护理员'], ['elder', '床边 · 老人'], ['relief', '替班 · 新人'], ['family', '家属 · 手机'], ['boss', '院长看板']];

function hintFor() {
  const v = V.view, n = V.nurse;
  if (v === 'nurse') {
    if (n.sheet) return ['交接单已生成', '点「确认接班」。再依次切到：床边 → 家属 → 替班，走完整条闭环。'];
    if (n.step === 0) return ['评委扮演 李姐', '随便说一句都行——下面那条「评委操作条」可以打字，系统会自己抽四格。'];
    if (n.step === 1) return ['评委扮演 李姐', '「更黄就叫护士。」（或点「跳过」，看 ④ 如何留痕）'];
    return ['评委扮演 李姐', '「正常。」'];
  }
  if (v === 'elder') return ['评委扮演 王老师', '「我妈怎么还不来接我？」，再问一遍；然后试「我今天能吃两片吗？」「我女儿今天来接我」。'];
  if (v === 'relief') return ['评委扮演 小周（夜班新人）', '「3 床我要注意什么？」。也可试「不对，她女儿是周五下午来」。'];
  if (v === 'family') return ['评委扮演 王老师的女儿', '「我这周改周五下午了。」点「改一下」，或直接输入一句话。'];
  return ['院长一页', '只回答一个问题：今天有什么没关掉。'];
}

/* ---------- 渲染 ---------- */
function render() {
  if (!V) return;
  $('clock').textContent = V.clock;

  const alerts = V.alert.length;
  $('tabs').innerHTML = TABS.map(([k, l]) =>
    `<button class="tab" data-on="${V.view === k ? 1 : 0}" onclick="go('${k}')">${l}${k === 'nurse' && alerts ? `<span class="dot">${alerts}</span>` : ''}</button>`).join('');

  const [who, say] = hintFor();
  $('hintBox').innerHTML = `<span class="who">${esc(who)}</span><span class="say">${esc(say)}</span>`;
  $('hintBox').classList.toggle('hidden', !ui.hint);
  $('bHint').dataset.on = ui.hint ? 1 : 0;
  $('bDrawer').dataset.on = ui.drawer ? 1 : 0;
  $('bSpeak').dataset.on = ui.speak ? 1 : 0;
  $('bDemo').dataset.on = ui.demo ? 1 : 0;

  $('stage').innerHTML = { nurse: vNurse, elder: vElder, relief: vRelief, family: vFamily, boss: vBoss }[V.view]();
  renderDrawer();

  // 替班对话的落点：如果刚贴了画像，滚到那张卡的顶部（「三条：」必须看得见），
  // 否则滚到底部看最新一句。
  const chat = $('chat');
  if (chat) {
    const wide = chat.querySelectorAll('.b.wide');
    if (wide.length) {
      const r = wide[wide.length - 1].getBoundingClientRect();
      const c = chat.getBoundingClientRect();
      chat.scrollTop += (r.top - c.top) - 8;
    } else {
      chat.scrollTop = chat.scrollHeight;
    }
  }
}

function renderDrawer() {
  const d = $('drawer');
  d.classList.toggle('show', ui.drawer);
  if (!ui.drawer && window.innerWidth > 1500) d.style.display = 'none'; else d.style.display = '';
  const list = (arr, fn, none) => arr.length ? arr.map(fn).join('') : `<div class="none">${none}</div>`;
  d.innerHTML = `
    <h3>后台 · 一个真相源，多种渲染</h3>
    <div class="why">这些不是前端 mock：全部来自 server/ 的 SQLite。<br>抽取引擎：<b>${V.engineOk ? 'LLM（失败自动退回规则）' : '规则（未设 API key）'}</b>${V.nurse.engine ? ` · 本次交班由 <b>${esc(V.nurse.engine)}</b> 抽取` : ''}</div>
    <h4>事件 events（只追加）</h4>
    ${list([...V.events].reverse(), e => `<div class="it"><span class="tm">${esc(e.t)}</span><span class="pill gray">${esc(e.type)}</span> ${esc(e.text)}${e.tag ? ` <span class="pill blue">${esc(e.tag)}</span>` : ''}</div>`, '暂无')}
    <h4>事实 facts（沉淀）</h4>
    ${list(V.facts, f => `<div class="it"><b>${f.bed} 床</b> ${esc(f.dyn ? '女儿' + V.visit + '来' : f.text)}<br><span class="tm">${esc(f.src)} · ${esc(f.when)}</span>${f.badge ? `<span class="pill ${f.badge === '已确认' ? 'green' : 'gray'}">${esc(f.badge)}</span>` : ''}</div>`, '暂无')}
    <h4>待确认 pending（隔离区）</h4>
    ${list(V.pending, p => `<div class="it"><span class="tm">${esc(p.t)}</span>「${esc(p.text)}」<br><span class="tm">${esc(p.conflict)} · ${esc(p.status)}</span></div>`, '暂无')}
    <h4>审计 audit</h4>
    ${list([...V.audit].reverse(), a => `<div class="it"><span class="tm">${esc(a.t)}</span>${esc(a.who)} 改 ${esc(a.target)}<br>${esc(a.before)} → <b>${esc(a.after)}</b>${a.raw ? `<br><span class="tm">原话：${esc(a.raw)}</span>` : ''}</div>`, '暂无')}`;
}

function alertBanner() {
  return V.alert.map(o =>
    `<div class="alert">⚠ 待处理 · ${esc(o.text)} · ${esc(o.reason)}<button onclick="act({action:'open.close',id:'${o.id}',by:'当班护士'})">已处理</button></div>`).join('');
}

/* ---------- 1 交班 ---------- */
function vNurse() {
  if (V.nurse.sheet) return tablet(vSheet());
  const n = V.nurse, sl = n.slots;
  const f = k => n.justFilled.includes(k) ? ' pop' : '';
  const empty = n.step === 0;
  const slot = (label, key, body, state) =>
    `<div><div class="slot-l">${label}</div><div class="slot ${state}${f(key)}">${body}</div></div>`;

  const s1 = sl.bed ? slot('① 几号床', 's1', `<span class="ln">${esc(sl.bed)}</span>`, 'on') : slot('① 几号床', 's1', '等你说', '');
  const s2 = sl.anomaly.length ? slot('② 什么异常', 's2', sl.anomaly.map(a => `<span class="ln">${esc(a)}</span>`).join(''), 'on') : slot('② 什么异常', 's2', '等你说', '');
  const s3 = sl.done ? slot('③ 已经做了什么', 's3', `<span class="ln">${esc(sl.done)}</span>`, 'on') : slot('③ 已经做了什么', 's3', '等你说', '');
  const s4 = sl.todo ? slot('④ 要你跟什么', 's4', `<span class="ln">${esc(sl.todo)}</span>`, 'on')
    : empty ? slot('④ 要你跟什么', 's4', '等你说', '')
      : slot('④ 要你跟什么', 's4', n.skipped ? '未确认（已跳过）' : '⚠ 还没说', 'miss');

  const tags = (n.tag ? `<span class="pill red">🏷 九防：${esc(n.tag)}</span>` : '')
    + (n.gate ? `<span class="pill amber">关键词兜底已触发</span>` : '')
    + n.side.map(s => `<span class="pill green">${esc(s)}</span>`).join('');

  const dlg = n.dialog.length ? n.dialog.map(d => d.who === 'nurse'
    ? `<div class="b nurse"><small>李秀莲</small>${esc(d.text)}</div>`
    : `<div class="b sys"><small>${esc(d.sub || '接班')}</small>${esc(d.text)}</div>`).join('')
    : `<div class="empty">她只需要说话。<br>不用组织语言，不用填表。<br>漏了的，系统会问。</div>`;

  const label = n.step === 0 ? '按住说话' : '按住说话 · 回答';
  const demo = !ui.demo ? '' : `<div class="demo-in">
      <div class="lab">评委操作条（不属于护理员界面）：直接打字模拟她说的话，四格由后端实时抽取${n.engine ? ` · 本次引擎 <b>${esc(n.engine)}</b>` : ''}</div>
      <div class="chips">
        <button class="chip" onclick="act({action:'nurse.say',text:'三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。'})">照脚本说第一段</button>
        <button class="chip" onclick="act({action:'nurse.say',text:'五床今儿个没吃饭，下午有点发烧，已经给她擦了身子，夜里每两小时量一次体温。'})">换一个人说</button>
        <button class="chip" onclick="act({action:'nurse.say',text:'七床下午摔了一跤，人没事，就是膝盖有点红。'})">说一个九防事件</button>
      </div>
      <div class="row-in">
        <input id="nurseIn" placeholder="例：四床今天不想吃饭，喂了半碗粥，晚上记得看一下"
          onkeydown="if(event.key==='Enter'){act({action:'nurse.say',text:this.value})}">
        <button class="btn" onclick="act({action:'nurse.say',text:$('nurseIn').value})">让她说</button>
      </div>
    </div>`;

  return tablet(`
    ${alertBanner()}
    <div class="bar"><b>${V.clock}</b><span>李秀莲 · 早班下班</span><span class="r">${esc(sl.bed || '—')}</span></div>
    <div class="nurse-grid">
      <div class="slots">${s1}${s2}${s3}${s4}<div class="tagrow">${tags}</div></div>
      <div class="dlg">${dlg}</div>
    </div>
    <div class="micbar">
      <button class="mic" onclick="act({action:'nurse.say'})"><span class="o"></span>${label}</button>
      ${n.step === 1 ? `<button class="skip" onclick="act({action:'nurse.skip'})">跳过追问</button>` : ''}
      <span class="micnote">原型里点一下 = 说完一句</span>
    </div>`, ui.demo ? '护士站平板 · 横屏 · 字号 ≥ 20 · 动作只有「按住、说话、松手」' : '') + demo;
}

function tablet(html, caption) {
  const cap = caption === undefined ? '护士站平板 · 横屏 · 字号 ≥ 20 · 动作只有「按住、说话、松手」' : caption;
  return `<div class="tablet"><div class="screen">${html}</div></div>`
    + (cap ? `<div class="caption">${cap}</div>` : '');
}

function vSheet() {
  const h = V.handover, n = V.nurse;
  const open = V.open.filter(o => !o.closed);
  const c3 = h.items3.map(i => typeof i === 'string'
    ? `<li>${esc(i)}</li>`
    : `<li>${esc(i.t)} <span class="pill gray">系统建议 · 行为级</span></li>`).join('')
    + (h.todoMissing ? `<li class="miss">要你跟什么：未说明（追问已跳过）</li>` : '');
  return `
    ${alertBanner()}
    <div class="bar"><b>${V.clock}</b><span>李秀莲 → 夜班</span><span class="r">交接单</span></div>
    <div class="sheet">
      <div class="sh-head"><h2>交接单 12/13 早班 → 夜班</h2><span>${V.count} 项 · 6 位老人</span></div>
      <div class="card red"><h3>🔴 3 床 · 王老师 ${n.tag ? `<span class="pill red">🏷 ${esc(n.tag)}</span>` : ''}</h3>
        <ul>${c3}</ul><div class="by">${esc(h.done3)} · ${esc(h.by)} ${esc(h.at)}</div></div>
      <div class="pair">
        <div class="card amber"><h3>🟡 5 床</h3><ul>${h.items5.length ? h.items5.map(i => `<li>${esc(i)}</li>`).join('') : '<li>—</li>'}</ul></div>
        <div class="card green ok"><h3>✅ 其余 ${h.ok} 位</h3><div class="by" style="font-size:18px;color:var(--ink)">无异常 · ${esc(h.at)} 已确认</div></div>
      </div>
      <details class="fold"><summary>床边记录（折叠）</summary>
        <div style="padding:6px 0">3 床今日共 ${V.elder.asks} 次询问母亲，情绪平稳。${V.pending.length ? `另有 ${V.pending.length} 条老人自述进入「待确认」，已提醒家属。` : ''}</div></details>
    </div>
    ${open.length ? `<div class="openbox">⚠ 未闭合 ${open.length} 项${open.map(o => `<div class="row"><span>${esc(o.text)} · ${esc(o.reason)} · ${esc(o.shift)}</span><button class="btn sm ghost" onclick="act({action:'open.close',id:'${o.id}',by:'夜班'})">夜班补完</button></div>`).join('')}</div>` : ''}
    <div class="sh-foot">
      <span>${n.confirmed ? `✓ 夜班已确认接班 · ${esc(n.confirmed)}` : '确认后写入回执，院长看板的「交接确认率」才会算数'}</span>
      ${n.confirmed ? '' : `<button class="btn" onclick="act({action:'nurse.confirm'})">确 认 接 班</button>`}
    </div>`;
}

/* ---------- 2 床边 ---------- */
function vElder() {
  const e = V.elder;
  const chips = ELDER_SCRIPT.filter((x, i, a) => a.indexOf(x) === i)
    .concat(['摔了一跤', '你是不是我女儿？'])
    .map(t => `<button class="chip" onclick="act({action:'elder.say',text:this.dataset.t})" data-t="${esc(t)}">${esc(t)}</button>`).join('');
  return `
    <div class="tablet"><div class="screen elder">
      <div class="say ${e.say ? '' : 'idle'}">${e.say ? esc(e.say) : '您想说什么，就按一下'}</div>
      <button class="big" onclick="act({action:'elder.next'})">按住说话</button>
      <div class="music">${e.music ? '♪ 正在放《懂你》' : ''}</div>
      <div class="lock">应用已锁定 · 无地址栏 · 无标签页 · 返回键已拦 · 字号 28pt · 语速 0.8x</div>
    </div></div>
    <div class="caption">床边平板 · 大按钮 · 一次一句话 · 永远不会说「您刚问过」</div>
    ${!ui.demo ? '' : `<div class="demo-in">
      <div class="lab">评委操作条（不属于老人界面）：点一句，或输入任意一句。大按钮会按脚本依次说下一句。<br>
        规则层先于模型：说出「药 / 摔 / 呛」会被硬拦，右侧后台会显示「未进入模型」。</div>
      <div class="chips">${chips}</div>
      <div class="row-in"><input id="elderIn" placeholder="自由输入，试试「我的药吃过了吗」"
        onkeydown="if(event.key==='Enter'){act({action:'elder.say',text:this.value})}">
        <button class="btn" onclick="act({action:'elder.say',text:$('elderIn').value})">发送</button></div>
    </div>`}`;
}

/* ---------- 3 替班 ---------- */
function profileHtml(bed) {
  const p = V.profiles[String(bed)];
  if (!p) return '';
  if (!p.rows.length) return `<div class="prof-h">${p.head}</div><div class="fact"><div class="t" style="color:var(--muted)">这位老人还没有档案记录。</div></div>`;
  let html = `<div class="prof-h">${p.head}</div>` + (p.sum ? `<div class="sum">${esc(p.sum)}</div>` : '');
  p.rows.forEach(r => {
    html += `<div class="fact"><div class="t">${esc(r.t)}</div><div class="m">${esc(r.m)} ${r.tags.map(([a, c]) => `<span class="pill ${c}">${esc(a)}</span>`).join('')}</div></div>`;
  });
  if (p.note) html += `<div class="fact"><div class="t" style="color:var(--muted)">${esc(p.note)}</div></div>`;
  p.pending.forEach(x => {
    html += `<div class="pend"><span class="q">?</span>待确认（不当事实用）：${esc(x.who)}说「${esc(x.text)}」<br><small>${esc(x.conflict)} · ${esc(x.status)}</small></div>`;
  });
  return html;
}

function vRelief() {
  const r = V.relief;
  const chat = r.chat.length ? r.chat.map(m => {
    if (m.who === 'user') return `<div class="b nurse">${esc(m.text)}</div>`;
    if (m.profile) return `<div class="b wide">${profileHtml(m.profile)}</div>`;
    return `<div class="b sys">${esc(m.text)}</div>`;
  }).join('') : `<div class="b sys" style="margin:auto;text-align:center;align-self:center;max-width:70%">半夜没人可问？问我。<br><small style="margin-top:6px">每一条回答都会告诉你：谁说的、什么时候说的。</small></div>`;
  return `
    <div class="tablet"><div class="screen">
      ${alertBanner()}
      <div class="bar"><b>${V.clock}</b><span>小周 · 夜班 · 第一天独立值班</span></div>
      <div class="chat" id="chat">${chat}</div>
      <div class="askbar">
        <div class="chips">
          <button class="chip" onclick="act({action:'relief.ask',text:'3 床我要注意什么？'})">3 床我要注意什么？</button>
          <button class="chip" onclick="act({action:'relief.ask',text:'5 床我要注意什么？'})">5 床我要注意什么？</button>
          <button class="chip" onclick="act({action:'relief.ask',text:'不对，她女儿是周五下午来'})">不对，她女儿是周五下午来</button>
        </div>
        <div class="row-in">
          <input id="reIn" placeholder="3 床我要注意什么？"
            onkeydown="if(event.key==='Enter'){act({action:'relief.ask',text:this.value})}">
          <button class="ibtn mic2" onclick="act({action:'relief.ask',text:'3 床我要注意什么？'})">🎤</button>
          <button class="ibtn" onclick="act({action:'relief.ask',text:$('reIn').value})">问</button>
        </div>
        <div class="hintline">不对？直接说「不对，她女儿是……」。改完会回读，并写入审计，不弹二次确认。</div>
      </div>
    </div></div>
    <div class="caption">护士站平板 / 新人手机 · 回答 ≤ 5 条 · 今天的在前，长期的在后</div>`;
}

/* ---------- 4 家属 ---------- */
function vFamily() {
  const f = V.family, h = V.handover;
  const warn = h
    ? `<div class="fcard warn"><h4>需要你知道的</h4><p>⚠ 饮水偏少。夜间每 2 小时会看一次痰。今天痰偏黄，正在观察中。</p></div>`
    : `<div class="fcard"><h4>需要你知道的</h4><p style="color:var(--muted)">暂时没有需要你特别留意的事。</p></div>`;
  const opts = ['周三上午', '周四下午', '周五下午', '周日上午']
    .map(o => `<button class="${V.visit === o ? 'cur' : ''}" onclick="act({action:'family.change',raw:'改成${o}'})">${o}</button>`).join('');
  return `
    <div class="phone"><div class="screen">
      <div class="wx">接班 · 家属端</div>
      <div class="fam">
        <div><h1>王秀兰 · 3 床</h1><div class="date">12 月 13 日 星期六</div></div>
        <div class="fcard"><h4>今天怎么样</h4><p>三餐都吃完了，中午吃了小半碗饭。下午问了 ${V.elder.asks} 次家里的事，情绪平稳，放了她爱听的歌。</p></div>
        ${warn}
        <div class="fcard"><h4>下次探视</h4>
          <div class="visit"><span class="d"></span>${esc(V.visit)}</div>
          <button class="edit" onclick="act({action:'family.open',open:true})">改一下 ▸</button></div>
        ${f.readback ? `<div class="readback">${esc(f.readback)}</div>` : ''}
        <div class="foot-note">这里只写观察到什么、已经做了什么。<br>不显示用药明细，不做医疗判断。</div>
      </div>
      ${f.open ? `<div class="scrim" onclick="act({action:'family.open',open:false})"></div>
        <div class="sheetm"><h4>下次探视改到什么时候？</h4>
          <div class="opts">${opts}</div>
          <div class="opts" style="grid-template-columns:1fr"><button onclick="act({action:'family.change',raw:'没变，就是这个时间'})">没变，就按这个时间</button></div>
          <div class="row-in"><input id="faIn" placeholder="或直接说：改周五下午"
            onkeydown="if(event.key==='Enter'){act({action:'family.change',raw:this.value})}">
            <button class="btn" onclick="act({action:'family.change',raw:$('faIn').value})">发送</button></div>
        </div>` : ''}
    </div></div>
    <div class="caption">微信里点开的网页 · 免注册免下载 · 竖屏 · 字号 ≥ 18 · 只做两件事：看，和改一句</div>`;
}

/* ---------- 5 院长 ---------- */
function vBoss() {
  const open = V.open.filter(o => !o.closed);
  const rate = V.stats.rate;
  const rateCls = /^\d/.test(rate) ? '' : ' text';
  return `
    <div class="tablet"><div class="screen">
      <div class="bar"><b>今日 · 12 月 13 日</b><span class="r">院长看板</span></div>
      <div class="boss">
        <div class="nums">
          <div class="num"><div class="v">32</div><div class="l">在院</div></div>
          <div class="num"><div class="v">${V.stats.count}</div><div class="l">今日交接项</div></div>
          <div class="num ${open.length ? 'bad' : 'good'}"><div class="v">${open.length}</div><div class="l">未闭合</div></div>
          <div class="num${rateCls} ${V.nurse.confirmed ? 'good' : ''}"><div class="v">${esc(rate)}</div><div class="l">交接确认率</div></div>
        </div>
        <div class="unc"><h3>⚠ 未闭合</h3>
          ${open.length ? open.map(o => `<div class="it"><div class="main"><span>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</span>
            <button class="btn sm ghost" onclick="this.closest('.it').querySelector('.det').classList.toggle('hidden')">查看</button></div>
            <div class="det hidden">${esc(o.last)} · 关闭人：${o.closed ? esc(o.by) : '未关闭'} · 事项来源：${o.pin ? '床边规则闸门' : '交班遗留'}</div></div>`).join('')
            : `<div class="zero">✓ 今天没有没关掉的事。</div>`}
        </div>
        <div class="note">没有折线图，没有趋势，没有经营报表。就一页，回答一个问题。</div>
      </div>
    </div></div>
    <div class="caption">院长平板 · 一页 · 数字由交接单和未闭合事项实时算出</div>`;
}

/* ---------- 外壳 ---------- */
$('bHint').onclick = () => { ui.hint = !ui.hint; render(); };
$('bDrawer').onclick = () => { ui.drawer = !ui.drawer; render(); };
$('bSpeak').onclick = () => {
  ui.speak = !ui.speak;
  if (!ui.speak && window.speechSynthesis) speechSynthesis.cancel();
  render();
};
$('bDemo').onclick = () => { ui.demo = !ui.demo; render(); };
$('bReset').onclick = () => act({ action: 'reset' });

(async function boot() {
  try {
    const r = await fetch('/api/state');
    V = await r.json();
    render();
  } catch (e) {
    flash('连不上后端。先在终端跑：python3 server/app.py');
  }
})();
