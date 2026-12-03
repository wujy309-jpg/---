/* 护理端：一个应用，两个岗位。
     李秀莲（交班）→ 班次条 + 四格 + 花名册 + 交班对话
     小周（替班）  → 交接摘要 + 问答 + 确认接班
   换人是换 token，不是换页面。 */
const { esc } = JB;
let V = null, ROLE = null, WHO = null, CAPS = { asr: null };
let pendingText = null;   // 转写草稿：先给人看，确认了才进状态机
let EDIT = null;          // 交接单正在改的那一条

async function load() {
  try {
    const s = await JB.session();
    ROLE = s.session.role; WHO = s.session.name;
    document.getElementById('who').textContent = `${WHO} · ${s.session.title}`;
    document.title = `接班 · 护理端 · ${WHO}`;
    V = (await JB.view()).view;
    try { CAPS = await (await fetch('/api/health')).json(); } catch (e) { }
    render();
  } catch (e) { JB.renderAuthError(e); return; }
  // 别的端动了，这一屏跟着动：老人按铃、家属改探视、替班确认接班。
  // 正在改交接单、正在听写确认、正在输入时不动，免得把手里的东西冲掉。
  JB.watch(remoteRefresh);
}

function remoteRefresh() {
  if (EDIT !== null || pendingText !== null) return;
  const el = document.activeElement;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) return;
  JB.view().then(r => { V = r.view; render(); }).catch(() => { });
}

async function doAct(body) {
  try {
    V = (await JB.act(body)).view;
    EDIT = null;
    render();
  } catch (e) {
    if (e.status === 403) alert('这个身份不能做这件事：' + e.message);
    else alert(e.message || '出错了');
    render();
  }
}

function flash(msg) {
  const t = document.getElementById('toast');
  if (!t) return;
  t.textContent = msg; t.classList.add('on');
  clearTimeout(flash._t);
  flash._t = setTimeout(() => t.classList.remove('on'), 3200);
}

function render() {
  if (!V) return;
  document.getElementById('clock').textContent = V.clock;
  document.getElementById('root').innerHTML =
    ROLE === 'relief' ? vRelief() : (V.nurse.sheet ? vSheet() : vNurse());
  bindMic();
  const chat = document.getElementById('chat');
  if (chat) {
    const anchor = chat.querySelectorAll('.b.nurse');
    if (anchor.length) {
      const r = anchor[anchor.length - 1].getBoundingClientRect(), c = chat.getBoundingClientRect();
      chat.scrollTop += (r.top - c.top) - 10;
    } else chat.scrollTop = chat.scrollHeight;
  }
}

function asrReady() { return !!(CAPS.asr && CAPS.asr.ready); }

/* 这句话必须跟着实际后端走：本地识别才说录音不出机器，云服务就直说。 */
function micNote() {
  if (!asrReady()) return '语音未配置 · 请用下方输入框';
  return (CAPS.asr && CAPS.asr.provider === 'local')
    ? '松手就转写 · 本地识别，录音不出这台机器'
    : '松手就转写 · 转写走云服务';
}

/* 顶部待处理：只占一行，完整清单在右边「还没关掉」 */
function alertStrip() {
  const list = V.alert || [];
  if (!list.length) return '';
  const a = list[0];
  const more = list.length > 1 ? ` <span class="more">还有 ${list.length - 1} 项</span>` : '';
  return `<div class="alert">⚠ ${esc(a.text)} · ${esc(a.reason)}${more}
      <button onclick="closeItem('${esc(a.id)}','${esc(a.kind || 'task')}')">已处理</button></div>`;
}

/* ───────── 关掉一件未闭合：必须留一句处理结果 ───────── */
function closeItem(id, kind, text) {
  let note = '';
  if (kind === 'call' || kind === 'risk' || kind === 'med' || kind === 'pending') {
    const hint = kind === 'call' ? '护士到床边了吗？写一句' :
      kind === 'med' ? '用药问题怎么答复的？写一句' :
        kind === 'pending' ? '和老人/家属核实的结果' : '怎么处理的？写一句';
    note = prompt(hint, kind === 'call' ? '已到床边' : '');
    if (note === null) return;
    if (!note.trim()) { flash('这条要写一句处理结果才能关'); return; }
  }
  doAct({ action: 'open.close', id: id, by: WHO, note: note });
}

