/* 院长端。只读：这里没有任何可以改数据的地方。
   它只回答一个问题——今天有什么没关掉。
   每个数字都要能说清口径：在院是本班还是全院、有变化是几个人、确认是几次。
   排序也讲口径：呼叫和用药永远排在最上面，因为这两件是「有人在等」。
   还有一本「账本」：一页可打印的东西，出事那天能直接拿出来。 */
const { esc } = JB;
let V = null;
const QS = new URLSearchParams(location.search);
const TOKEN = QS.get('t') || 'boss';
const LEDGER_MODE = QS.get('ledger') === '1';

async function load() {
  try {
    const s = await JB.session();
    document.getElementById('who').textContent = s.session.title;
    V = (await JB.view()).view;
    render();
  } catch (e) { JB.renderAuthError(e); }
}

const KIND = { risk: '九防', med: '用药', call: '呼叫', pending: '待核实', task: '遗留' };
const SRC = {
  call: '床头呼叫铃 · 老人还在等',
  med: '床位规则闸门硬拦 · 没有进模型',
  risk: '交班口述 / 床边规则命中',
  pending: '老人自述与档案冲突 · 等家属核一句',
  task: '交班遗留 · 白班没做完',
};
const ITEM = { anomaly: '观察', todo: '要你跟', advice: '系统建议', miss: '缺项', fact: '档案', note: '补录' };
const beds = a => (a && a.length ? a.map(b => b + ' 床').join(' / ') : '');

/* ── 屏幕版：一页看板 ── */
function coveragePanel() {
  const c = V.coverage;
  if (!c) {
    return `<div class="panel wide cov"><h3>这一班交全了吗 <span>还没有交接单</span></h3>
      <div class="rail-none">今天还没有生成交接单，现在没有可核对的交接范围。</div></div>`;
  }
  const pct = n => (n / c.total * 100).toFixed(1);
  const covered = c.total - c.unmentioned;
  return `<div class="panel wide cov">
    <h3>这一班交全了吗 <span>${covered} / ${c.total} 位有结论</span></h3>
    <div class="cov-bar">
      ${c.named ? `<i class="named" style="width:${pct(c.named)}%"></i>` : ''}
      ${c.verified ? `<i class="verified" style="width:${pct(c.verified)}%"></i>` : ''}
      ${c.blanket ? `<i class="blanket" style="width:${pct(c.blanket)}%"></i>` : ''}
      ${c.sideOnly ? `<i class="side" style="width:${pct(c.sideOnly)}%"></i>` : ''}
      ${c.unmentioned ? `<i class="miss" style="width:${pct(c.unmentioned)}%"></i>` : ''}
    </div>
    <div class="cov-line">
      <span><b>${c.named}</b> 位具名交接${c.named ? `（${beds(c.namedBeds)}）` : ''}</span>
      <span><b>${c.verified}</b> 位逐个核对过${c.verified ? `（${beds(c.verifiedBeds)}）` : ''}</span>
      <span><b>${c.blanket}</b> 位只是一句「其余都正常」带过${c.blanket ? `（${beds(c.blanketBeds)}）` : ''}</span>
      ${c.sideOnly ? `<span><b>${c.sideOnly}</b> 位只在侧栏提了一句${`（${beds(c.sideOnlyBeds)}）`}</span>` : ''}
      ${c.unmentioned ? `<span class="bad"><b>${c.unmentioned}</b> 位一次都没提到${`（${beds(c.unmentionedBeds)}）`}</span>` : ''}
    </div>
    ${c.blanket ? `<div class="cov-ev">✅ 无异常确认：${beds(c.blanketBeds)} · 今日无异常 · ${esc(c.at)} 由 ${esc(c.by)} 一句带过——这句话是证据，但不是"逐个看过"。</div>`
      : (c.verified ? `<div class="cov-ev">✅ ${esc(c.by)} 把其余几位逐个核对过（${beds(c.verifiedBeds)}）· ${esc(c.at)}。</div>` : '')}
    ${c.todoMissing ? '<div class="warn-line">⚠ ④「要你跟什么」没交代，接班的人只能自己猜。</div>' : ''}
  </div>`;
}

