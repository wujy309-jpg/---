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
/* ?archive=1 往期列表；?ledger=1&day=YYYY-MM-DD 打开某一天的存档副本 */
const ARCHIVE_MODE = QS.get('archive') === '1';
const DAY = QS.get('day');
/* ?card=roster|items|open|confirm 直接打开某一块明细：
   院长可以把「未闭合」这一页单独收藏或转给人，不用每次点一遍。 */
const CARD = QS.get('card');

async function load() {
  try {
    const s = await JB.session();
    document.getElementById('who').textContent = s.session.title;
    V = (await JB.view()).view;
    render();
    if (CARD && DRILL[CARD]) openDrill(CARD);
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

/* 「查看」展开的那一行：把一条未闭合的来龙去脉说清。
   原来只有「上次执行 + 来源 + 一句规则」，缺的是——这条几点进的系统、应在哪个班次内关、
   关掉它有没有门槛。这三样正是出事复盘时院长会追问的。 */
const hm = s => { const m = /(\d{1,2}):(\d{2})/.exec(s || ''); return m ? (+m[1]) * 60 + (+m[2]) : null; };

/* 现在这一班是谁：从班次表的时间和当前时钟算，不写死。
   夜班的 range 是「19:00–次日 07:00」，跨零点，所以要分两种区间判断。 */
function onDutyName() {
  const c = hm(V.clock);
  const row = (V.shifts || []).find(x => {
    const p = String(x.range || '').split('–');
    if (p.length < 2) return false;
    const a = hm(p[0]), b = hm(p[1]);
    if (a == null || b == null || c == null) return false;
    return a <= b ? (c >= a && c < b) : (c >= a || c < b);
  });
  return row ? row.name : null;
}

function shiftWindow(shift) {
  const s = shift || '';
  const name = s.includes('夜班') ? '夜班'
    : s.includes('白班') ? '白班'
      : s.includes('当班') ? onDutyName() : null;
  if (!name) return '';
  const row = (V.shifts || []).find(x => x.name === name);
  return row ? `（${row.range}）` : '';
}

function openDetail(o) {
  const raw = o.last || '';
  const last = /^\d{2}:\d{2}$/.test(raw) ? `上次执行 ${esc(raw)}` : esc(raw || '—');
  // 种子那条「3 床·翻身」不是今天进的系统，created 为空就不编时间，如实写没记录
  const created = o.created ? `建立于 ${esc(o.created)}` : '建立时间未记录（不是今天产生的）';
  const lock = (o.kind === 'risk' || o.kind === 'med')
    ? '关闭时必须写一句处理结果，不写关不掉'
    : '关闭时可以附一句处理结果';
  return `${last} · 来源：${esc(SRC[o.kind] || '交班遗留')} · 应做：${esc(o.shift)}${shiftWindow(o.shift)}`
    + `<br>${created} · ${lock}`;
}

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

function ledger(D, on) {
  const c = D.coverage, h = D.handover, st = D.stats;
  const a = D.shifts[0], b = D.shifts[1];
  const item = i => `<tr><td>${i.bed ? esc(i.bed) + ' 床' : '—'}</td><td>${esc(i.text)}</td><td>${esc(ITEM[i.k] || '')}</td></tr>`;
  const closeRow = o => `<tr><td>${esc(o.text)}</td><td>${esc(KIND[o.kind] || '事项')}</td>
    <td>${o.resolution ? esc(o.resolution) : '—'}</td><td>${esc(o.by || '')}${o.at ? ' · ' + esc(o.at) : ''}</td></tr>`;
  return `<div class="ledger${on ? ' on' : ''}">
    <h1>接班 · 交班记录</h1>
    <div class="lg-meta">
      <span>日期：${esc(D.date)}</span><span>白班 ${esc(a.range)} · ${esc(a.who)} → ${esc(b.name)}</span>
      <!-- 谁交的、几点交的：这份东西的价值一半在签字，抬头就得写清 -->
      <span>交班人：${h ? esc(h.by) + ' ' + esc(h.at) : '（今天还没有交接单）'}</span>
      <span>本页生成：${esc(D.clock)}</span>
    </div>

    <h2>一、这一班交了什么</h2>
    ${h ? `<table><thead><tr><th>床号</th><th>内容</th><th>来源</th></tr></thead>
      <tbody>${h.items.map(item).join('')}</tbody></table>` : '<p>今天没有生成交接单。</p>'}
    ${c && c.todoMissing ? '<p class="lg-warn">⚠ ④「要你跟什么」未说明（护理员跳过追问）。</p>' : ''}

    <h2>二、其余老人：无异常是怎么确认的</h2>
    ${D.verified.length
      ? `<p>逐个核对：${D.verified.map(v => `${v.bed} 床（${esc(v.by || '')} ${esc(v.at)}）`).join('、')}。</p>`
      : ''}
    ${c && c.blanket
      ? `<p>一句带过：${beds(c.blanketBeds)} · 今日无异常 · ${esc(c.at)} 由 ${esc(c.by)} 口头确认。</p>`
      : ''}
    ${(!D.verified.length && !(c && c.blanket)) ? '<p>没有这条记录。</p>' : ''}

    <h2>三、没关掉的事</h2>
    ${D.open.length
      ? `<table><thead><tr><th>事项</th><th>类别</th><th>处理结果</th><th>关闭人 · 时间</th></tr></thead>
         <tbody>${D.open.map(o => `<tr><td>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</td>
           <td>${esc(KIND[o.kind] || '事项')}</td><td class="lg-open">未关闭</td><td>—</td></tr>`).join('')}</tbody></table>`
      : '<p>今天没有没关掉的事。</p>'}

    <h2>四、已关闭事项（怎么处理的）</h2>
    ${D.closed.length
      ? `<table><thead><tr><th>事项</th><th>类别</th><th>处理结果</th><th>关闭人 · 时间</th></tr></thead>
         <tbody>${D.closed.map(closeRow).join('')}</tbody></table>`
      : '<p>今天还没有关闭记录。</p>'}

    <h2>五、交接确认回执</h2>
    <p>白班：${esc(a.state)}${a.at ? ' · ' + esc(a.at) : ''}。
       夜班：${esc(b.state)}${st.confirmed
      ? ` · ${esc(st.confirmedBy || '')} ${esc(st.confirmedAt || '')} 确认，看到 ${st.seenItems || 0} 项`
      : '（还没人确认）'}。</p>

    <!-- 页脚这句是说「未作补充」，那也得让人能核：把本页到底装了多少条摆出来 -->
    <div class="lg-meta" style="margin-top:20px;padding-top:6px;border-top:1px dashed #999">
      <span>本页含：${h ? h.items.length : 0} 条交接项 · ${D.open.length} 条没关掉的事 · ${D.closed.length} 条已关闭
        · ${D.verified.length} 次逐个核对</span>
      <span>${h ? '交接 ' + esc(h.at) : '未交接'} → ${st.confirmedAt ? '确认 ' + esc(st.confirmedAt) : '尚未确认'}</span>
    </div>

    <p class="lg-foot">本页由系统按数据库中的记录生成，未作任何补充或推断。
      没有记录的地方就写「没有」，不补。</p>
  </div>`;
}

/* ── 屏幕 ── */
function render() {
  document.getElementById('clock').textContent = V.clock;
  const TODAY_KEY = V.today_key || '';

  /* 往期存档：列出库里有记录的每一天，点开就是那天的原账。 */
  if (ARCHIVE_MODE) {
    const list = V.archive || [];
    document.getElementById('root').innerHTML = `
      <div class="no-print" style="display:flex;gap:12px;margin-bottom:16px">
        <a class="btn-print" style="margin-left:0;text-decoration:none"
           href="?t=${encodeURIComponent(TOKEN)}">← 回看板</a>
      </div>
      <div class="panel wide">
        <h3>往期存档 <span>${list.length} 天 · 每天交接确认后自动冻结一份</span></h3>
        ${list.length ? `<table class="drill-tb">
          <thead><tr><th style="width:190px">日期</th><th style="width:170px">交班人</th><th>交接项</th><th>没关掉</th><th>交接确认</th><th style="width:90px"></th></tr></thead>
          <tbody>${list.map(a => {
      const isToday = a.date_key === TODAY_KEY;
      return `<tr>
              <td>${esc(a.date)}${isToday ? ' <em class="covtag is-blanket">今天</em>' : ''}</td>
              <td>${a.handover
          ? esc(a.handover.by) + ' ' + esc(a.handover.at)
          : '<span class="drill-note">没有交接单</span>'}</td>
              <td>${a.stats.count} 条</td>
              <td>${a.stats.open} 项</td>
              <td>${a.stats.confirmed
          ? esc(a.stats.confirmedBy || '') + ' ' + esc(a.stats.confirmedAt || '')
          : '<span class="drill-note">当时还没人确认</span>'}</td>
              <td><a href="?t=${encodeURIComponent(TOKEN)}&ledger=1&day=${encodeURIComponent(a.date_key)}">打开账本</a></td>
            </tr>`;
    }).join('')}</tbody></table>`
        : `<div class="rail-none">还没有存档。每天交接确认后，系统会自动把这一天的账本冻结一份，
             以后出问题按日期翻回来就行。</div>`}
        <div class="drill-lead" style="margin:14px 0 0">存档里存的是<b>那一天原样的账本</b>——谁交的、交了什么、
          没关掉什么、谁几点确认看到了几条。不存汇总、不做趋势：翻回来看到的是当时的记录，不是事后算出来的结论。</div>
      </div>`;
    return;
  }

  if (LEDGER_MODE) {
    /* ?day=YYYY-MM-DD 打开的是存档副本，不是现在这一天的实时账。 */
    let D = V, note = '';
    if (DAY) {
      const hit = (V.archive || []).find(a => a.date_key === DAY);
      if (!hit) {
        document.getElementById('root').innerHTML = `
          <div class="no-print" style="display:flex;gap:12px;margin-bottom:16px">
            <a class="btn-print" style="margin-left:0;text-decoration:none"
               href="?t=${encodeURIComponent(TOKEN)}&archive=1">← 往期存档</a>
          </div>
          <div class="panel wide"><h3>找不到这天的存档</h3>
            <div class="rail-none">${esc(DAY)} 没有存档记录。换一天，或者回往期列表看看有哪些天。</div></div>`;
        return;
      }
      D = hit;
      note = `<div class="drill-lead" style="max-width:980px;margin-bottom:14px">
        这是 <b>${esc(hit.date)}</b> 的<b>存档副本</b>（存于 ${esc(hit.clock)}），不是实时数据。
        出问题时看的是这一份——它记的是当时那天发生过什么，不会因为后来改了而变。</div>`;
    }
    document.getElementById('root').innerHTML = `
      <div class="no-print" style="display:flex;gap:12px;margin-bottom:16px">
        <a class="btn-print" style="margin-left:0;text-decoration:none"
           href="?t=${encodeURIComponent(TOKEN)}${DAY ? '&archive=1' : ''}">← ${DAY ? '往期存档' : '回看板'}</a>
        <button class="btn-print" style="margin-left:0" onclick="window.print()">打印 / 存 PDF</button>
      </div>
      ${note}
      ${ledger(D, true)}`;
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
          <div class="sub">数据来自交接单和没关掉的事，实时算出来。</div>
        </div>
        <a class="btn-print" style="margin-left:auto;text-decoration:none" href="?t=${encodeURIComponent(TOKEN)}&archive=1">往期${(V.archive || []).length ? ` ${(V.archive || []).length}` : ''}</a>
        <a class="btn-print" style="margin-left:0;text-decoration:none" href="?t=${encodeURIComponent(TOKEN)}&ledger=1">看账本</a>
        <button class="btn-print" style="margin-left:0" onclick="window.print()">打印</button>
      </div>

      ${u.n ? `<div class="urgent">⚠ ${esc(urgentLine)}——已经在「没关掉的事」最上面标红，关掉时必须写一句怎么处理的。</div>` : ''}

      <div class="nums">
        <button class="num" type="button" data-card="roster" aria-haspopup="dialog">
          <div class="v">${st.residents}</div>
          <div class="l">本班在册<span>本班名册 · 全院 ${st.beds} 张床</span></div>
          <span class="num-more">看是哪几位 ›</span>
        </button>
        <button class="num" type="button" data-card="items" aria-haspopup="dialog">
          <div class="v">${st.count}</div>
          <div class="l">今日交接项<span>${w.handoverItems ? '可逐条核对' : '本班还没有交接单'}</span></div>
          <span class="num-more">看每一条 ›</span>
        </button>
        <button class="num ${st.open ? 'bad' : 'good'}" type="button" data-card="open" aria-haspopup="dialog">
          <div class="v">${st.open}</div>
          <div class="l">没关掉的事<span>${u.n ? '其中 ' + u.n + ' 项有人在等'
        : (st.open ? '都是交班遗留' : '今天没有没关掉的事')}</span></div>
          <span class="num-more">看怎么没关的 ›</span>
        </button>
        <button class="num ${st.confirmed ? 'good' : 'text'}" type="button" data-card="confirm" aria-haspopup="dialog">
          <div class="v">${st.confirmed ? '已确认' : '待确认'}</div>
          <div class="l">交接确认<span>${st.confirmed
        ? esc(st.confirmedBy || '') + ' ' + esc(st.confirmedAt || '') + (st.seenItems ? ' · 看到 ' + st.seenItems + ' 项' : '')
        : '接班的人签，交班的人签不了'}</span></div>
          <span class="num-more">看回执 ›</span>
        </button>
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

      <div class="unc"><h3>⚠ 哪几件还没关掉 <span>${V.open.length} 项 · 按「谁在等」排序</span></h3>
        ${V.open.length ? V.open.map(o => `<div class="it k-${esc(o.kind || 'task')}">
          <div class="main"><span><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</span>
          <button class="btn sm ghost" onclick="this.closest('.it').querySelector('.det').classList.toggle('hidden')">查看</button></div>
          <div class="det hidden">${openDetail(o)}</div></div>`).join('')
        : `<div class="zero">✓ 今天没有没关掉的事。</div>`}
      </div>

      <div class="panel wide">
        <h3>今日交接了什么 <span>${V.handover ? esc(V.handover.by) + ' · ' + esc(V.handover.at) : '交接单还没生成'}</span></h3>
        ${V.handover
        ? `<div class="items">${V.handover.items.map(i => `<span class="item${i.k === 'miss' ? ' miss' : ''}">${i.bed ? esc(i.bed) + ' 床 · ' : ''}${esc(i.text)}${i.k === 'advice' ? ' <em class="itag">系统建议</em>' : i.k === 'todo' ? ' <em class="itag amber">下一班执行</em>' : i.k === 'fact' ? ' <em class="itag">档案</em>' : ''}</span>`).join('')}</div>`
        + (V.handover.missing ? '<div class="warn-line">⚠ 有一条「要你跟什么」没交代，夜班看不到。</div>' : '')
        : '<div class="rail-none">今天还没有生成交接单。</div>'}
      </div>
    </div>
    ${ledger(V)}`;
}

/* ── 四个数字点开：数字背后到底是谁、哪一条 ──
   院长端只读，所以这里只做一件事——把已经发到前端的行摊开，不新算任何数。
   每一块都先写口径，再列明细：数字和明细对不上，点开一眼就能发现。 */

const COV = {
  named: ['具名交接', 'is-named'],
  verified: ['逐个核对过', 'is-verified'],
  blanket: ['一句「都正常」带过', 'is-blanket'],
  side: ['只在侧栏提了一句', 'is-side'],
  miss: ['这一班没提到', 'is-miss'],
  none: ['还没有交接单', ''],
};

const covTag = r => {
  const c = COV[r.cov] || COV.none;
  return `<em class="covtag ${c[1]}">${esc(c[0])}</em>`;
};

function rosterTable(list) {
  return `<table class="drill-tb">
    <thead><tr><th style="width:70px">床号</th><th>老人</th><th style="width:200px">这一班的结论</th></tr></thead>
    <tbody>${list.map(r => `<tr>
      <td>${esc(r.bed)} 床</td>
      <td>${esc(r.name)}<span class="drill-note">${esc(r.age)} 岁 · ${esc(r.tag)}</span></td>
      <td>${covTag(r)}</td></tr>`).join('')}</tbody></table>`;
}

function drillRoster() {
  const st = V.stats, list = V.roster || [];
  if (!list.length) {
    return {
      title: '本班在册', sub: `${st.residents} 位 · 全院 ${st.beds} 张床`,
      body: `<div class="drill-lead">服务端这一版还没把名册发下来（跑的是旧进程）。
        重启服务后，这里会列出这 ${st.residents} 位到底是谁、这一班各自交到没有。
        数字本身不算错：${st.residents} 是本班名册人数，${st.beds} 是全院床位。</div>`,
    };
  }
  const bedsTxt = list.map(r => r.bed + ' 床').join(' / ');
  const lead = `<div class="drill-lead">
    <b>${st.residents}</b> 位是本班名册上的（${esc(bedsTxt)}）。全院 ${st.beds} 张床，这个班只管其中这几位——
    所以它是<b>本班人数</b>，不是全院入住人数，也不是此刻在院人数（请假外出、住院转出都不扣）。
    <br>下面每位的结论是从交接单的覆盖情况推出来的，没被提到的就写「没提到」，不替护理员说「正常」。</div>`;
  return {
    title: '本班在册',
    sub: `${st.residents} 位 · 全院 ${st.beds} 张床`,
    body: lead + rosterTable(list)
      + (V.handover
        ? `<div class="drill-lead" style="margin:14px 0 0">这张表和上面「这一班交全了吗」是同一条数据：
           具名交接 + 逐个核对 + 一句带过 + 侧栏提到 + 没提到，加起来正好 ${st.residents} 位。</div>`
        : `<div class="drill-none" style="margin-top:14px">今天还没交班，所以这几位现在都还没有结论。</div>`),
  };
}

function drillItems() {
  const h = V.handover;
  if (!h) {
    return {
      title: '今日交接项', sub: '0 条',
      body: `<div class="drill-lead">今天还没有生成交接单。这里是 0——<b>不是「今天没事」，是「还没交班」</b>。</div>
        <div class="drill-none">等白班把交接单交了，这一栏才有数字可核。</div>`,
    };
  }
  const rows = h.items.map(i => `<tr>
    <td style="width:70px">${i.bed ? esc(i.bed) + ' 床' : '—'}</td>
    <td>${esc(i.text)}</td>
    <td style="width:110px">${esc(ITEM[i.k] || '')}</td></tr>`).join('');
  return {
    title: '今日交接项', sub: `${h.items.length} 条 · ${h.by} ${h.at} 生成`,
    body: `<div class="drill-lead">这个数数的是<b>条目</b>，不是人数：同一位老人说了三件事就是三条。
      「系统建议」是系统按九防加的，不是护理员说的，单独列在来源里。
      交班后补录的条目也在表里——卡片上的数字就是这张表的行数，对得上。</div>
      <table class="drill-tb"><thead><tr><th>床号</th><th>内容</th><th>来源</th></tr></thead>
      <tbody>${rows}</tbody></table>
      ${h.missing ? '<div class="warn-line" style="margin-top:12px">⚠ 有一条「要你跟什么」没交代，夜班看不到。</div>' : ''}`,
  };
}

function drillOpen() {
  const list = V.open || [], closed = V.closed || [];
  const openRows = list.map(o => `<tr>
    <td style="width:84px"><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em></td>
    <td>${esc(o.text)}<span class="drill-note">${esc(o.reason)} · 由${esc(o.shift)}</span></td>
    <td style="width:130px">${esc(o.last)}</td></tr>`).join('');
  const closedRows = closed.map(o => `<tr>
    <td style="width:84px"><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em></td>
    <td>${esc(o.text)}<span class="drill-note">${o.resolution ? '处理结果：' + esc(o.resolution) : '没写处理结果'}</span></td>
    <td style="width:130px">${esc(o.by || '')}${o.at ? ' · ' + esc(o.at) : ''}</td></tr>`).join('');
  return {
    title: '没关掉的事', sub: `${list.length} 项还开着${closed.length ? ` · ${closed.length} 项今天已关` : ''}`,
    body: `<div class="drill-lead">只算<b>还没关掉的</b>。关掉时必须写一句怎么处理的，才会移到下面那一节——
      所以「关了」不等于「消失了」，是留痕。排序按「谁最等不起」：呼叫 &gt; 用药 &gt; 九防 &gt; 待核实 &gt; 遗留。</div>
      ${list.length
        ? `<table class="drill-tb"><thead><tr><th>类别</th><th>事项</th><th>上次执行</th></tr></thead><tbody>${openRows}</tbody></table>`
        : '<div class="drill-none">✓ 今天没有没关掉的事。</div>'}
      ${closed.length
        ? `<h4 class="drill-h4">已关闭 · 怎么处理的</h4>
           <table class="drill-tb"><thead><tr><th>类别</th><th>事项</th><th>关闭人 · 时间</th></tr></thead><tbody>${closedRows}</tbody></table>`
        : ''}`,
  };
}

function drillConfirm() {
  const st = V.stats, sh = V.shifts || [];
  const chain = sh.map(s => `<div class="shift-row">
      <div class="sr-l"><b>${esc(s.name)}</b><span>${esc(s.who)} · ${esc(s.range)}</span></div>
      <div class="sr-r"><span class="spill ${s.state === '待确认' ? 'warn' : (s.state === '已确认' || s.state === '已交接' ? 'ok' : '')}">${esc(s.state)}</span>${s.at ? `<span class="sr-t">${esc(s.at)}</span>` : ''}</div>
    </div>`).join('');
  const receipt = st.confirmed
    ? `<dl class="drill-kv"><dt>谁签的</dt><dd>${esc(st.confirmedBy || '')}（夜班）</dd>
        <dt>几点签的</dt><dd>${esc(st.confirmedAt || '')}</dd>
        <dt>签的时候看到几条</dt><dd>${st.seenItems || 0} 条</dd></dl>`
    : `<div class="drill-none">还没人签。现在该轮到夜班（小周）签——交班的人签不了。</div>`;
  return {
    title: '交接确认',
    sub: st.confirmed ? `已确认 · ${st.confirmedBy || ''} ${st.confirmedAt || ''}` : '待确认',
    body: `<div class="drill-lead">回执必须由<b>接班的人</b>签，交班的人不能替对方签字。
      这在服务端是硬拦的：护理员的 token 调这个动作直接 403，不是前端把按钮藏起来。</div>
      ${chain}
      <h4 class="drill-h4">回执</h4>${receipt}
      <div class="drill-lead" style="margin:14px 0 0">这一条不是流程装饰。出事那天要能拿出四样东西：
      几点交的、谁交的、谁接了、接的时候看到了几条。</div>`,
  };
}

const DRILL = { roster: drillRoster, items: drillItems, open: drillOpen, confirm: drillConfirm };
let drillFrom = null;

function drillShell() {
  const el = document.createElement('div');
  el.id = 'drill';
  el.className = 'drill';
  el.hidden = true;
  el.innerHTML = `<div class="drill-bg"></div>
    <section class="drill-panel" role="dialog" aria-modal="true" aria-labelledby="drill-t">
      <header class="drill-hd">
        <div><h3 id="drill-t"></h3><div class="drill-sub" id="drill-s"></div></div>
        <button class="drill-x" type="button">关闭</button>
      </header>
      <div class="drill-body" id="drill-b"></div>
    </section>`;
  document.body.appendChild(el);
}

function openDrill(key) {
  const make = DRILL[key];
  if (!make || !V) return;
  const c = make();
  document.getElementById('drill-t').textContent = c.title;
  document.getElementById('drill-s').innerHTML = c.sub || '';
  document.getElementById('drill-b').innerHTML = c.body;
  document.getElementById('drill-b').scrollTop = 0;
  const el = document.getElementById('drill');
  el.hidden = false;
  document.body.classList.add('drill-open');
  drillFrom = document.activeElement;
  el.querySelector('.drill-x').focus();
}

function closeDrill() {
  const el = document.getElementById('drill');
  if (!el || el.hidden) return;
  el.hidden = true;
  document.body.classList.remove('drill-open');
  if (drillFrom && drillFrom.focus) drillFrom.focus();
  drillFrom = null;
}

document.addEventListener('click', e => {
  const card = e.target.closest('[data-card]');
  if (card) { openDrill(card.dataset.card); return; }
  if (e.target.closest('.drill-x') || e.target.classList.contains('drill-bg')) closeDrill();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrill(); });

drillShell();
load();