/* 按住说话：按下开始录，松手上传转写，文字再喂给同一个状态机。
   语音只是「输入方式」，走的是和打字完全一样的那条链路。 */
function bindMic() {
  const btn = document.getElementById('micBtn');
  if (!btn) return;
  if (asrReady() && window.Rec && Rec.supported) {
    Rec.hold(btn, {
      onStart: () => { btn.classList.add('rec'); flash('在听……松手结束'); },
      onBusy: b => btn.classList.toggle('busy', b),
      onText: text => {
        btn.classList.remove('rec');
        pendingText = text;      // 不直接入表：她听错了要能改，这是复述确认
        render();
      },
      onError: msg => { btn.classList.remove('rec'); flash(msg); }
    });
  } else {
    btn.onclick = () => flash('语音未配好，用下面的输入框说；或者在控制台用演示按钮');
  }
}

function confirmTranscript() {
  const el = document.getElementById('trIn');
  const text = (el ? el.value : pendingText || '').trim();
  pendingText = null;
  if (text) doAct({ action: 'nurse.say', text });
  else render();
}
function discardTranscript() {
  pendingText = null;
  flash('好，松开按钮重新说一遍');
  render();
}

/* 顶部班次条：四个端里只有护理端需要它——交班是跟班次绑定的事 */
function shiftBar() {
  const s = V.shift;
  const sum = V.summary || { done: 0, total: 0, remaining: 0 };
  const state = s.confirmed ? ['已确认接班', 'ok']
    : (sum.remaining > 0
      ? [`交接中 ${sum.done}/${sum.total}`, 'live']
      : ['已交接', 'warn']);
  return `<div class="shiftbar">
    <div class="si"><span class="k">班次</span><b>${esc(s.name)} ${esc(s.from)}–${esc(s.to)}</b></div>
    <div class="si"><span class="k">日期</span><b>${esc(s.date)}</b></div>
    <div class="si"><span class="k">交接给</span><b>${esc(s.handoverTo)} · ${esc(s.handoverAt)}</b></div>
    <div class="grow"></div>
    <span class="statepill ${state[1]}">${state[0]}</span>
  </div>`;
}

function roster() {
  const changed = V.summary ? V.summary.changed : 0;
  return `<div class="roster">
    <div class="roster-h">本班 ${V.residents.length} 位 <span>${changed ? `今日有变化 ${changed} 位` : '今日暂未报变化'}</span></div>
    <div class="roster-grid">
      ${V.residents.map(r => `<div class="res" data-st="${esc(r.status)}">
        <b>${r.bed} 床 · ${esc(r.name)}</b>
        <span class="rt">${r.age} 岁 · ${esc(r.tag)}</span>
        <span class="st">${esc(r.status)}</span></div>`).join('')}
    </div>
  </div>`;
}

/* 智能体轨迹：评委唯一能看见「它在想什么」的地方。 */
function tracePanel(n) {
  const tr = n.trace || [];
  if (!tr.length) return '';
  const isAgent = n.engine === 'agent';
  const undo = tr[tr.length - 1];
  return `<details class="trace ${isAgent ? 'agent' : 'rule'}">
    <summary>
      <span class="tr-badge">${isAgent ? '智能体' : '规则兜底'}</span>
      <span class="tr-n">${tr.length} 步</span>
      <span class="tr-chain">${tr.map(x => esc(x.tool)).join(' → ')}</span>
      <span class="tr-last">最后一步：${esc(undo.tool)}</span>
    </summary>
    <div class="tr-body">
      ${tr.map((x, i) => `<div class="tr-i">
        <span class="tr-k">${i + 1}</span>
        <div>
          <div class="tr-t">${esc(x.tool)}<span class="tr-a">${esc(JSON.stringify(x.args))}</span></div>
          ${x.result ? `<div class="tr-r">${esc(String(x.result).slice(0, 180))}</div>` : ''}
        </div></div>`).join('')}
    </div>
  </details>`;
}