function ledger(on) {
  const c = V.coverage, h = V.handover, st = V.stats;
  const a = V.shifts[0], b = V.shifts[1];
  const item = i => `<tr><td>${i.bed ? esc(i.bed) + ' 床' : '—'}</td><td>${esc(i.text)}</td><td>${esc(ITEM[i.k] || '')}</td></tr>`;
  const closeRow = o => `<tr><td>${esc(o.text)}</td><td>${esc(KIND[o.kind] || '事项')}</td>
    <td>${o.resolution ? esc(o.resolution) : '—'}</td><td>${esc(o.by || '')}${o.at ? ' · ' + esc(o.at) : ''}</td></tr>`;
  return `<div class="ledger${on ? ' on' : ''}">
    <h1>接班 · 交班记录</h1>
    <div class="lg-meta">
      <span>日期：${esc(V.date)}</span><span>早班 ${esc(a.range)} · ${esc(a.who)} → ${esc(b.name)}</span>
      <span>本页生成：${esc(V.clock)}</span>
    </div>

    <h2>一、这一班交了什么</h2>
    ${h ? `<table><thead><tr><th>床号</th><th>内容</th><th>来源</th></tr></thead>
      <tbody>${h.items.map(item).join('')}</tbody></table>` : '<p>今天没有生成交接单。</p>'}
    ${c && c.todoMissing ? '<p class="lg-warn">⚠ ④「要你跟什么」未说明（护理员跳过追问）。</p>' : ''}

    <h2>二、其余老人：无异常是怎么确认的</h2>
    ${V.verified.length
      ? `<p>逐个核对：${V.verified.map(v => `${v.bed} 床（${esc(v.by || '')} ${esc(v.at)}）`).join('、')}。</p>`
      : ''}
    ${c && c.blanket
      ? `<p>一句带过：${beds(c.blanketBeds)} · 今日无异常 · ${esc(c.at)} 由 ${esc(c.by)} 口头确认。</p>`
      : ''}
    ${(!V.verified.length && !(c && c.blanket)) ? '<p>没有这条记录。</p>' : ''}

    <h2>三、未关闭事项</h2>
    ${V.open.length
      ? `<table><thead><tr><th>事项</th><th>类别</th><th>处理结果</th><th>关闭人 · 时间</th></tr></thead>
         <tbody>${V.open.map(o => `<tr><td>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</td>
           <td>${esc(KIND[o.kind] || '事项')}</td><td class="lg-open">未关闭</td><td>—</td></tr>`).join('')}</tbody></table>`
      : '<p>今天没有未关闭事项。</p>'}

    <h2>四、已关闭事项（怎么处理的）</h2>
    ${V.closed.length
      ? `<table><thead><tr><th>事项</th><th>类别</th><th>处理结果</th><th>关闭人 · 时间</th></tr></thead>
         <tbody>${V.closed.map(closeRow).join('')}</tbody></table>`
      : '<p>今天还没有关闭记录。</p>'}

    <h2>五、交接确认回执</h2>
    <p>早班：${esc(a.state)}${a.at ? ' · ' + esc(a.at) : ''}。
       夜班：${esc(b.state)}${st.confirmed
      ? ` · ${esc(st.confirmedBy || '')} ${esc(st.confirmedAt || '')} 确认，看到 ${st.seenItems || 0} 项`
      : '（还没人确认）'}。</p>

    <p class="lg-foot">本页由系统按数据库中的记录生成，未作任何补充或推断。
      没有记录的地方就写「没有」，不补。</p>
  </div>`;
}

