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
/* ?card=roster|confirm 直接打开某一块明细（只有这两块有抽屉）：
   院长可以把名册或回执单独收藏或转给人，不用每次点一遍。 */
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

/* 「上次执行」只对遗留任务成立：呼叫是按铃、用药是老人提问、九防是发现。
   一刀切写「上次执行 20:45」，院长会以为护士已经去过一次。 */
const WHEN = { call: '按铃', med: '提问', pending: '自述', risk: '发现', task: '上次执行' };

function openDetail(o) {
  const raw = o.last || '';
  const word = WHEN[o.kind] || '上次执行';
  const last = /^\d{2}:\d{2}$/.test(raw) ? `${word} ${esc(raw)}` : esc(raw || '—');
  // 种子那条「3 床·翻身」不是今天进的系统，created 为空就不编时间，如实写没记录
  const created = o.created ? `建立于 ${esc(o.created)}` : '建立时间未记录（不是今天产生的）';
  // 呼叫和用药、九防一样，是「有人在等」的事：关掉时不写怎么处理的，账本上就只剩一个「已处理」
  const lock = (o.kind === 'risk' || o.kind === 'med' || o.kind === 'call')
    ? '关闭时必须写一句处理结果，不写关不掉'
    : '关闭时可以附一句处理结果';
  return `${last} · 来源：${esc(SRC[o.kind] || '交班遗留')} · 应做：${esc(o.shift)}${shiftWindow(o.shift)}`
    + `<br>${created} · ${lock}`;
}

/* 姓名给人看，工号给系统认人。同名的时候只有工号分得开，
   所以凡写「谁」的地方——交班人、签字人、核对人、关闭人——都带上工号。 */
const byText = (name, id) => esc(name || '') + (id ? ` <span class="pid">${esc(id)}</span>` : '');

/* 「看到 N 项」是确认那一刻的事。确认之后又补录/删了条，就在后面标出差额——
   否则回执写看到 7 项、账本一节列 8 条，院长第一个就问这一句。 */
function seenText(st) {
  if (!st || !st.confirmed) return '';
  const seen = st.seenItems || 0;
  const diff = (st.count || 0) - seen;
  const delta = diff > 0 ? ` · 确认后新增 ${diff} 条`
    : diff < 0 ? ` · 确认后减少 ${-diff} 条` : '';
  return `看到 ${seen} 项${delta}`;
}

/* 账本上要把差额说成一句话：多出来的那几条是谁、什么时候补的，院长得能核。 */
function seenGapNote(st) {
  if (!st || !st.confirmed) return '';
  const seen = st.seenItems || 0, now = st.count || 0;
  if (now === seen) return '';
  if (now > seen) {
    return `确认之后又补录了 ${now - seen} 条：本页 ${now} 条交接项，确认那一刻是 ${seen} 条——`
      + '多出来的这几条不在她签字看到的那份里。';
  }
  return `确认之后删掉了 ${seen - now} 条：本页 ${now} 条交接项，确认那一刻是 ${seen} 条。`;
}

/* ── 查账：把「12 月 12 日 / 上周三 / 昨天」翻成一个日期 ──

   纯规则，不走模型。它只做一件事：听懂你要哪一天，然后把那天的账打开。
   它不回答问题、不总结、不比较——所以它说不出记录里没有的东西。
   认不出来就返回 null，界面直说"没听明白"，绝不猜成"最近一天"。 */
