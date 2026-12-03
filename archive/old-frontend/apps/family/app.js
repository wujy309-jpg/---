/* 家属端。服务端只发这几块内容：
   今天怎么样 / 需要你知道的 / 今天的时间线 / 谁在照看 / 下次探视 / 待你确认。
   用药明细、其他床位、原始口述、审计流水——这个接口里没有这些字段。
   页面上没有编造的文案：没有记录的时候就写没有记录。 */
const { esc } = JB;
let V = null;
const fam = document.getElementById('fam');

async function load() {
  try {
    const s = await JB.session();
    document.title = `接班 · ${s.session.title}`;
    V = (await JB.view()).view;
    render();
  } catch (e) { JB.renderAuthError(e); return; }
  // 护理员交了班、换了班、确认了接班——她这边不用刷新页面就能看到
  JB.watch(async () => {
    try { V = (await JB.view()).view; render(); } catch (e) { }
  });
}

async function act(body) {
  try { V = (await JB.act(body)).view; render(); }
  catch (e) {
    if (e.status === 403) alert('这个操作没有权限：' + e.message);
    else alert(e.message || '出错了');
  }
}

async function resolvePending(i, accept) {
  await act({ action: 'family.resolve', index: i, accept: accept });
  if (accept) await act({ action: 'family.open', open: true });
}

function render() {
  const r = V.resident;
  const opts = V.options.map(o =>
    `<button class="${V.visit === o ? 'cur' : ''}" onclick="act({action:'family.change',raw:'改成${esc(o)}'})">${esc(o)}${V.visit === o ? ' · 现在' : ''}</button>`).join('');

  const pending = (V.pending || []).map(p => `
    <div class="fcard pendcard">
      <h4>她在等你一句话</h4>
      <p>她说：「${esc(p.text)}」<br><span class="mut">这和护理记录对不上，我们没有当成事实用。以你为准。</span></p>
      <div class="pbtns">
        <button onclick="resolvePending(${p.i}, true)">她说得对，改时间</button>
        <button class="ghost" onclick="resolvePending(${p.i}, false)">按记录，不用改</button>
      </div>
    </div>`).join('');

  fam.innerHTML = `
    <div class="hd">
      <h1>${esc(r.name)}</h1>
      <div class="hd-sub">${r.bed} 床 · ${r.age} 岁 · ${esc(V.date)}</div>
    </div>

    ${pending}

    <div class="fcard">
      <h4>今天怎么样</h4>
      ${V.today ? `<p>${esc(V.today)}</p>` : `<p class="mut">今天的护理记录还没写上来。</p>`}
    </div>

    ${V.watch
      ? `<div class="fcard warn"><h4>需要你知道的</h4><p>⚠ ${esc(V.watch)}</p></div>`
      : `<div class="fcard"><h4>需要你知道的</h4><p class="mut">${V.handoverAt ? '今天没有需要你特别留意的事。' : '今天还没有交班记录。'}</p></div>`}

    <div class="fcard">
      <h4>今天的时间线</h4>
      ${V.timeline.length
      ? `<div class="ftl">${V.timeline.map(x => `<div class="ftl-i"><span class="ftl-t">${esc(x.t)}</span><span class="ftl-x k-${esc(x.k)}">${esc(x.text)}</span></div>`).join('')}</div>`
      : `<p class="mut">今天还没有记录。</p>`}
    </div>

    <div class="fcard who-card">
      <h4>今天谁在照看</h4>
      <div class="who-row">
        <div class="avatar">李</div>
        <div>
          <div class="who-name">${esc(V.staff.name)}</div>
          <div class="who-meta">${esc(V.staff.shift)}</div>
          <div class="who-meta">接班的：${esc(V.staff.next)}</div>
        </div>
      </div>
      ${V.handoverAt ? `<div class="who-meta" style="margin-left:56px">交接单 ${esc(V.handoverAt)} 生成</div>` : ''}
    </div>

    <div class="fcard">
      <h4>下次探视</h4>
      <div class="visit"><span class="d"></span>${esc(V.visit)}</div>
      ${V.visitPending ? `<div class="pendingline">护理员改过一次，等你点一下确认</div>` : ''}
      <button class="edit" onclick="act({action:'family.open',open:true})">改一下 ▸</button>
    </div>

    ${V.readback ? `<div class="readback">${esc(V.readback)}${V.canUndo ? `<button class="undo" onclick="act({action:'family.undo'})">撤销这次修改</button>` : ''}</div>` : ''}

    <div class="foot-note">这里只写观察到什么、已经做了什么。<br>不显示用药明细，不做医疗判断。</div>

    ${V.sheetOpen ? `<div class="scrim" onclick="act({action:'family.open',open:false})"></div>
      <div class="sheetm"><h4>下次探视改到什么时候？</h4>
        <div class="opts">${opts}</div>
        <div class="opts" style="grid-template-columns:1fr">
          <button onclick="act({action:'family.change',raw:'没变，就是这个时间'})">没变，就按这个时间</button></div>
        <div class="row-in"><input id="faIn" placeholder="或直接说：改周五下午"
          onkeydown="if(event.key==='Enter'){const v=this.value;this.value='';act({action:'family.change',raw:v})}">
          <button class="btn" onclick="const i=document.getElementById('faIn');const v=i.value;i.value='';act({action:'family.change',raw:v})">发送</button></div>
      </div>` : ''}`;

  const rb = fam.querySelector('.readback');
  if (rb) rb.scrollIntoView({ block: 'nearest' });
}

load();