/* ── 屏幕 ── */
function render() {
  document.getElementById('clock').textContent = V.clock;
  if (LEDGER_MODE) {
    document.getElementById('root').innerHTML = `
      <div class="no-print" style="display:flex;gap:12px;margin-bottom:16px">
        <a class="btn-print" style="margin-left:0;text-decoration:none"
           href="?t=${encodeURIComponent(TOKEN)}">← 回看板</a>
        <button class="btn-print" style="margin-left:0" onclick="window.print()">打印 / 存 PDF</button>
      </div>
      ${ledger(true)}`;
    return;
  }
  const st = V.stats, w = V.ward, u = V.urgent || { n: 0, call: 0, med: 0 };
  const urgentLine = [
    u.call ? `${u.call} 个呼叫没人接` : '',
    u.med ? `${u.med} 个用药问题没确认` : '',
  ].filter(Boolean).join(' · ');

  document.getElementById('root').innerHTML = `
    <div class="dash">
      <div class="boss-hd">
        <div>
          <h2>今日 · ${esc(V.date)}</h2>
          <div class="sub">数据来自交接单和未闭合事项，实时算出来。没有折线图，没有趋势。</div>
        </div>
        <a class="btn-print" style="text-decoration:none" href="?t=${encodeURIComponent(TOKEN)}&ledger=1">看账本</a>
        <button class="btn-print" style="margin-left:0" onclick="window.print()">打印</button>
      </div>

      ${u.n ? `<div class="urgent">⚠ ${esc(urgentLine)}——已经在「未闭合」最上面标红，关掉时必须写一句怎么处理的。</div>` : ''}

      <div class="nums">
        <div class="num"><div class="v">${st.residents}</div><div class="l">本班在院<span>全院 ${st.beds} 床</span></div></div>
        <div class="num"><div class="v">${st.count}</div><div class="l">今日交接项<span>本班 ${w.handoverItems ? '已逐条列出' : '还没有交接单'}</span></div></div>
        <div class="num ${st.open ? 'bad' : 'good'}"><div class="v">${st.open}</div><div class="l">未闭合<span>${u.n ? '其中 ' + u.n + ' 项有人在等' : '都是交班遗留'}</span></div></div>
        <div class="num ${st.confirmed ? 'good' : 'text'}"><div class="v">${st.confirmed ? '已确认' : '待确认'}</div>
          <div class="l">交接确认<span>${st.confirmed
        ? esc(st.confirmedBy || '') + ' ' + esc(st.confirmedAt || '') + (st.seenItems ? ' · 看到 ' + st.seenItems + ' 项' : '')
        : '接班的人签，交班的人签不了'}</span></div></div>
      </div>

      <div class="row2">
        <div class="panel">
          <h3>班次 <span>交接链走到哪一步</span></h3>
          ${V.shifts.map(s => `<div class="shift-row">
            <div class="sr-l"><b>${esc(s.name)}</b><span>${esc(s.who)} · ${esc(s.range)}</span></div>
            <div class="sr-r"><span class="spill ${s.state === '待确认' ? 'warn' : (s.state === '已确认' || s.state === '已交接' ? 'ok' : '')}">${esc(s.state)}</span>${s.at ? `<span class="sr-t">${esc(s.at)}</span>` : ''}</div>
          </div>`).join('')}
        </div>

        <div class="panel">
          <h3>本班 <span>今日</span></h3>
          <div class="mini">
            <div><b>${w.changed}</b><span>有变化的人</span></div>
            <div><b>${w.pending}</b><span>待核实<span class="mini-n">家属还没回的</span></span></div>
            <div><b>${w.records}</b><span>护理记录</span></div>
            <div><b>${w.shiftResidents}</b><span>本班人数</span></div>
          </div>
        </div>
      </div>

      ${coveragePanel()}

      <div class="unc"><h3>⚠ 未闭合 <span>${V.open.length} 项 · 按「谁在等」排序</span></h3>
        ${V.open.length ? V.open.map(o => `<div class="it k-${esc(o.kind || 'task')}">
          <div class="main"><span><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</span>
          <button class="btn sm ghost" onclick="this.closest('.it').querySelector('.det').classList.toggle('hidden')">查看</button></div>
          <div class="det hidden">${esc(o.last)} · 来源：${esc(SRC[o.kind] || '交班遗留')} · 关闭时要写处理结果</div></div>`).join('')
        : `<div class="zero">✓ 今天没有没关掉的事。</div>`}
      </div>

      <div class="panel wide">
        <h3>今日交接了什么 <span>${V.handover ? esc(V.handover.by) + ' · ' + esc(V.handover.at) : '交接单还没生成'}</span></h3>
        ${V.handover
        ? `<div class="items">${V.handover.items.map(i => `<span class="item${i.k === 'miss' ? ' miss' : ''}">${i.bed ? esc(i.bed) + ' 床 · ' : ''}${esc(i.text)}${i.k === 'advice' ? ' <em class="itag">系统建议</em>' : i.k === 'todo' ? ' <em class="itag amber">下一班执行</em>' : i.k === 'fact' ? ' <em class="itag">档案</em>' : ''}</span>`).join('')}</div>`
        + (V.handover.missing ? '<div class="warn-line">⚠ 有一条「要你跟什么」没交代，夜班看不到。</div>' : '')
        : '<div class="rail-none">今天还没有生成交接单。</div>'}
      </div>

      <div class="note">没有折线图，没有趋势，没有经营报表。就一页，回答一个问题。</div>
    </div>
    ${ledger()}`;
}

load();