const WEEKDAY = { '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6, '日': 0, '天': 0 };

function isoOf(d) {
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function parseDay(raw) {
  const t = String(raw || '')
    .replace(/[０-９]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0))
    .trim();
  if (!t || !V || !V.today_key) return null;
  const base = new Date(V.today_key + 'T00:00:00');
  const shift = n => { const d = new Date(base); d.setDate(d.getDate() + n); return isoOf(d); };

  if (/今天|当天/.test(t)) return isoOf(base);
  if (/昨天|昨日/.test(t)) return shift(-1);
  if (/前天/.test(t)) return shift(-2);

  const wk = /(上上|上)?\s*(?:周|星期|礼拜)([一二三四五六日天])/.exec(t);
  if (wk) {
    let diff = WEEKDAY[wk[2]] - base.getDay();
    if (diff > 0) diff -= 7;                 // 落在本周之内（已经过去的那个）
    if (wk[1] === '上') diff -= 7;
    if (wk[1] === '上上') diff -= 14;
    return shift(diff);
  }

  const ymd = /(\d{4})\s*[-\/年]\s*(\d{1,2})\s*[-\/月]\s*(\d{1,2})/.exec(t);
  if (ymd) return `${ymd[1]}-${String(+ymd[2]).padStart(2, '0')}-${String(+ymd[3]).padStart(2, '0')}`;

  const md = /(\d{1,2})\s*[月\/\-]\s*(\d{1,2})/.exec(t);
  if (md) {
    const m = +md[1], d = +md[2];
    if (m >= 1 && m <= 12 && d >= 1 && d <= 31) {
      return `${base.getFullYear()}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
    }
  }
  return null;
}

function lookupDay() {
  const el = document.getElementById('dayIn');
  const hint = document.getElementById('dayHint');
  const key = parseDay(el ? el.value : '');
  const list = (V && V.archive) || [];
  if (!key) {
    hint.textContent = '我没听明白是哪一天。可以试：12/12、12 月 12 日、上周三、昨天。';
    hint.className = 'lookup-hint bad';
    return;
  }
  const hit = list.find(a => a.date_key === key);
  if (!hit) {
    hint.textContent = list.length
      ? `那天没有存档（${key}）。现在有 ${list.length} 天：` + list.map(a => a.date_key).join('、')
      : '还没有任何存档。每天交接确认后会自动冻结一份。';
    hint.className = 'lookup-hint bad';
    return;
  }
  location.href = `?t=${encodeURIComponent(TOKEN)}&ledger=1&day=${encodeURIComponent(key)}`;
}

/* ── 屏幕版：一页看板 ── */
function coveragePanel() {
  const c = V.coverage;
  if (!c) {
    // 还没有交接单时也能点：这时它回答的是「这几位是谁」——
    // 名册不是空的，只是这一班还没有结论。点了没反应比点了看到空更让人困惑。
    return `<div class="panel wide cov cov-btn" data-card="roster" role="button" tabindex="0" aria-haspopup="dialog">
      <h3>这一班交全了吗 <span>还没有交接单</span><span class="cov-more">看是哪几位 ›</span></h3>
      <div class="rail-none">今天还没有生成交接单，现在没有可核对的交接范围。</div></div>`;
  }
  const pct = n => (n / c.total * 100).toFixed(1);
  const covered = c.total - c.unmentioned;
  // 色带只有汇总，没有「是哪几位」——院长下一句一定问这个。
  // 点开直接复用「本班在册」那份明细，不再造第三套视图。
  return `<div class="panel wide cov cov-btn" data-card="roster" role="button" tabindex="0" aria-haspopup="dialog">
    <h3>这一班交全了吗 <span>${covered} / ${c.total} 位有结论</span><span class="cov-more">看是哪几位 ›</span></h3>
    <div class="cov-bar">
      ${c.named ? `<i class="named" style="width:${pct(c.named)}%"></i>` : ''}
      ${c.verified ? `<i class="verified" style="width:${pct(c.verified)}%"></i>` : ''}
      ${c.blanket ? `<i class="blanket" style="width:${pct(c.blanket)}%"></i>` : ''}
      ${c.sideOnly ? `<i class="side" style="width:${pct(c.sideOnly)}%"></i>` : ''}
      ${c.unmentioned ? `<i class="miss" style="width:${pct(c.unmentioned)}%"></i>` : ''}
    </div>
    <div class="cov-line">
      <span><i class="dot named"></i><b>${c.named}</b> 位具名交接${c.named ? `（${beds(c.namedBeds)}）` : ''}</span>
      <span><i class="dot verified"></i><b>${c.verified}</b> 位逐个核对过${c.verified ? `（${beds(c.verifiedBeds)}）` : ''}</span>
      <span><i class="dot blanket"></i><b>${c.blanket}</b> 位只是一句「其余都正常」带过${c.blanket ? `（${beds(c.blanketBeds)}）` : ''}</span>
      ${c.sideOnly ? `<span><i class="dot side"></i><b>${c.sideOnly}</b> 位只在侧栏提了一句${`（${beds(c.sideOnlyBeds)}）`}</span>` : ''}
      ${c.unmentioned ? `<span class="bad"><i class="dot miss"></i><b>${c.unmentioned}</b> 位一次都没提到${`（${beds(c.unmentionedBeds)}）`}</span>` : ''}
    </div>
    ${c.blanket ? `<div class="cov-ev">✅ 无异常确认：${beds(c.blanketBeds)} · 今日无异常 · ${esc(c.at)} 由 ${esc(c.by)} 一句带过——这句话是证据，但不是"逐个看过"。</div>`
      : ''}
    ${c.verified ? `<div class="cov-ev verified">✅ ${esc(c.by)} 把 ${beds(c.verifiedBeds)} 逐个核对过 · ${esc(c.at)}——这几位是真的看过，不是一句带过。</div>`
      : ''}
    ${c.todoMissing ? '<div class="warn-line">⚠ ④「要你跟什么」没交代，接班的人只能自己猜。</div>' : ''}
  </div>`;
}

function ledger(D, on) {
  const c = D.coverage, h = D.handover, st = D.stats;
  const a = D.shifts[0], b = D.shifts[1];
  const item = i => `<tr><td>${i.bed ? esc(i.bed) + ' 床' : '—'}</td><td>${esc(i.text)}</td><td>${esc(ITEM[i.k] || '')}</td></tr>`;
  const closeRow = o => `<tr><td>${esc(o.text)}</td><td>${esc(KIND[o.kind] || '事项')}</td>
    <td>${o.resolution ? esc(o.resolution) : '—'}</td><td>${byText(o.by, o.by_id)}${o.at ? ' · ' + esc(o.at) : ''}</td></tr>`;
  return `<div class="ledger${on ? ' on' : ''}">
    <h1>接班 · 交班记录</h1>
    <div class="lg-meta">
      <span>日期：${esc(D.date)}</span><span>白班 ${esc(a.range)} · ${esc(a.who)} → ${esc(b.name)}</span>
      <!-- 谁交的、几点交的：这份东西的价值一半在签字，抬头就得写清 -->
      <span>交班人：${h ? byText(h.by, h.by_id) + ' ' + esc(h.at) : '（今天还没有交接单）'}</span>
      <span>本页生成：${esc(D.clock)}</span>
    </div>

    <h2>一、这一班交了什么</h2>
    ${h ? `<table><thead><tr><th>床号</th><th>内容</th><th>来源</th></tr></thead>
      <tbody>${h.items.map(item).join('')}</tbody></table>` : '<p>今天没有生成交接单。</p>'}
    ${c && c.todoMissing ? '<p class="lg-warn">⚠ ④「要你跟什么」未说明（护理员跳过追问）。</p>' : ''}

    <h2>二、其余老人：无异常是怎么确认的</h2>
    ${D.verified.length
      ? `<p>逐个核对：${D.verified.map(v => `${v.bed} 床（${byText(v.by, v.by_id)} ${esc(v.at)}）`).join('、')}。</p>`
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

    <h2>五、交接单的修订（谁改的、改前 → 改后）</h2>
    ${(D.revisions || []).length
      ? `<table><thead><tr><th style="width:64px">时间</th><th style="width:150px">谁改的</th><th>改前</th><th>改后</th></tr></thead>
         <tbody>${D.revisions.map(r => `<tr><td>${esc(r.t || '')}</td>
           <td>${byText(r.who, r.by_id)}</td>
           <td>${esc(r.before || '')}</td>
           <td>${esc(r.after || '')}</td></tr>`).join('')}</tbody></table>
         <p class="lg-note">修订是允许的——记忆系统不许改，才是自相矛盾。但改了就得留痕：
           上面每一行都是改之前的原话和改之后的样子，谁改的、几点改的都写着。</p>`
      : '<p>今天没有修订记录（交接单生成后没有被改过）。</p>'}

    <h2>六、交接确认回执</h2>
    <p>白班：${esc(a.state)}${a.at ? ' · ' + esc(a.at) : ''}。
       夜班：${esc(b.state)}${st.confirmed
      ? ` · ${byText(st.confirmedBy, st.confirmedById)} ${esc(st.confirmedAt || '')} 确认，${seenText(st)}`
      : '（还没人确认）'}。</p>
    ${seenGapNote(st) ? `<p class="lg-note">${seenGapNote(st)}</p>` : ''}

    <!-- 底下的签字栏是给「拿出去」准备的：这页纸要能被人签上名、写上日期 -->
    <div class="lg-sign">
      <div class="lg-sign-row"><span>交班人签字</span><i></i><span>接班人签字</span><i></i></div>
      <div class="lg-sign-row"><span>院长签字</span><i></i><span>日期</span><i class="short"></i></div>
    </div>

    <!-- 页脚这句是说「未作补充」，那也得让人能核：把本页到底装了多少条摆出来 -->
    <div class="lg-meta" style="margin-top:14px;padding-top:6px;border-top:1px dashed #999">
      <span>本页含：${h ? h.items.length : 0} 条交接项 · ${D.open.length} 条没关掉的事 · ${D.closed.length} 条已关闭
        · ${D.verified.length} 位逐个核对 · ${(D.revisions || []).length} 条修订</span>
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
        <h3>往期存档 <span>${list.length} 天 · 每天交接确认后自动冻结一份；今天这份还在长，换天才定稿</span></h3>

        <!-- 查账：说一句哪一天，直接把那天的账打开。
             它只做「听懂 → 打开」，不生成任何说法；认不出就直说认不出。 -->
        <div class="lookup">
          <label>查哪一天：</label>
          <input id="dayIn" placeholder="12 月 12 日 / 12/12 / 上周三 / 昨天"
                 onkeydown="if(event.key==='Enter'){lookupDay()}">
          <button class="btn-print" style="margin-left:0" onclick="lookupDay()">查</button>
          <span class="lookup-hint" id="dayHint"></span>
        </div>
        ${list.length ? `<table class="drill-tb">
          <thead><tr><th style="width:190px">日期</th><th style="width:170px">交班人</th><th>交接项</th><th>没关掉</th><th>交接确认</th><th style="width:90px"></th></tr></thead>
          <tbody>${list.map(a => {
      const isToday = a.date_key === TODAY_KEY;
      return `<tr>
              <td>${esc(a.date)}${isToday
          ? ' <em class="covtag is-blanket">今天</em><span class="drill-note">还在长，换天才定稿</span>'
          : '<span class="drill-note">已定稿</span>'}</td>
              <td>${a.handover
          ? esc(a.handover.by) + ' ' + esc(a.handover.at)
          : '<span class="drill-note">没有交接单</span>'}</td>
              <td>${a.stats.count} 条</td>
              <td>${a.stats.open} 项</td>
              <td>${a.stats.confirmed
          ? byText(a.stats.confirmedBy, a.stats.confirmedById) + ' ' + esc(a.stats.confirmedAt || '')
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
      // 今天这一份还在长：每次动作都会重写它。文案不能写成「不会变」——那是假的。
      note = hit.frozen
        ? `<div class="drill-lead" style="max-width:1180px;margin-bottom:14px">
            这是 <b>${esc(hit.date)}</b> 的<b>存档</b>（最后一次刷新 ${esc(hit.clock)}）。这天已经过去，
            这一份<b>不会再被改动</b>——翻回来看到的是当时那天的记录，不是事后重算的结论。</div>`
        : `<div class="drill-lead" style="max-width:1180px;margin-bottom:14px">
            这是 <b>${esc(hit.date)}</b> 的<b>今天的账</b>（最近一次更新 ${esc(hit.clock)}）。
            这一天还没结束，所以它跟着记录走：补一条、关一件事，这一份就会变。
            <b>换天之后才真正冻结</b>，那时翻回来看到的就是定稿。</div>`;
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
        <div class="hd-acts">
          <a class="btn-print" style="text-decoration:none" href="?t=${encodeURIComponent(TOKEN)}&archive=1">往期${(V.archive || []).length ? ` ${(V.archive || []).length}` : ''}</a>
          <a class="btn-print" style="text-decoration:none" href="?t=${encodeURIComponent(TOKEN)}&ledger=1">看账本</a>
          <button class="btn-print" onclick="window.print()">打印</button>
        </div>
      </div>

      ${u.n ? `<div class="urgent">⚠ ${esc(urgentLine)}——已经在下面「哪几件还没关掉」里标红，关掉时必须写一句怎么处理的。</div>` : ''}

      <div class="nums">
        <button class="num" type="button" data-card="roster" aria-haspopup="dialog">
          <div class="v">${st.residents}</div>
          <div class="l">本班在册<span>本班名册 · 全院 ${st.beds} 张床</span></div>
          <span class="num-more">看是哪几位 ›</span>
        </button>
        <button class="num ${st.confirmed ? 'good' : 'text'}" type="button" data-card="confirm" aria-haspopup="dialog">
          <div class="v">${st.confirmed ? '已确认' : '待确认'}</div>
          <div class="l">交接确认<span>${st.confirmed
        ? byText(st.confirmedBy, st.confirmedById) + ' ' + esc(st.confirmedAt || '') + (st.seenItems ? ' · ' + seenText(st) : '')
        : '接班的人签，交班的人签不了'}</span></div>
          <span class="num-more">看回执 ›</span>
        </button>
      </div>

      <div class="row2">
        <div class="panel">
          <h3>班次 <span>交接链走到哪一步 · 点开看这一班是谁</span></h3>
          ${V.shifts.map((s, i) => {
        const ms = s.members || [];
        const m0 = ms[0] || {};
        const head = m0.name || s.who;
        const hid = m0.id || s.whoId;
        const more = ms.length > 1 ? ` 等 ${ms.length} 人` : '';
        return `<button class="shift-row shift-btn" type="button" data-card="shift-${i}" aria-haspopup="dialog">
            <span class="sr-l">
              <span class="sr-top"><b>${esc(s.name)}</b><span class="spill ${s.state === '待确认' ? 'warn' : (s.state === '已确认' || s.state === '已交接' ? 'ok' : '')}">${esc(s.state)}</span>${s.at ? `<span class="sr-at">${esc(s.at)}</span>` : ''}</span>
              <span class="sr-sub">${byText(head, hid)}${more} · ${esc(s.range)}</span>
            </span>
            <span class="sr-more">${ms.length ? `看这 ${ms.length} 人` : '看班次'} ›</span>
          </button>`;
    }).join('')}
        </div>

        <div class="panel">
          <h3>本班 <span>今日 · 每个数点开看是谁、哪一条</span></h3>
          <div class="mini">
            <button class="mini-i" type="button" data-card="ward-changed" aria-haspopup="dialog">
              <b>${w.changed}</b><span>有变化的人</span></button>
            <button class="mini-i" type="button" data-card="ward-pending" aria-haspopup="dialog">
              <b>${w.pending}</b><span>待核实<span class="mini-n">家属还没回的</span></span></button>
            <button class="mini-i" type="button" data-card="ward-records" aria-haspopup="dialog">
              <b>${w.records}</b><span>护理记录</span></button>
            <button class="mini-i" type="button" data-card="roster" aria-haspopup="dialog">
              <b>${w.shiftResidents}</b><span>本班人数</span></button>
          </div>
        </div>
      </div>

      ${coveragePanel()}

      <div class="unc" id="sec-open"><h3>⚠ 哪几件还没关掉 <span>${V.open.length} 项 · 按「谁在等」排序</span></h3>
        ${V.open.length ? V.open.map(o => `<div class="it k-${esc(o.kind || 'task')}">
          <div class="main"><span><em class="kind k-${esc(o.kind || 'task')}">${esc(KIND[o.kind] || '事项')}</em>${esc(o.text)} · ${esc(o.reason)} · 由${esc(o.shift)}</span>
          <button class="btn sm ghost" onclick="this.closest('.it').querySelector('.det').classList.toggle('hidden')">查看</button></div>
          <div class="det hidden">${openDetail(o)}</div></div>`).join('')
        : `<div class="zero">✓ 今天没有没关掉的事。</div>`}
      </div>

      <div class="panel wide" id="sec-items">
        <h3>今日交接了什么 <span>${V.handover
        ? `${V.handover.items.length} 条 · ${esc(V.handover.by)} · ${esc(V.handover.at)}`
        : '交接单还没生成'}</span></h3>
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

function drillConfirm() {
  const st = V.stats, sh = V.shifts || [];
  const chain = sh.map(s => `<div class="shift-row">
      <div class="sr-l"><b>${esc(s.name)}</b><span>${esc(s.who)} · ${esc(s.range)}</span></div>
      <div class="sr-r"><span class="spill ${s.state === '待确认' ? 'warn' : (s.state === '已确认' || s.state === '已交接' ? 'ok' : '')}">${esc(s.state)}</span>${s.at ? `<span class="sr-t">${esc(s.at)}</span>` : ''}</div>
    </div>`).join('');
  const receipt = st.confirmed
    ? `<dl class="drill-kv"><dt>谁签的</dt><dd>${byText(st.confirmedBy, st.confirmedById)}（夜班）</dd>
        <dt>几点签的</dt><dd>${esc(st.confirmedAt || '')}</dd>
        <dt>签的时候看到几条</dt><dd>${st.seenItems || 0} 条</dd>
        ${(st.count || 0) !== (st.seenItems || 0)
      ? `<dt>现在本页有几条</dt><dd>${st.count} 条</dd>` : ''}</dl>
        ${seenGapNote(st) ? `<div class="drill-lead" style="margin-top:10px">${seenGapNote(st)}</div>` : ''}`
    : `<div class="drill-none">还没人签。现在该轮到夜班（小周）签——交班的人签不了。</div>`;
  return {
    title: '交接确认',
    sub: st.confirmed ? `已确认 · ${byText(st.confirmedBy, st.confirmedById)} ${st.confirmedAt || ''}` : '待确认',
    body: `<div class="drill-lead">回执必须由<b>接班的人</b>签，交班的人不能替对方签字。
      这在服务端是硬拦的：护理员的 token 调这个动作直接 403，不是前端把按钮藏起来。</div>
      ${chain}
      <h4 class="drill-h4">回执</h4>${receipt}
      <div class="drill-lead" style="margin:14px 0 0">这一条不是流程装饰。出事那天要能拿出四样东西：
      几点交的、谁交的、谁接了、接的时候看到了几条。</div>`,
  };
}

/* 一个班不止一个人。点开班次看到的是：这一班在岗几位、各自岗位，
   以及记录里能查到的动作。没有账号的人就是空白——不替这个人编。 */
function drillShift(i) {
  const s = (V.shifts || [])[i];
  if (!s) return { title: '班次', sub: '', body: '<div class="drill-none">没有这个班次。</div>' };
  const ms = s.members || [];
  if (!ms.length) {
    // 旧进程还没发 members：不假装"这一班就一个人"，如实说是服务端没发
    return {
      title: s.name,
      sub: `${s.range} · ${s.state}${s.at ? ' ' + s.at : ''}`,
      body: `<div class="drill-lead">服务端这一版还没把在岗名单发下来（跑的是旧进程）。
        这一班现在只显示主班 <b>${esc(s.who)}</b>——但一个班不止一个人，
        重启服务后这里会列出这一班全部在岗的几位，以及各自这一班做了什么。</div>`,
    };
  }
  const rows = ms.map(m => `<tr>
    <td>${byText(m.name, m.id)}${m.account ? '' : '<span class="drill-note">本系统没有账号</span>'}</td>
    <td>${esc(m.role)}</td>
    <td>${m.acts && m.acts.length
      ? m.acts.map(esc).join('<br>')
      : '<span class="drill-note">没有动作记录</span>'}</td></tr>`).join('');
  return {
    title: s.name,
    sub: `${s.range} · 在岗 ${ms.length} 人 · ${s.state}${s.at ? ' ' + s.at : ''}`,
    body: `<div class="drill-lead">这一班在岗的是 <b>${ms.length}</b> 位，不是一个人。
      名单来自排班表；右边那一列只写<b>记录里真的有的动作</b>——谁交的班、谁签的字、
      谁核对过、谁补录过、谁关掉了哪一件。
      没有系统账号的几位，这一列就是空的：系统不认识这个人，就不替他编一条。</div>
      <table class="drill-tb">
        <thead><tr><th style="width:120px">姓名</th><th style="width:110px">岗位</th><th>这一班做了什么</th></tr></thead>
        <tbody>${rows}</tbody></table>
      <div class="drill-lead" style="margin:14px 0 0">人数是排班表上的在岗人数，不是从记录里推出来的——
      人到没到岗，系统看不见；系统只看得见谁动过手。这两件事别混着说。</div>`,
  };
}

/* ── 本班四个数字点开：数字背后是谁、哪一条 ──
   规矩和别处一样：先写这个数怎么算的，再列构成它的行；没有就写「没有」。 */
function drillWardChanged() {
  const w = V.ward || {};
  const list = w.changedList || [];
  return {
    title: '有变化的人',
    sub: `${w.changed || 0} 位 · 今日`,
    body: `<div class="drill-lead"><b>${w.changed || 0}</b> 数的是<b>人</b>，不是单据数——
      这一班有几位老人被报过异常或变化。以前这个数等于「交接单生成了没有」，
      现在从口述里数具体是谁。</div>
      ${list.length ? `<table class="drill-tb">
        <thead><tr><th style="width:90px">床号</th><th>老人</th></tr></thead>
        <tbody>${list.map(r => `<tr><td>${esc(r.bed)} 床</td><td>${esc(r.name)}</td></tr>`).join('')}</tbody>
      </table>` : '<div class="drill-none">今天没有报过异常。</div>'}
      <div class="drill-lead" style="margin:14px 0 0">变化的内容在「今日交接了什么」里，按床号对得上。</div>`,
  };
}

function drillWardPending() {
  const w = V.ward || {};
  const list = w.pendingList || [];
  return {
    title: '待核实',
    sub: `${w.pending || 0} 条 · 家属还没回的`,
    body: `<div class="drill-lead">只数<b>家属还没回</b>的那几条。核实完就掉到 0，
      不会一直挂着——以前这里数的是整个待确认数组，家属回完了还显示 1。</div>
      ${list.length ? `<table class="drill-tb">
        <thead><tr><th style="width:80px">床号</th><th style="width:90px">时间</th><th>冲突在哪</th></tr></thead>
        <tbody>${list.map(p => `<tr><td>${esc(p.bed)} 床</td><td>${esc(p.at || '—')}</td>
          <td>老人自述与档案对不上<span class="drill-note">${esc(p.conflict || '')} · 老人原话留在隔离区，院长端不转述</span></td></tr>`).join('')}</tbody>
      </table>` : '<div class="drill-none">没有待核实的。</div>'}
      <div class="drill-lead" style="margin:14px 0 0">这里只写「有冲突、等家属一句话」，不写老人原话——
      没核实的话不当事实用，也不在院长端复述。</div>`,
  };
}

function drillWardRecords() {
  const w = V.ward || {};
  const list = w.recordList || [];
  return {
    title: '护理记录',
    sub: `${w.records || 0} 条 · 今日`,
    body: `<div class="drill-lead">这是<b>护理记录</b>，和交接单上的条目不是一回事：
      记录是这一天做过什么（吃饭、量血压、活动），交接项是「下班前要交代的话」。</div>
      ${list.length ? `<table class="drill-tb">
        <thead><tr><th style="width:90px">时间</th><th>记录</th></tr></thead>
        <tbody>${list.map(r => `<tr><td>${esc(r.t || '—')}</td><td>${esc(r.text)}</td></tr>`).join('')}</tbody>
      </table>` : '<div class="drill-none">今天还没有护理记录。</div>'}`,
  };
}

// 只留没有等价面板的两块：名册、回执。班次是动态的（见 drillOf）。
// 「今日交接项」和「没关掉的事」点卡片是滚到下面那块列表，不再弹第二份。
const DRILL = {
  roster: drillRoster,
  confirm: drillConfirm,
  'ward-changed': drillWardChanged,
  'ward-pending': drillWardPending,
  'ward-records': drillWardRecords,
};

function drillOf(key) {
  if (DRILL[key]) return DRILL[key];
  const m = /^shift-(\d+)$/.exec(String(key));
  return m ? () => drillShift(Number(m[1])) : null;
}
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
  const make = drillOf(key);
  if (!make || !V) return;
  const c = make();
  document.getElementById('drill-t').textContent = c.title;
  document.getElementById('drill-s').innerHTML = c.sub || '';
  document.getElementById('drill-b').innerHTML = c.body;
  document.getElementById('drill-b').scrollTop = 0;
  const el = document.getElementById('drill');
  el.hidden = false;
  document.body.classList.add('drill-open');
  // 背景整体不可聚焦：不然按 Tab 会跑到抽屉后面去
  const root = document.getElementById('root');
  if ('inert' in root) root.inert = true;
  drillFrom = document.activeElement;
  el.querySelector('.drill-x').focus();
}

function closeDrill() {
  const el = document.getElementById('drill');
  if (!el || el.hidden) return;
  el.hidden = true;
  document.body.classList.remove('drill-open');
  const root = document.getElementById('root');
  if ('inert' in root) root.inert = false;
  if (drillFrom && drillFrom.focus) drillFrom.focus();
  drillFrom = null;
}

/* Tab 在抽屉里循环。inert 挡得住背景，但抽屉内部的最后一项按 Tab 还是会跳出去。 */
const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])';
function trapTab(e) {
  if (e.key !== 'Tab' || !document.querySelector) return;
  const drill = document.getElementById('drill');
  if (!drill || drill.hidden) return;
  const panel = drill.querySelector('.drill-panel');
  if (!panel) return;
  const items = [...panel.querySelectorAll(FOCUSABLE)].filter(x => x.offsetParent !== null);
  if (!items.length) return;
  const first = items[0], last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}
document.addEventListener('keydown', trapTab);

document.addEventListener('click', e => {
  const card = e.target.closest('[data-card]');
  if (card) { openDrill(card.dataset.card); return; }
  if (e.target.closest('.drill-x') || e.target.classList.contains('drill-bg')) closeDrill();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { closeDrill(); return; }
  // 用 div 做的可点区块（「这一班交全了吗」）也得能用键盘打开
  const card = e.target && e.target.closest && e.target.closest('[data-card][role="button"]');
  if (card && (e.key === 'Enter' || e.key === ' ')) {
    e.preventDefault();
    openDrill(card.dataset.card);
  }
});

drillShell();
load();