/* ───────────────── 交班 ───────────────── */
function vNurse() {
  const n = V.nurse, sl = n.slots;
  const pop = k => n.justFilled.includes(k) ? ' pop' : '';
  const empty = n.step === 0;
  const slot = (label, key, body, state) =>
    `<div class="slotcell"><div class="slot-l">${label}</div><div class="slot ${state}${pop(key)}">${body}</div></div>`;

  const s1 = sl.bed ? slot('① 几号床', 's1', `<span class="ln">${esc(sl.bed)}</span>`, 'on') : slot('① 几号床', 's1', '等你说', '');
  const s2 = sl.anomaly.length ? slot('② 什么异常', 's2', sl.anomaly.map(a => `<span class="ln">${esc(a)}</span>`).join(''), 'on') : slot('② 什么异常', 's2', '等你说', '');
  const s3 = sl.done ? slot('③ 已经做了什么', 's3', `<span class="ln">${esc(sl.done)}</span>`, 'on') : slot('③ 已经做了什么', 's3', '等你说', '');
  const s4 = sl.todo ? slot('④ 要你跟什么', 's4', `<span class="ln">${esc(sl.todo)}</span>`, 'on')
    : empty ? slot('④ 要你跟什么', 's4', '等你说', '')
      : slot('④ 要你跟什么', 's4', n.skipped ? '未确认（已跳过）' : '⚠ 还没说', 'miss');

  const tags = (n.tag ? `<span class="pill red">🏷 九防：${esc(n.tag)}</span>` : '')
    + (n.gate ? `<span class="pill amber">九防规则已触发</span>` : '')
    + n.side.map(s => `<span class="pill green">${esc(s)}</span>`).join('')
    + (n.multi && n.multi.length
      ? `<span class="pill gray">这段还提到 ${esc(n.multi.join('、'))} · 一次只能交一个，请另起一次</span>` : '');

  const dlg = n.dialog.length ? n.dialog.map(d => d.who === 'nurse'
    ? `<div class="b nurse"><small>${esc(WHO)}</small>${esc(d.text)}</div>`
    : `<div class="b sys"><small>${esc(d.sub || '接班')}</small>${esc(d.text)}</div>`).join('')
    : `<div class="empty">她只需要说话。<br>不用组织语言，不用填表。<br>漏了的，系统会问。</div>`;

  const alert = alertStrip();

  const progress = [sl.bed, sl.anomaly.length, sl.done, sl.todo].filter(Boolean).length;

  return `${alert}
    <div class="room">
      ${shiftBar()}
      <div class="room-head">
        <b>${V.clock}</b><span>${esc(WHO)} · ${esc(V.shift.name)}下班</span>
        <span class="r">正在交：${esc(n.bedLabel)} · 四格 ${progress} / 4</span>
      </div>
      <div class="nurse-grid">
        <div class="slots-col">
          <div class="slots">${s1}${s2}${s3}${s4}<div class="tagrow">${tags}</div></div>
          ${roster()}
        </div>
        <div class="dlg-col">
          <div class="dlg-head">交班对话<span>说不全的地方，系统会单独问一句</span></div>
          <div class="dlg">${dlg}</div>
          ${tracePanel(n)}
        </div>
      </div>
      ${pendingText === null ? '' : `<div class="transcript">
        <span class="tr-lab">听到的是这句，对吗？不对就直接改</span>
        <div class="tr-row">
          <input id="trIn" value="${esc(pendingText)}"
            onkeydown="if(event.key==='Enter'){confirmTranscript()}">
          <button class="btn" onclick="confirmTranscript()">对，入表</button>
          <button class="btn ghost sm" onclick="discardTranscript()">重说</button>
        </div>
      </div>`}
      <div class="micbar">
        <button class="mic" id="micBtn"><span class="o"></span>${n.step === 0 ? '按住说话' : '按住说话 · 回答'}</button>
        ${n.step === 1 ? `<button class="skip" onclick="doAct({action:'nurse.skip'})">跳过追问</button>` : ''}
        <span class="micnote">${micNote()}</span>
      </div>
    </div>
    <div class="nurse-input">
      <div class="lab">也可以直接打字。四格由后端实时抽取，说得不完整的地方会被追问${n.engine ? ` · 本次 <b>${esc(n.engine)}</b>` : ''}</div>
      <div class="row-in">
        <input id="nurseIn" placeholder="例：四床今天不想吃饭，喂了半碗粥，晚上记得看一下"
          onkeydown="if(event.key==='Enter'){const v=this.value;this.value='';doAct({action:'nurse.say',text:v})}">
        <button class="btn" onclick="const i=document.getElementById('nurseIn');const v=i.value;i.value='';doAct({action:'nurse.say',text:v})">让她说</button>
      </div>
    </div>`;
}

