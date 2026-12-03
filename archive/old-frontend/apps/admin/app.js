/* 院长端。只读：这里没有任何可以改数据的地方。
   它只回答一个问题——今天有什么没关掉。
   每个数字都要能说清口径：在院是本班还是全院、有变化是几个人、确认是几次。 */
const { esc } = JB;
let V = null;

async function load() {
  try {
    const s = await JB.session();
    document.getElementById('who').textContent = s.session.title;
    V = (await JB.view()).view;
    render();
  } catch (e) { JB.renderAuthError(e); return; }
  // 有人交班、有人关事项——这页是看板，数字要自己动，不能靠刷新
  JB.watch(async () => {
    try { V = (await JB.view()).view; render(); } catch (e) { }
  });
}

const KIND = { risk: '九防', med: '用药', call: '呼叫', pending: '待核实', task: '遗留' };

function render() {
  document.getElementById('clock').textContent = V.clock;
  const st = V.stats, w = V.ward, sheets = V.handovers || [];
  const conf = `${st.shiftsConfirmed}/${st.shiftsTotal}`;
  document.getElementById('root').innerHTML = `
    <div class="boss-hd">
      <div>
        <h2>今日 · ${esc(V.date)}</h2>
        <div class="sub">数据来自交接单和未闭合事项，实时算出来。没有折线图，没有趋势。</div>
      </div>
    </div>

    <div class="nums">
      <div class="num"><div class="v">${st.residents}</div><div class="l">本班在院<span>全院 ${st.beds} 床</span></div></div>
      <div class="num"><div class="v">${st.count}</div><div class="l">今日交接项</div></div>
      <div class="num ${st.open ? 'bad' : 'good'}"><div class="v">${st.open}</div><div class="l">未闭合</div></div>
      <div class="num ${st.confirmed ? 'good' : 'text'}"><div class="v">${st.confirmed ? conf : '待确认'}</div><div class="l">交接确认<span>${st.confirmedBy ? esc(st.confirmedBy) + ' ' + esc(st.confirmedAt) : '接班的人签'}</span></div></div>
    </div>

    <div class="row2">
      <div class="panel">
        <h3>班次 <span>交接链走到哪一步</span></h3>
        ${V.shifts.map(s => `<div class="shift-row">
          <div class="sr-l"><b>${esc(s.name)}</b><span>${s.who ? esc(s.who) + ' · ' : ''}${esc(s.range)}</span></div>
          <div class="sr-r"><span class="spill ${s.state === '待确认' ? 'warn' : (s.state === '已确认' || s.state === '已交接' ? 'ok' : '')}">${esc(s.state)}</span>${s.at ? `<span class="sr-t">${esc(s.at)}</span>` : ''}</div>
        </div>`).join('')}
      </div>

      <div class="panel">
        <h3>本班 <span>今日</span></h3>
        <div class="mini">
          <div><b>${w.changed}</b><span>有变化的人</span></div>
          <div><b>${w.pending}</b><span>待核实</span></div>
          <div><b>${w.records}</b><span>护理记录</span></div>
          <div><b>${w.shiftResidents}</b><span>本班人数</span></div>
        </div>
      </div>
    </div>

    <div class="unc"><h3>⚠ 未闭合 <span>${V.open.length} 项</span></h3>
      ${V.open.length ? V.open.map(o => `<div class="it">
        <div class="main"><span><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</span>
        <button class="btn sm ghost" onclick="this.closest('.it').querySelector('.det').classList.toggle('hidden')">查看</button></div>
        <div class="det hidden">${esc(o.last)} · 事项来源：${o.pin ? '床边规则闸门' : '交班遗留'} · 关闭时要写处理结果</div></div>`).join('')
      : `<div class="zero">✓ 今天没有没关掉的事。</div>`}
    </div>

    <div class="panel wide">
      <h3>今日交接了什么 <span>${sheets.length} 位 · ${st.count} 项</span></h3>
      ${sheets.length
      ? sheets.map(x => `<div style="margin:12px 0 0;padding-top:10px;border-top:1px solid #EFE8DA">
          <div class="sub" style="margin-bottom:6px"><b>${esc(x.bedLabel)}</b> · ${esc(x.by)} ${esc(x.at)}</div>
          <div class="items">${x.items.map(i => `<span class="item${i.k === 'miss' ? ' miss' : ''}">${esc(i.text)}</span>`).join('')}</div>
          ${x.missing ? '<div class="warn-line">⚠ 有一条「要你跟什么」没交代，接班的人看不到。</div>' : ''}
        </div>`).join('')
      : '<div class="rail-none">今天还没有生成交接单。</div>'}
    </div>

    <div class="note">没有折线图，没有趋势，没有经营报表。就一页，回答一个问题。</div>`;
}

load();