/* 交接单条目：来源要看得见，能改，能删 */
const KIND_LABEL = { anomaly: '观察', todo: '要你跟', advice: '系统建议 · 行为级', miss: '缺项', fact: '档案', note: '备注' };

function sheetItem(it, i, editable) {
  const k = it.k || 'anomaly', src = it.src || 'nurse';
  if (editable === false) {
    return `<li>${esc(it.t)} <span class="pill gray">${esc(KIND_LABEL[k] || '档案')}</span></li>`;
  }
  if (EDIT === i) {
    return `<li class="editing">
      <input id="editIn" value="${esc(it.t)}" onkeydown="if(event.key==='Enter'){doAct({action:'nurse.edit',index:${i},text:this.value})}if(event.key==='Escape'){EDIT=null;render()}">
      <button class="btn sm" onclick="doAct({action:'nurse.edit',index:${i},text:document.getElementById('editIn').value})">存</button>
      <button class="btn sm ghost" onclick="EDIT=null;render()">取消</button>
      <span class="hintx">清空后保存 = 删除这条</span></li>`;
  }
  const cls = k === 'miss' ? ' class="miss"' : k === 'advice' ? ' class="adv"' : '';
  const tag = k === 'advice' ? '<span class="pill gray">系统建议 · 行为级</span>'
    : k === 'miss' ? '<span class="pill gray">缺项</span>'
      : (k === 'todo' ? '<span class="pill amber">下一班执行</span>' : '');
  return `<li${cls}>${esc(it.t)} ${tag}
    <button class="editbtn" title="改这一条" onclick="EDIT=${i};render()">✎</button></li>`;
}

/* 这张单属于哪个班次，以单据上记的为准；老单没有 shift 才退回当前班次。 */
function sheetShift() {
  const h = V.handover || {};
  return h.shift || V.shift;
}

function vSheet() {
  const h = V.handover, n = V.nurse;
  const open = (V.open || []).filter(o => !o.closed);
  const c3 = h.items3.map((it, i) => sheetItem(it, i)).join('');
  const c5 = h.items5.map((it, i) => sheetItem(it, i, false)).join('');

  return `
    <div class="room">
      ${shiftBar()}
      <div class="room-head"><b>${esc(h.at)}</b><span>${esc(WHO)} → ${esc(sheetShift().handoverTo)}</span><span class="r">交接单</span></div>
      <div class="sheet">
        <div class="sh-head"><h2>交接单 ${esc(sheetShift().date)} ${esc(sheetShift().name)} → ${esc(sheetShift().handoverTo)}</h2><span>${V.count} 项 · 本班 ${V.residents.length} 位</span></div>
        <div class="card red"><h3>🔴 ${esc(h.bedLabel)} ${n.tag ? `<span class="pill red">🏷 ${esc(n.tag)}</span>` : ''}</h3>
          <ul>${c3}</ul><div class="by">已做：${esc(h.done3)} · ${esc(h.by)} ${esc(h.at)}</div></div>
        ${(() => {
      const cards = [];
      if (h.items5.length) cards.push(`<div class="card amber"><h3>🟡 长期档案</h3><ul>${c5}</ul></div>`);
      return cards.length === 2 ? `<div class="pair">${cards.join('')}</div>` : cards.join('');
    })()}
        ${(V.queue && V.queue.length) ? `<div class="card">
          <h3>⏭ 还有 ${V.queue.length} 位待交</h3>
          <div class="by">${V.queue.map(q => `${q.bed} 床 ${esc(q.name)} · ${esc(q.status)}`).join(' / ')}</div>
          <button class="btn" style="margin-top:10px" onclick="doAct({action:'nurse.next'})">交下一位 →</button>
        </div>` : `<div class="card green ok"><h3>✅ 本班 ${V.residents.length} 位已全部交班</h3>
          <div class="by">共 ${V.count} 项 · 由接班的人在替班端确认</div></div>`}
        ${(V.handovers && V.handovers.length) ? `<details class="fold"><summary>本班已交 ${V.handovers.length} 位 · ${V.count} 项</summary>
          <div style="padding:8px 0">${V.handovers.map(x => `<div class="tl-line">${esc(x.bedLabel)} · ${x.items.length} 项 · ${esc(x.by)} ${esc(x.at)}${x.missing ? ' · <b>④ 未确认</b>' : ''}</div>`).join('')}</div></details>` : ''}
        ${h.side && h.side.length ? `<details class="fold" open><summary>另外记住的（忌口这类不进四格）</summary>
          <div style="padding:8px 0">${h.side.map(s => `<div class="tl-line">${esc(s)}</div>`).join('')}</div></details>` : ''}
        <details class="fold"><summary>其余 ${V.residents.length} 位今日记录</summary>
          <div style="padding:8px 0">
            ${V.residents.filter(r => r.bed !== h.bed).map(r => `<div class="tl-line">${r.bed} 床 ${esc(r.name)} · ${esc(r.status)}</div>`).join('')}
          </div></details>
      </div>
      ${open.length ? `<div class="openbox">⚠ 未闭合 ${open.length} 项${open.map(o => `<div class="row"><span>${esc(o.text)} · ${esc(o.reason)} · ${esc(o.shift)}</span><button class="btn sm ghost" onclick="closeItem('${esc(o.id)}','${esc(o.kind || 'task')}')">填结果并关闭</button></div>`).join('')}</div>` : ''}
      <div class="sh-foot">
        <span>${n.confirmed ? `✓ ${esc(n.confirmedBy || V.shift.handoverTo)} 已确认接班 · ${esc(n.confirmedAt)} · 看到 ${n.seenItems || V.count} 项`
      : '确认由接班的人做（小周打开替班端）。交班的人不能替对方签字。'}</span>
      </div>
    </div>`;
}

/* ───────────────── 替班 ───────────────── */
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

function railItem(it) {
  const k = it.k || 'anomaly';
  const bed = it.bed ? `<b>${esc(it.bed)} 床</b> · ` : '';
  const badge = it.src === 'system' ? '<span class="pill gray">系统建议 · 行为级</span>'
    : k === 'todo' ? '<span class="pill amber">下一班执行</span>'
      : k === 'miss' ? '<span class="pill gray">缺项</span>' : '';
  return `<li class="${k === 'miss' ? 'miss' : ''}">${bed}${esc(it.t)} ${badge}</li>`;
}

function vRelief() {
  const b = V.brief, c = V.confirm;
  const chat = V.chat.length ? V.chat.map(m => {
    if (m.who === 'user') return `<div class="b nurse">${esc(m.text)}</div>`;
    if (m.profile) return `<div class="b wide">${profileHtml(m.profile)}</div>`;
    return `<div class="b sys">${esc(m.text)}</div>`;
  }).join('') : `<div class="empty-chat">
      <div class="ec-t">半夜没人可问？问我。</div>
      <div class="ec-s">每条回答都会告诉你：谁说的、什么时候说的。右边是${b.hasHandover ? ` ${esc(b.by)} ${esc(b.at)} 生成的交接单` : '空的——上一班还没交班'}。</div>
    </div>`;

  const alert = alertStrip();

  return `${alert}
    <div class="room">
      ${shiftBar()}
      <div class="room-head"><b>${V.clock}</b><span>${esc(WHO)} · 替班 · 第一天独立值班</span><span class="r">替班问询</span></div>
      <div class="relief-grid">
        <div class="chat-col">
          <div class="chat" id="chat">${chat}</div>
          <div class="askbar">
            <div class="chips">
              <button class="chip" onclick="doAct({action:'relief.ask',text:'3 床我要注意什么？'})">3 床我要注意什么？</button>
              <button class="chip" onclick="doAct({action:'relief.ask',text:'5 床我要注意什么？'})">5 床我要注意什么？</button>
              <button class="chip" onclick="doAct({action:'relief.ask',text:'今晚有什么没关掉的？'})">今晚有什么没关掉的？</button>
            </div>
            <div class="row-in">
              <input id="reIn" placeholder="3 床我要注意什么？"
                onkeydown="if(event.key==='Enter'){const v=this.value;this.value='';doAct({action:'relief.ask',text:v})}">
              <button class="ibtn" onclick="const i=document.getElementById('reIn');const v=i.value;i.value='';doAct({action:'relief.ask',text:v})">问</button>
            </div>
            <div class="hintline">不对？直接说「不对，她女儿是……」。改完会回读、写入审计，家属手机上会出现待确认。</div>
          </div>
        </div>
        <aside class="rail">
          ${V.tag ? `<section class="rail-sec"><h4>九防</h4><span class="pill red">🏷 ${esc(V.tag)}</span></section>` : ''}
          <section class="rail-sec">
            <h4>今晚要看什么${b.hasHandover ? `<span>${b.count} 张单 · ${esc(b.by)} ${esc(b.at)}</span>` : ''}</h4>
            ${b.hasHandover
      ? (b.items.length
        ? `<ul class="rail-list">${b.items.slice(0, 8).map(railItem).join('')}</ul>`
        : `<div class="rail-none">交接单没有条目</div>`)
      : `<div class="rail-none">上一班还没交班。<br>现在看到的只有长期档案。</div>`}
          </section>
          <section class="rail-sec">
            <h4>交接确认 <span>${!b.hasHandover ? '等交班' : (c.needed ? '待我确认' : '已完成')}</span></h4>
            ${!b.hasHandover
      ? `<div class="rail-none">上一班还没生成交接单，现在没有可接的东西。</div>`
      : (c.needed
        ? `<div class="rail-none" style="color:var(--ink)">这 ${c.count} 项（${(c.beds || []).length ? esc(c.beds.map(x => x + ' 床').join(' / ')) : '整班'}）我逐条看过，接。</div>
                 <button class="btn" style="width:100%;margin-top:8px" onclick="doAct({action:'nurse.confirm',by:'${esc(WHO)}'})">确认接班</button>`
        : `<div class="rail-none">${esc(c.by || '')} 已确认 · ${esc(c.at || '')}${c.seen ? ` · 看到 ${c.seen} 项` : ''}</div>`)}
          </section>
          <section class="rail-sec">
            <h4>还没关掉 <span>${b.openCount} 项</span></h4>
            ${b.openCount ? `<ul class="rail-list">${(V.open || []).filter(o => !o.closed).slice(0, 4).map(o => `<li>${esc(o.text)}<em>${esc(o.shift)}</em></li>`).join('')}</ul>` : `<div class="rail-none">✓ 都关掉了</div>`}
          </section>
          <section class="rail-sec">
            <h4>今日时间线 <span>3 床</span></h4>
            <div class="tl">${V.timeline.map(x => `<div class="tl-i"><span class="tl-t">${esc(x.t)}</span>${esc(x.text)}</div>`).join('')}</div>
          </section>
          <section class="rail-sec">
            <h4>待确认 <span>${b.pending} 条</span></h4>
            <div class="rail-none">${b.pending ? '老人说过但与档案冲突的话，已进隔离区，家属端会看到。' : '暂无'}</div>
          </section>
        </aside>
      </div>
    </div>`;
}

load();
