/* 院长端：一页看板 + 名册维护。
   看板只回答一个问题——今天有什么没关掉；名册是全院唯一的事实来源。
   所有写操作都走 /api/admin/*，成功后重新读名册和看板，再把结果画回页面。 */
import { get, post } from "../lib/api.js";
import { esc, val } from "../lib/dom.js";
import { confirmBox, modal, toast } from "../lib/ui.js";
import { store } from "../lib/store.js";

const TABS = [
  { id: "board", label: "今日看板" },
  { id: "archive", label: "往期" },
  { id: "org", label: "名册" },
  { id: "residents", label: "老人档案" },
  { id: "staff", label: "员工" },
  { id: "family", label: "家属与设备" },
  { id: "audit", label: "审计" },
];

const ROLE_LABEL = { admin: "院长", nurse: "护理员", relief: "替班" };
const ROLE_PILL = { admin: "clay", nurse: "blue", relief: "amber" };

/* 未闭合事项的类别：和 state.open_risk() 的 kind 一一对应。 */
const KIND_LABEL = { risk: "九防", med: "用药", call: "呼叫", pending: "待核实", task: "遗留" };
const KIND_PILL = { risk: "red", med: "amber", call: "red", pending: "amber", task: "" };

/* 交接单条目的类别：anomaly / todo / advice / miss / fact / note。 */
const ITEM_LABEL = { anomaly: "观察", todo: "要跟", advice: "建议", miss: "缺一条", fact: "长期", note: "记录" };

/* audit.action 是英文的「实体.动作」，页面显示中文，搜索和排查仍能对上审计表。 */
const ACTION_LABEL = {
  "org.create": "初始化机构",
  "org.update": "修改机构资料",
  "floor.create": "新增楼层",
  "floor.delete": "删除楼层",
  "team.create": "新增班组",
  "team.delete": "删除班组",
  "bed.create": "新增床位",
  "bed.update": "修改床位",
  "bed.delete": "停用床位",
  "staff.create": "新增员工",
  "staff.update": "修改员工",
  "staff.delete": "停用员工",
  "resident.create": "新增老人档案",
  "resident.update": "修改老人档案",
  "resident.discharge": "办理转出",
  "family.invite": "生成家属邀请",
  "family.reissue": "重新生成邀请",
  "family.revoke": "解除家属绑定",
  "kiosk.paircode": "生成配对码",
  "kiosk.remove": "解除设备绑定",
};

const OUTBOX_LABEL = { queued: "待发", sent: "已送达", failed: "失败" };
const CHANNEL_LABEL = { console: "仅记录，不发出", webhook: "Webhook 网关" };
const OUTBOX_PILL = { queued: "amber", sent: "green", failed: "red" };

let root = null;
let alive = false;
let roster = null;
let rosterErr = "";
let viewErr = "";
let tab = "board";
let archiveDay = null;      // 正在翻的那一天（null = 往期列表）
let archiveQuery = "";      // 查账输入框里最后一次敲进去的话
let archiveHint = "";
let dirty = false;
let suppressStore = 0;
let loadedAt = null;
let dialogSeq = 0;
let offStore = null;
let listeners = [];
let modalOpen = false;      // 同一时间只允许一个弹层：双击卡片不会叠两层

/* ─────────────────────────── 挂载 ─────────────────────────── */

export function mount(el) {
  root = el;
  alive = true;
  loadedAt = null;
  roster = null;
  rosterErr = "";
  viewErr = "";
  dirty = false;

  const hash = String(location.hash || "").replace(/^#/, "");
  // 深链两种：#tab 和 #archive/2026-12-02（某一天的账可以直接收藏、转发）
  const parts = hash.split("/");
  tab = TABS.some((item) => item.id === parts[0]) ? parts[0] : "board";
  archiveDay = tab === "archive" && parts[1] ? decodeURIComponent(parts[1]) : null;
  archiveHint = "";

  bind();
  offStore = store.on(onStoreChange);

  root.innerHTML =
    '<div class="wrap a-wrap">' +
      '<div class="empty"><b>正在打开院长端…</b>读取名册和今日看板。</div>' +
    "</div>";

  reloadAll({ keepScroll: false });

  return function cleanup() {
    alive = false;
    if (offStore) { offStore(); offStore = null; }
    listeners.forEach((off) => { try { off(); } catch (exc) { /* noop */ } });
    listeners = [];
    root = null;
    roster = null;
  };
}

function bind() {
  const onClick = (ev) => {
    const tabEl = ev.target.closest("[data-tab]");
    if (tabEl && root.contains(tabEl)) {
      ev.preventDefault();
      switchTab(tabEl.dataset.tab);
      return;
    }
    const el = ev.target.closest("[data-act]");
    if (!el || !root.contains(el)) return;
    ev.preventDefault();
    handleAct(el.dataset.act, el);
  };
  const onSubmit = (ev) => {
    const form = ev.target.closest("form[data-form]");
    if (!form || !root.contains(form)) return;
    ev.preventDefault();
    submitInlineForm(form.dataset.form, form);
  };
  const onDirty = (ev) => {
    if (ev.target && /^(INPUT|SELECT|TEXTAREA)$/.test(ev.target.tagName)) dirty = true;
  };
  // 查账：一句话敲完按回车就查，和点「查」是同一件事。
  const onKey = (ev) => {
    if (ev.key !== "Enter") return;
    if (!ev.target || ev.target.id !== "dayIn") return;
    ev.preventDefault();
    lookupDay();
  };

  // 打印前把明细全部展开：纸上不该只有「有变化的是哪几位 2」这一行标题。
  const onBeforePrint = () => {
    if (!root) return;
    root.querySelectorAll("details").forEach((el) => { el.open = true; });
  };
  window.addEventListener("beforeprint", onBeforePrint);

  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("input", onDirty);
  root.addEventListener("change", onDirty);
  root.addEventListener("keydown", onKey);
  listeners.push(
    () => root.removeEventListener("click", onClick),
    () => root.removeEventListener("submit", onSubmit),
    () => root.removeEventListener("input", onDirty),
    () => root.removeEventListener("change", onDirty),
    () => root.removeEventListener("keydown", onKey),
    () => window.removeEventListener("beforeprint", onBeforePrint)
  );
}

function onStoreChange() {
  if (!alive || suppressStore > 0) return;
  if (tab !== "board" && tab !== "archive") return;
  if (store.isTyping() || dirty) return;
  if (document.querySelector(".modal-scrim")) return;
  paint({ keepScroll: true });
}

async function reloadAll(opts) {
  const o = opts || {};
  suppressStore += 1;
  const result = { rosterErr: "", viewErr: "" };
  try {
    const [gotRoster, gotView] = await Promise.allSettled([loadRoster(), loadView()]);
    if (gotRoster.status === "rejected") result.rosterErr = rosterErr;
    if (gotView.status === "rejected") result.viewErr = viewErr;
  } finally {
    suppressStore -= 1;
  }
  if (!alive) return result;
  dirty = false;
  paint({ keepScroll: o.keepScroll !== false });
  return result;
}

async function loadRoster() {
  try {
    const data = await get("/api/admin/roster");
    roster = data.roster || {};
    rosterErr = "";
    loadedAt = new Date();
  } catch (exc) {
    rosterErr = exc && exc.message ? exc.message : "名册没读出来";
    throw exc;
  }
}

async function loadView() {
  try {
    await store.loadView();
    viewErr = "";
  } catch (exc) {
    viewErr = exc && exc.message ? exc.message : "看板没读出来";
    throw exc;
  }
}

async function afterWrite(message) {
  if (message) toast(message, "ok");
  const result = await reloadAll({ keepScroll: true });
  if (result.rosterErr) toast("名册刷新失败：" + result.rosterErr, "err");
  if (result.viewErr) toast("看板刷新失败：" + result.viewErr, "err");
}

async function switchTab(id) {
  if (!TABS.some((item) => item.id === id) || id === tab) return;
  if (dirty) {
    const ok = await confirmBox(
      "切走会丢掉未保存的输入？",
      "当前页签里有还没提交的内容。切到别的页签会丢掉它们。",
      { okLabel: "切走", danger: false }
    );
    if (!ok) return;
  }
  tab = id;
  dirty = false;
  if (id !== "archive") {
    archiveDay = null;
    archiveHint = "";
  }
  // pushState 而不是 replace：按浏览器后退能回到上一个页签，而不是直接离开院长端。
  try { history.pushState(null, "", "/admin#" + id); } catch (exc) { /* noop */ }
  paint({ keepScroll: false });
}

/* ─────────────────────────── 骨架 ─────────────────────────── */

/* 明细是 <details>，整块重绘会把展开状态清掉。重绘前后各记一次，
   院长点开「有变化的是哪几位」看一半，来一条新记录不会把它合上。 */
function openDetailKeys() {
  const keep = [];
  if (!root) return keep;
  root.querySelectorAll("details[data-dk]").forEach((el) => {
    if (el.open) keep.push(el.getAttribute("data-dk"));
  });
  return keep;
}

function restoreDetailKeys(keys) {
  if (!root || !keys || !keys.length) return;
  const want = new Set(keys);
  root.querySelectorAll("details[data-dk]").forEach((el) => {
    if (want.has(el.getAttribute("data-dk"))) el.open = true;
  });
}

function paint(opts) {
  if (!root || !alive) return;
  const o = opts || {};
  const y = window.scrollY || 0;
  const opened = openDetailKeys();
  root.innerHTML =
    '<div class="wrap a-wrap">' +
      pageHead() +
      tabsHtml() +
      banners() +
      panelHtml() +
    "</div>";
  restoreDetailKeys(opened);
  if (o.keepScroll) {
    window.scrollTo(0, y);
    requestAnimationFrame(() => { if (alive) window.scrollTo(0, y); });
  } else {
    window.scrollTo(0, 0);
  }
}

function pageHead() {
  const info = headInfo();
  const sync = loadedAt
    ? "同步于 " + clockText(loadedAt)
    : (roster || store.view ? "正在同步…" : "—");
  return (
    '<div class="page-head a-head">' +
      "<div>" +
        "<h1>" + esc(info.title) + "</h1>" +
        '<div class="sub">' + esc(info.sub) + "</div>" +
      "</div>" +
      '<div class="right a-head-right">' +
        '<span class="a-sync">' + esc(sync) + "</span>" +
        '<button class="btn ghost sm" type="button" data-act="refresh">刷新</button>' +
      "</div>" +
    "</div>"
  );
}

function headInfo() {
  const org = (roster && roster.org) || store.org || {};
  const orgName = org.short_name || org.shortName || org.name || "";
  const v = store.view;
  if (tab === "board") {
    return {
      title: "今日看板",
      sub: [v && v.date, orgName, "数字实时算，口径写在页脚"].filter(Boolean).join(" · "),
    };
  }
  if (tab === "archive") {
    return {
      title: archiveDay ? "某一天的账" : "往期",
      sub: archiveDay
        ? "翻出来的这一份是当时那天的记录，不是按现在的数据重算的结论。"
        : "每天交接确认后自动存一份；今天这份还在长，换天才定稿。查过去的账，按日期翻。",
    };
  }
  if (tab === "org") {
    return { title: "名册", sub: "机构、楼层、班组、床位是全院唯一的事实来源；交接单上的「3 床」指的就是这里的床位号。" };
  }
  if (tab === "residents") {
    return { title: "老人档案", sub: "在院老人的档案决定谁进入交接、家属端能看到谁。转出后档案保留，但不再出现在这里。" };
  }
  if (tab === "staff") {
    return { title: "员工", sub: "账号和角色。院长管名册，护理员交班，替班接班确认——权限由角色决定，不在这里勾。" };
  }
  if (tab === "family") {
    return { title: "家属与设备", sub: "家属凭邀请码免注册进入；床边设备绑的是床位，一台设备只绑一张床。" };
  }
  return { title: "审计与发件箱", sub: "每一次名册写操作都有记录；每一条家属通知的投递结果都留在发件箱里。" };
}

function tabsHtml() {
  return (
    '<div class="tabs a-tabs" role="tablist">' +
      TABS.map((item) => (
        '<button type="button" role="tab" data-tab="' + item.id + '"' +
          ' data-on="' + (tab === item.id ? "1" : "0") + '"' +
          ' aria-selected="' + (tab === item.id ? "true" : "false") + '">' +
          esc(item.label) +
        "</button>"
      )).join("") +
    "</div>"
  );
}

function banners() {
  const out = [];
  if (rosterErr && roster) {
    out.push(
      '<div class="errline a-banner">名册刷新失败：' + esc(rosterErr) +
      "（下面还是上一次读到的数据，改之前先确认）</div>"
    );
  }
  if (tab === "board" && viewErr && store.view) {
    out.push('<div class="errline a-banner">看板刷新失败：' + esc(viewErr) + "（下面还是上一次读到的数据）</div>");
  }
  return out.join("");
}

function panelHtml() {
  switch (tab) {
    case "archive": return archivePanel();
    case "archive": return archivePanel();
    case "org": return rosterPanel();
    case "residents": return residentsPanel();
    case "staff": return staffPanel();
    case "family": return familyPanel();
    case "audit": return auditPanel();
    default: return boardPanel();
  }
}

/* ─────────────────────────── 今日看板 ─────────────────────────── */

function boardPanel() {
  if (!store.view) {
    if (viewErr) return errorCard("看板没读出来：" + viewErr, "看板数据来自服务端视图。点刷新重试；如果一直失败，先检查登录是否过期。");
    return loadingCard("正在读今日看板…");
  }
  const v = store.view;
  const st = v.stats || {};
  const ward = v.ward || {};
  const open = v.open || [];
  const closed = v.closed || [];
  const urgent = v.urgent || {};
  const shifts = v.shifts || [];
  const sheets = v.handovers || [];
  const beds = st.beds == null ? null : num(st.beds);
  const confirmed = !!st.confirmed;

  return (
    '<div class="a-board">' +
      printHead("今日看板 · " + (v.date || "")) +
      '<div class="a-toolbar">' +
        '<span class="a-hint">数字都能点：在院看名册、交接项看明细、未闭合看是哪几件、确认看回执。' +
          "账在「往期」里按日期翻，也能打印。</span>" +
      "</div>" +
      urgentLine(urgent) +

      '<div class="a-nums">' +
        numCard(num(st.residents), "在院",
          beds == null ? "名册还没设床位" : "全院 " + beds + " 床", "", false, "goto-org", "看名册 ›") +
        numCard(num(st.count), "今日交接项",
          oralSub(st, sheets.length), "", false, "jump-sheets", "看明细 ›") +
        numCard(open.length, "未闭合",
          open.length ? "点开看是哪几件" : "已全部关闭", open.length ? "bad" : "ok",
          false, open.length ? "jump-open" : "", open.length ? "看是哪几件 ›" : "") +
        numCard(
          confirmed ? "已确认" : "待确认",
          "交接确认",
          confirmed ? confirmSub(v.confirm, "") : "接班的人签字",
          confirmed ? "ok" : "warn",
          !confirmed,
          confirmed ? "confirm-receipt" : "",
          confirmed ? "看回执 ›" : ""
        ) +
      "</div>" +

      // 院长最先要回答的是「现在有没有事没处理」，所以未闭合紧跟数字卡。
      // 一条都没有时整块不画：数字卡上「0 · 已全部关闭」已经说完了。
      (open.length
        ? '<section class="card pad a-block" id="block-open">' +
            '<h3>未闭合<span class="sub">' + open.length + " 项 · 处理完并关掉才消失</span></h3>" +
            '<div class="a-open-list">' + open.map(openRow).join("") + "</div>" +
          "</section>"
        : '<span id="block-open"></span>') +

      coveragePanel(v.coverage) +

      '<section class="card pad a-block" id="block-sheets">' +
        '<h3>今日交接了什么<span class="sub">' + sheets.length + " 张单 · " + num(st.count) + " 项</span></h3>" +
        (sheets.length
          ? '<div class="a-sheets">' + sheets.map(sheetRow).join("") + "</div>"
          : '<div class="a-zero">今天还没有生成交接单。<span>护理员在「交班」页说完一段话，这里就会出现她交代了什么、缺了什么。</span></div>') +
        revisionsSection(v.revisions, "今天改过的条目") +
      "</section>" +

      '<div class="a-cols">' +
        '<section class="card pad">' +
          '<h3>班次链<span class="sub">点开看这一班谁动过手</span></h3>' +
          '<div class="a-shifts">' +
            (shifts.length ? shifts.map(shiftRow).join("") : '<div class="a-zero">还没有班次信息。</div>') +
          "</div>" +
        "</section>" +
        '<section class="card pad">' +
          '<h3>本班<span class="sub">今日 · 每格都能点开看是谁</span></h3>' +
          '<div class="a-mini">' +
            miniCell(num(ward.changed), "有变化的人", "交接单里记了观察或待跟的人数") +
            miniCell(num(ward.pending), "待核实", "家属更正、待确认的事项数") +
            miniCell(num(ward.records), "护理记录", "护理员随手记的条数") +
          "</div>" +
          detailBlock("有变化的是哪几位", "这一班还没有人报变化。", (v.changedList || []).map(
            (r) => byText(r.name, null) + " · " + esc(bedLabel(r.bed))), "changed") +
          detailBlock("待核实的是哪几条", "没有待核实的事。", (v.pendingList || []).map(
            (p) => esc((p.bed ? p.bed + " 床 · " : "") + (p.conflict || "") +
                       (p.at ? " · " + when(p.at) : "") + (p.status ? " · " + p.status : ""))),
            "pending") +
          detailBlock(careTitle(v), "今天还没有护理记录。", (v.careList || []).map(
            (e) => esc((e.bed ? e.bed + " 床 · " : "") + (e.text || "") + (e.t ? " · " + e.t : ""))),
            "care") +
        "</section>" +
      "</div>" +

      closedSection(closed, "今天关掉的事") +

      '<details class="a-detail a-footnote">' +
        "<summary>口径</summary>" +
        '<p class="a-caliber">' +
          "在院 = 名册里已分床的在院老人（交接和床边都按床位走）；" +
          "交接项 = 今天口述的条目数（长期事实不计入，另标）；" +
          "未闭合 = 还没被当班关掉的事项，不是今天的全部记录；" +
          "确认 = 接班的人签过字，显示谁、几点。" +
          (beds == null ? "" : "全院在用床位 " + beds + " 张。") +
        "</p>" +
      "</details>" +
    "</div>"
  );
}

/* 交接项卡的副标题：口述条目 + 长期事实分开说，别让「4 项」里混着档案里的话。 */
function oralSub(st, sheetCount) {
  const bits = [sheetCount + " 张交接单"];
  const facts = num(st.facts, 0);
  if (facts > 0) bits.push("另有 " + facts + " 条长期事实");
  return bits.join(" · ");
}

/* 回执卡上只放短句：卡片只有 1/4 屏宽，长句会折三行。细节在弹层里说。 */
function confirmSub(c, fallback) {
  if (!c || !c.by) return fallback || "接班的人签字";
  const who = [c.by, c.byId, c.at].filter(Boolean).join(" ");
  const diff = num(c.addedAfter, 0);
  const fresh = num(c.newBeds, 0);
  const marks = [];
  if (diff > 0) marks.push("补 " + diff + " 条");
  else if (diff < 0) marks.push("删 " + (-diff) + " 条");
  if (fresh > 0) marks.push("新交 " + fresh + " 位");
  return marks.length ? who + " · " + marks.join(" · ") : who;
}

/* 回执：签字那一刻她看到了几张单、几条，现在账上是几条。
   差额只算她看过的那几张单；确认之后又交的下一位，另起一行说。 */
async function showReceipt() {
  const v = store.view || {};
  const c = v.confirm || {};
  if (!c.by) return undefined;
  const beds = (c.seenBeds || []).map((b) => b + " 床").join("、");
  const diff = num(c.addedAfter, 0);
  const fresh = num(c.newBeds, 0);
  const diffLine = diff > 0
    ? '<p class="a-warn">确认之后又补了 ' + diff + " 条：这几条补进的是她签字看过的那几张单，" +
      "不在她签字时看到的那一份里。"
    : diff < 0
      ? '<p class="a-warn">确认之后删掉了 ' + (-diff) + " 条：她签字时看到的是 " +
        num(c.seenItems) + " 条，现在少了几条。</p>"
      : "";
  const freshLine = fresh > 0
    ? '<p class="a-caliber">确认之后又交了 ' + fresh + " 位：那是新的单，不算进她签字看过的那几张。"
    : "";
  const body =
    '<table class="tbl a-dense"><tbody>' +
      "<tr><th>谁签的</th><td>" + byText(c.by, c.byId) + "</td></tr>" +
      "<tr><th>什么时候</th><td>" + esc(c.at || "—") + "</td></tr>" +
      "<tr><th>看到的单</th><td>" + (beds || "—") + "</td></tr>" +
      "<tr><th>看到几条</th><td>" + num(c.seenItems) + " 条</td></tr>" +
      "<tr><th>这几张单现在</th><td>" + num(num(c.seenItems) + diff) + " 条</td></tr>" +
      "<tr><th>全科账上</th><td>" + num(c.count) + " 条" +
        (fresh > 0 ? "（含之后新交的 " + fresh + " 位）" : "") + "</td></tr>" +
    "</tbody></table>" +
    diffLine + freshLine +
    '<p class="a-caliber">回执证明的是「她签字时看到了这份」，不是「这份后来没变」。' +
    "变了就写在差额里，不替任何人圆。</p>";
  await guardModal(() => modal({
    title: "交接确认回执",
    sub: "确认由接班的人做，交班的人不能替对方签字",
    body,
    wide: false,
    actions: [{ label: "知道了", primary: true }],
  }));
  return undefined;
}

/* 改过的条目：谁改的、改前是什么。以前只在审计里，院长看到的永远是改完的样子。
   没人改过时整块不出现。 */
function revisionsSection(rows, title) {
  const list = rows || [];
  if (!list.length) return "";
  return (
    '<div class="a-sub-block">' +
      "<h4>" + esc(title || "改过的条目") + '<span class="sub">' + list.length + " 处 · 改前是什么也在</span></h4>" +
      '<div class="table-wrap"><table class="tbl a-dense">' +
        "<thead><tr><th>时间</th><th>谁</th><th>改前</th><th>改后</th></tr></thead><tbody>" +
        list.map((r) => (
          "<tr>" +
            '<td class="num">' + esc(when(r.at) || r.t || "—") + "</td>" +
            "<td>" + byText(r.who, r.byId) + "</td>" +
            "<td>" + esc(r.before || "—") + "</td>" +
            "<td>" + esc(r.after || "—") + "</td>" +
          "</tr>"
        )).join("") +
      "</tbody></table></div>" +
    "</div>"
  );
}

/* 紧急条：院长唯一需要「立刻」知道的三件事。没有就一行也不占。 */
function urgentLine(u) {
  const urgent = u || {};
  const bits = [];
  if (urgent.call) bits.push(urgent.call + " 个呼叫没人接");
  if (urgent.med) bits.push(urgent.med + " 个用药问题没确认");
  if (urgent.risk) bits.push(urgent.risk + " 件九防风险还没关");
  if (!bits.length) return "";
  return '<div class="a-urgent">⚠ ' + esc(bits.join(" · ")) +
    "——都在下面「未闭合」里；关掉时必须写一句怎么处理的。</div>";
}

/* 这一班交全了吗：具名交接 / 只被一句「都正常」带过 / 一次都没提到。
   三种互斥、相加等于在院人数。没提到的那几位不替护理员保证正常。 */
function coveragePanel(c) {
  if (!c || !c.total) return "";
  const pct = (n) => ((n / c.total) * 100).toFixed(1);
  const beds = (list) => (list && list.length ? "（" + list.map((b) => b + " 床").join("、") + "）" : "");
  const covered = c.total - c.unmentioned;
  return (
    '<section class="card pad a-block">' +
      "<h3>这一班交全了吗<span class=\"sub\">" + covered + " / " + c.total + " 位有结论</span></h3>" +
      '<div class="a-cov-bar" role="img" aria-label="交接覆盖分布">' +
        (c.named ? '<i class="named" style="width:' + pct(c.named) + '%"></i>' : "") +
        (c.blanket ? '<i class="blanket" style="width:' + pct(c.blanket) + '%"></i>' : "") +
        (c.unmentioned ? '<i class="miss" style="width:' + pct(c.unmentioned) + '%"></i>' : "") +
      "</div>" +
      '<div class="a-cov-line">' +
        '<span><i class="a-dot named"></i><b>' + c.named + "</b> 位具名交接" + esc(beds(c.namedBeds)) + "</span>" +
        '<span><i class="a-dot blanket"></i><b>' + c.blanket + "</b> 位只被一句「都正常」带过" + esc(beds(c.blanketBeds)) + "</span>" +
        (c.unmentioned
          ? '<span class="bad"><i class="a-dot miss"></i><b>' + c.unmentioned + "</b> 位一次都没提到" + esc(beds(c.unmentionedBeds)) + "</span>"
          : '<span class="ok"><i class="a-dot named"></i>每一位都有结论</span>') +
        (c.gone ? '<span class="muted">另有 ' + c.gone + " 位已不在名册（有交接单）" + esc(beds(c.goneBeds)) + "</span>" : "") +
      "</div>" +
      '<p class="a-caliber">「都正常」是一句话，「有一张单」才是一次交接。' +
        "没提到的那几位不替护理员保证正常。" +
        (c.todoMissing ? "另有交接单缺「要你跟什么」，接班的人看不到这一条。" : "") +
      "</p>" +
    "</section>"
  );
}

/* 已经关掉的事：院长要看的不是「关了」，是「怎么关的、谁关的」。
   没有被关过的事时整块不出现——空块只会把看板撑长。 */
function closedSection(closed, title) {
  const rows = closed || [];
  if (!rows.length) return "";
  return (
    '<section class="card pad a-block">' +
      "<h3>" + esc(title || "关掉的事") + '<span class="sub">' + rows.length + " 项 · 谁、怎么处理的都留着</span></h3>" +
      '<div class="table-wrap"><table class="tbl a-dense">' +
        "<thead><tr><th>事项</th><th>类别</th><th>怎么处理的</th><th>谁 · 什么时候</th></tr></thead><tbody>" +
        rows.map((o) => (
          "<tr>" +
            "<td>" + esc(o.text || "") + "</td>" +
            '<td class="muted">' + esc(KIND_LABEL[o.kind] || "遗留") + "</td>" +
            "<td>" + esc(o.resolution || "—") + "</td>" +
            "<td>" + byText(o.by, o.byId) + " " + esc(o.atLabel || when(o.at)) + "</td>" +
          "</tr>"
        )).join("") +
      "</tbody></table></div>" +
    "</section>"
  );
}

/* 护理记录标题带上「最近 N 条 / 共 M 条」：卡片上的数字是总数，
   明细只有最近 60 条——不写清楚，就是「卡片 80、点开 60」。 */
function careTitle(v) {
  const total = num((v && v.careTotal) || 0, 0);
  const shown = num((v && v.careShown) || 0, 0);
  if (!total || shown >= total) return "护理记录记了什么";
  return "护理记录记了什么（最近 " + shown + " 条，共 " + total + " 条）";
}

/* 数字背后的行。用原生 details：不点不占地方，点开就是那几位。
   data-dk 是它的稳定名字，整块重绘时按这个名字恢复展开状态。 */
function detailBlock(title, empty, rows, dk) {
  const list = rows || [];
  return (
    '<details class="a-detail" data-dk="' + esc(dk || title) + '">' +
      "<summary>" + esc(title) + ' <span>' + list.length + "</span></summary>" +
      (list.length
        ? '<ul class="a-detail-list">' + list.map((r) => "<li>" + r + "</li>").join("") + "</ul>"
        : '<div class="a-zero">' + esc(empty) + "</div>") +
    "</details>"
  );
}

/* 一次只开一个弹层：双击卡片 / 连点两下按钮不会叠出两个。 */
async function guardModal(fn) {
  if (modalOpen) return undefined;
  modalOpen = true;
  try {
    return await fn();
  } finally {
    modalOpen = false;
  }
}

function numCard(value, label, sub, tone, small, act, more) {
  const inner =
    '<div class="a-num-v' + (small ? " a-text" : "") + '">' + esc(value) + "</div>" +
    '<div class="a-num-l">' + esc(label) + (sub ? "<span>" + esc(sub) + "</span>" : "") + "</div>";
  if (!act) return '<div class="a-num' + (tone ? " " + tone : "") + '">' + inner + "</div>";
  // 能点的数字：卡片本身就是入口（在院→名册、交接项→明细、未闭合→列表、确认→回执）。
  return (
    '<button type="button" class="a-num a-num-btn' + (tone ? " " + tone : "") + '"' +
      ' data-act="' + esc(act) + '">' +
      inner +
      '<span class="a-num-more">' + esc(more || "打开 ›") + "</span>" +
    "</button>"
  );
}

function miniCell(value, label, hint) {
  return (
    '<div class="a-mini-item" title="' + esc(hint) + '">' +
      "<b>" + esc(value) + "</b><span>" + esc(label) + "</span>" +
    "</div>"
  );
}

function shiftRow(s, i) {
  return (
    '<button type="button" class="a-shift a-shift-btn" data-act="shift-members" data-i="' + num(i, 0) + '"' +
      ' title="看这一班系统看见谁动过手">' +
      '<span class="a-shift-l">' +
        "<b>" + esc(s.name || "班次") + "</b>" +
        "<span>" + [s.who, s.range].filter(Boolean).map(esc).join(" · ") + "</span>" +
      "</span>" +
      '<span class="a-shift-r">' +
        pill(s.state || "—", shiftTone(s.state)) +
        (s.at ? '<span class="a-shift-t">' + esc(s.at) + "</span>" : "") +
        '<span class="a-shift-more">看这一班 ›</span>' +
      "</span>" +
    "</button>"
  );
}

/* 点班次行：这一班（按班次时间窗）系统看见谁动过手。不写「在岗几人」。 */
async function showShiftMembers(i) {
  const v = store.view || {};
  const shifts = v.shifts || [];
  const s = shifts[i];
  if (!s) return undefined;
  const rows = s.members || [];
  const body = rows.length
    ? '<div class="table-wrap"><table class="tbl a-dense">' +
        "<thead><tr><th>谁</th><th>这一班做了什么</th><th>最后动作</th></tr></thead><tbody>" +
        rows.map((m) => (
          "<tr>" +
            "<td>" + byText(m.name, m.id) + "</td>" +
            "<td>" + (m.acts && m.acts.length
              ? m.acts.map((a) => esc(a)).join("<br>")
              : '<span class="muted">没有动作记录</span>') + "</td>" +
            '<td class="num">' + esc(when(m.last) || "—") + "</td>" +
          "</tr>"
        )).join("") +
        "</tbody></table></div>" +
        '<p class="a-caliber">系统看不见「人到没到岗」，只看得见谁交的班、谁签的字、谁补录过、谁关掉了哪件事。' +
        "没有账号的人不会出现在这里——不是她不干活，是系统真的没看见。</p>"
    : '<div class="a-zero">这一班里，系统没有看到任何动作记录。</div>';
  await guardModal(() => modal({
    title: s.name + " · " + (s.range || ""),
    sub: s.state + (s.at ? " · " + s.at : "") + " · 系统看见 " + rows.length + " 位动过手",
    body,
    wide: true,
    actions: [{ label: "知道了", primary: true }],
  }));
  return undefined;
}

function shiftTone(state) {
  const s = String(state || "");
  if (s === "已确认" || s === "已交接") return "green";
  if (s.indexOf("待确认") >= 0 || s.indexOf("交接中") >= 0) return "amber";
  return "";
}

function openRow(o) {
  const kind = KIND_LABEL[o.kind] ? o.kind : "task";
  const meta = [o.reason, o.shift ? "由" + o.shift + "记录" : "", o.last ? "最近 " + o.last : ""]
    .filter(Boolean).map(esc).join(" · ");
  return (
    '<div class="a-open-row">' +
      pill(KIND_LABEL[kind], KIND_PILL[kind] || "") +
      '<div class="a-open-main">' +
        '<div class="a-open-text">' + esc(o.text || "") + "</div>" +
        '<div class="a-open-meta">' + meta + "</div>" +
      "</div>" +
      '<span class="a-open-src">' + (o.pin ? "床边规则" : "交班遗留") + "</span>" +
    "</div>"
  );
}

function sheetRow(x) {
  const items = x.items || [];
  const oral = x.oral == null ? items.filter((i) => i.k !== "fact").length : num(x.oral);
  const facts = items.length - oral;
  return (
    '<div class="a-sheet">' +
      '<div class="a-sheet-h">' +
        "<b>" + esc(x.bedLabel || bedLabel(x.bed)) + "</b>" +
        '<span class="a-sheet-time">' + [x.by ? byText(x.by, x.byId) : "", esc(x.at || "")].filter(Boolean).join(" · ") + "</span>" +
        '<span class="pill">' + oral + " 项" + (facts > 0 ? " · 事实 " + facts : "") + "</span>" +
      "</div>" +
      '<div class="a-chips">' + items.map(itemChip).join("") + "</div>" +
      (x.missing ? '<div class="a-warn">有一条「要你跟什么」没交代，接班的人看不到。</div>' : "") +
    "</div>"
  );
}

function itemChip(item) {
  const kind = item.k || "anomaly";
  const tone = kind === "miss" ? "miss" : (kind === "advice" ? "advice" : (kind === "fact" ? "fact" : ""));
  // 补录的条目带出处：谁补的、几点补的。交班时说的和事后补的可信度不一样，
  // 账上必须分得出来，否则接班的人以为这是签字时看到的那份。
  const by = item.src === "补录" && item.by
    ? '<i class="a-chip-by">补录 ' + esc([item.by, item.byId, item.at].filter(Boolean).join(" ")) + "</i>"
    : "";
  return (
    '<span class="a-chip' + (tone ? " " + tone : "") + '">' +
      (ITEM_LABEL[kind] ? '<i class="a-chip-k">' + esc(ITEM_LABEL[kind]) + "</i>" : "") +
      esc(item.t || "") + by +
    "</span>"
  );
}

/* 打印抬头：纸上要有机构、日期、打印时间，正式交材料才像个东西。 */
function printHead(subtitle) {
  const org = ((roster && roster.org) || store.org || {});
  const name = org.short_name || org.shortName || org.name || "接班";
  return (
    '<div class="a-print-head a-print-only">' +
      "<b>" + esc(name) + "</b>" +
      "<span>" + esc(subtitle) + "</span>" +
      "<span>打印时间 " + esc(clockText(new Date())) + "</span>" +
    "</div>"
  );
}

/* ─────────────────────────── 往期：按日期翻账 ───────────────────────────

   每天交接确认后自动存一份，今天这份还在长，换天才定稿。
   翻出来的那一份是当时那天的记录，不是按现在的数据重算的结论。 */

function archivePanel() {
  if (!store.view) {
    if (viewErr) return errorCard("往期没读出来：" + viewErr, "存档跟着服务端视图走。点刷新重试。");
    return loadingCard("正在读往期…");
  }
  if (archiveDay) return archiveDayPanel(archiveDay);

  const v = store.view;
  const days = v.archive || [];
  const todayKey = v.todayKey || "";

  return (
    '<section class="section">' +
      '<div class="a-lookup">' +
        '<label for="dayIn">查哪一天</label>' +
        '<input id="dayIn" placeholder="12 月 12 日 / 12/12 / 上周三 / 昨天" autocomplete="off"' +
          ' value="' + esc(archiveQuery) + '">' +
        '<button type="button" class="btn sm" data-act="archive-lookup">查</button>' +
        (archiveHint ? '<span class="a-lookup-hint bad">' + esc(archiveHint) + "</span>" : "") +
      "</div>" +
      '<p class="a-caliber">它只做一件事：听懂你要哪一天，然后把那天的账打开。它不回答问题、不总结、' +
        "不比较——所以它说不出记录里没有的东西。认不出来就说没听明白，不会猜成「最近一天」。</p>" +
    "</section>" +

    '<section class="section">' +
      '<div class="a-toolbar"><h2>往期存档</h2>' +
        '<span class="a-hint">' + days.length + " 天 · 存的是那天原样的账，不存汇总</span></div>" +
      (days.length
        ? archiveTable(days, todayKey)
        : emptyBox("还没有存档", "每天交接确认后会自动存一份。出问题时按日期翻回来，看到的是当时的记录。", "")) +
    "</section>"
  );
}

function archiveTable(days, todayKey) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>日期</th><th>交班人</th><th>交接项</th><th>未闭合</th><th>交接确认</th><th></th></tr></thead>" +
        "<tbody>" +
          days.map((d) => {
            const st = d.stats || {};
            const sheets = d.handovers || [];
            const last = sheets.length ? sheets[sheets.length - 1] : null;
            const isToday = d.dateKey === todayKey;
            return (
              "<tr>" +
                "<td>" + esc(d.date || d.dateKey) +
                  (isToday
                    ? ' <span class="a-pid">还在长</span>'
                    : ' <span class="muted">已定稿</span>') +
                "</td>" +
                "<td>" + (last && last.by
                  ? byText(last.by, last.byId) + " " + esc(d.clock || "")
                  : '<span class="muted">没有交接单</span>') + "</td>" +
                "<td>" + num(st.count) + " 项</td>" +
                "<td>" + num(st.open) + " 项</td>" +
                "<td>" + (st.confirmed
                  ? byText(st.confirmedBy, st.confirmedById) + " " + esc(st.confirmedAt || "")
                  : '<span class="muted">当时还没人确认</span>') + "</td>" +
                '<td><button type="button" class="btn sm" data-act="archive-open" data-day="' +
                  esc(d.dateKey) + '">打开这天的账</button></td>' +
              "</tr>"
            );
          }).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

function archiveDayPanel(dayKey) {
  const v = store.view || {};
  const d = (v.archive || []).find((x) => x.dateKey === dayKey);
  if (!d) {
    return (
      '<section class="section">' +
        '<div class="a-toolbar"><button type="button" class="btn sm ghost" data-act="archive-back">← 回往期</button></div>' +
        emptyBox("找不到这天的存档", "换一天，或者在往期列表里看有哪些天。", "") +
      "</section>"
    );
  }
  const st = d.stats || {};
  const shifts = d.shifts || [];
  const sheets = d.handovers || [];
  const open = d.open || [];
  const closed = d.closed || [];
  const frozenNote = d.frozen
    ? "这天已经过去，这一份不会再被改动——翻回来看到的是当时那天的记录。"
    : "这一天还没结束，所以它跟着记录走：补一条、关一件事，这一份就会变。换天之后才真正定稿。";

  return (
    '<div class="a-toolbar">' +
      '<button type="button" class="btn sm ghost" data-act="archive-back">← 回往期</button>' +
      '<span class="a-hint">' + esc(d.date || dayKey) + " · 最后一次刷新 " + esc(d.clock || "—") + "</span>" +
      '<div class="a-toolbar-right">' +
        '<button type="button" class="btn sm" data-act="print-day">打印 / 存 PDF</button>' +
      "</div>" +
    "</div>" +

    printHead("交接班账本 · " + (d.date || dayKey)) +

    urgentLine(d.urgent) +

    '<section class="card pad a-block">' +
      '<p class="a-caliber">' + esc(frozenNote) + "</p>" +
      '<div class="a-nums">' +
        numCard(num(st.count), "交接项", sheets.length + " 张交接单", "") +
        numCard(num(st.open), "当时没关掉", open.length ? "翻回来才看得到当时的样子" : "当时已全部关闭", open.length ? "bad" : "ok") +
        numCard(num(st.residents), "在院", "那天的名册人数", "") +
        numCard(st.confirmed ? "已确认" : "未确认", "交接确认",
          st.confirmed ? confirmSub(d.confirm, [st.confirmedBy, st.confirmedById, st.confirmedAt].filter(Boolean).join(" ")) : "当时还没人签",
          st.confirmed ? "ok" : "warn", !st.confirmed) +
      "</div>" +
    "</section>" +

    coveragePanel(d.coverage) +

    '<section class="card pad a-block">' +
      '<h3>那天的班次链<span class="sub">点开看这一班谁动过手</span></h3>' +
      '<div class="a-shifts">' +
        (shifts.length ? shifts.map(shiftRow).join("") : '<div class="a-zero">这天没有班次信息。</div>') +
      "</div>" +
    "</section>" +

    '<section class="card pad a-block">' +
      '<h3>那天的交接单<span class="sub">' + sheets.length + " 张</span></h3>" +
      (sheets.length
        ? '<div class="a-sheets">' + sheets.map(sheetRow).join("") + "</div>"
        : '<div class="a-zero">这天还没有生成交接单。</div>') +
      revisionsSection(d.revisions, "那天改过的条目") +
    "</section>" +

    '<section class="card pad a-block">' +
      '<h3>那天没关掉的事<span class="sub">' + open.length + " 项</span></h3>" +
      (open.length
        ? '<div class="a-open-list">' + open.map(openRow).join("") + "</div>"
        : '<div class="a-zero">那天没有没关掉的事。</div>') +
    "</section>" +

    closedSection(closed, "那天关掉的事") +

    '<p class="a-caliber a-print-only">' +
      "本页含：" + num(st.count) + " 条交接项 · " + open.length + " 条未闭合 · " +
      closed.length + " 条已关闭。" +
      "存的是当天原样的账，不是事后重算的结论。" +
    "</p>"
  );
}

/* 查账：说一句哪一天，把那天的账打开。
   规则在服务端（state.parse_day），这里只负责把话递过去、把结果说出来：
   认不出来就说没听明白，认出来但那天没存档就列出确实有哪几天——都不猜。 */
async function lookupDay() {
  const input = document.getElementById("dayIn");
  const text = input ? input.value : "";
  archiveQuery = text;
  if (!text.trim()) {
    archiveHint = "我没听明白是哪一天。可以试：12/12、12 月 12 日、上周三、昨天。";
    paint({ keepScroll: true });
    return;
  }
  let got;
  try {
    got = await get("/api/admin/day?q=" + encodeURIComponent(text));
  } catch (exc) {
    archiveHint = "查不了：" + (exc && exc.message ? exc.message : "请求失败");
    paint({ keepScroll: true });
    return;
  }
  const days = got.days || [];
  if (!got.dateKey) {
    archiveHint = "我没听明白是哪一天。可以试：12/12、12 月 12 日、上周三、昨天。";
  } else if (!got.found) {
    archiveHint = days.length
      ? "那天没有存档（" + got.dateKey + "）。现在有 " + days.length + " 天：" + days.join("、")
      : "还没有任何存档。每天交接确认后会自动存一份。";
  } else {
    archiveDay = got.dateKey;
    archiveHint = "";
    try {
      history.pushState(null, "", "/admin#archive/" + encodeURIComponent(got.dateKey));
    } catch (exc) { /* noop */ }
    paint({ keepScroll: false });
    return;
  }
  paint({ keepScroll: true });
}

/* ─────────────────────────── 名册 ─────────────────────────── */

function rosterPanel() {
  if (!roster) return rosterUnavailable();
  const counts = roster.counts || {};
  const beds = roster.beds || [];
  const occupied = beds.filter((b) => b.resident_id).length;

  return (
    countsStrip(counts) +
    orgSection() +
    '<div class="a-pair">' + floorCard() + teamCard() + "</div>" +
    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>床位</h2>" +
        '<span class="a-hint">' + beds.length + " 张在用 · " + occupied + " 张有人住</span>" +
        '<div class="a-toolbar-right"><button type="button" class="btn sm" data-act="bed-new">加一张床</button></div>' +
      "</div>" +
      (beds.length ? bedTable(beds) : (
        '<div class="empty"><b>还没有床位</b>' +
        "先加一张床，老人才能分配床位并进入交接；家属邀请和床边平板也都按床位走。" +
        '<button class="btn" type="button" data-act="bed-new">加第一张床</button></div>'
      )) +
      '<p class="a-caliber">床位号是全院业务主键（1–999），交接单上写的「3 床」指的就是这里。' +
      "床位号不能重复，停用过的号码也不会自动释放；要复用得先换一个号码。</p>" +
    "</section>"
  );
}

function countsStrip(counts) {
  const items = [
    ["楼层", counts.floors],
    ["班组", counts.teams],
    ["在用床位", counts.beds],
    ["员工", counts.staff],
    ["在院老人", counts.residents],
    ["家属绑定", counts.families],
    ["床边设备", counts.kiosks],
  ];
  return (
    '<div class="a-counts">' +
      items.map((item) => (
        '<span class="pill">' + esc(item[0]) + " <b>" + num(item[1]) + "</b></span>"
      )).join("") +
    "</div>"
  );
}

function orgSection() {
  const org = roster.org || {};
  return (
    '<section class="section">' +
      '<div class="a-toolbar"><h2>机构资料</h2><span class="a-hint">显示在顶栏和登录页</span></div>' +
      '<div class="card pad">' +
        '<form data-form="org" novalidate>' +
          '<div class="form-row">' +
            textField("机构名称", "name", org.name, { required: true, maxlength: 40 }) +
            textField("简称", "short_name", org.short_name, { optional: true, maxlength: 20, help: "用在顶栏，留空就用全名" }) +
          "</div>" +
          '<div class="form-row">' +
            textField("地址", "address", org.address, { optional: true, maxlength: 120 }) +
            textField("电话", "phone", org.phone, { optional: true, maxlength: 30, inputmode: "tel" }) +
          "</div>" +
          '<div class="errline" data-role="err" hidden></div>' +
          '<div class="a-formfoot">' +
            '<span class="a-note">改动会写进审计，接手的人能查到谁在什么时候改了什么。</span>' +
            '<button class="btn sm" type="submit">保存机构资料</button>' +
          "</div>" +
        "</form>" +
      "</div>" +
    "</section>"
  );
}

function floorCard() {
  const floors = roster.floors || [];
  const beds = roster.beds || [];
  const inputId = nextId();
  return (
    '<div class="card pad a-place">' +
      "<h3>楼层<span class=\"sub\">" + floors.length + " 个</span></h3>" +
      '<div class="a-list">' +
        (floors.length
          ? floors.map((f) => {
              const used = beds.filter((b) => b.floor_id === f.id).length;
              return (
                '<div class="a-list-row">' +
                  "<div><b>" + esc(f.name) + "</b>" +
                    '<span class="a-list-sub">' + used + " 张在用床位</span></div>" +
                  '<div class="a-list-act">' +
                    '<button type="button" class="btn sm danger" data-act="floor-del" data-id="' + num(f.id) + '"' +
                      ' data-name="' + esc(f.name) + '">删除</button>' +
                  "</div>" +
                "</div>"
              );
            }).join("")
          : '<div class="a-zero">还没有楼层。<span>楼层只是给床位分组，不填也能用；加一个，床位表按楼层看更清楚。</span></div>') +
      "</div>" +
      '<form data-form="floor" class="a-addline" novalidate>' +
        '<div class="field"><label for="' + inputId + '">新楼层</label>' +
          '<input id="' + inputId + '" name="name" maxlength="20" placeholder="例如 三楼" autocomplete="off"></div>' +
        '<button class="btn sm" type="submit">加楼层</button>' +
      "</form>" +
      '<div class="errline" data-role="err" hidden></div>' +
    "</div>"
  );
}

function teamCard() {
  const teams = roster.teams || [];
  const floors = roster.floors || [];
  const beds = roster.beds || [];
  const floorName = {};
  floors.forEach((f) => { floorName[f.id] = f.name; });
  const nameId = nextId();
  const floorId = nextId();
  return (
    '<div class="card pad a-place">' +
      "<h3>班组<span class=\"sub\">" + teams.length + " 个</span></h3>" +
      '<div class="a-list">' +
        (teams.length
          ? teams.map((t) => {
              const used = beds.filter((b) => b.team_id === t.id).length;
              const where = t.floor_id && floorName[t.floor_id] ? floorName[t.floor_id] : "未分楼层";
              return (
                '<div class="a-list-row">' +
                  "<div><b>" + esc(t.name) + "</b>" +
                    '<span class="a-list-sub">' + esc(where) + " · " + used + " 张在用床位</span></div>" +
                  '<div class="a-list-act">' +
                    '<button type="button" class="btn sm danger" data-act="team-del" data-id="' + num(t.id) + '"' +
                      ' data-name="' + esc(t.name) + '">删除</button>' +
                  "</div>" +
                "</div>"
              );
            }).join("")
          : '<div class="a-zero">还没有班组。<span>班组用来给床位和员工分组；也可以不建，床位和员工会显示「未分组」。</span></div>') +
      "</div>" +
      '<form data-form="team" class="a-addline a-addline-2" novalidate>' +
        '<div class="field"><label for="' + nameId + '">新班组</label>' +
          '<input id="' + nameId + '" name="name" maxlength="20" placeholder="例如 一组" autocomplete="off"></div>' +
        '<div class="field"><label for="' + floorId + '">楼层</label>' +
          '<select id="' + floorId + '" name="floor_id">' + floorOptions(floors, "") + "</select></div>" +
        '<button class="btn sm" type="submit">加班组</button>' +
      "</form>" +
      '<div class="errline" data-role="err" hidden></div>' +
    "</div>"
  );
}

function bedTable(beds) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>床位</th><th>房间</th><th>楼层</th><th>班组</th><th>当前老人</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          beds.map((b) => (
            "<tr>" +
              '<td class="a-key">' + esc(b.code) + " 床</td>" +
              "<td>" + dash(b.room) + "</td>" +
              "<td>" + (b.floor_name ? esc(b.floor_name) : '<span class="muted">未分配</span>') + "</td>" +
              "<td>" + (b.team_name ? esc(b.team_name) : '<span class="muted">未分配</span>') + "</td>" +
              "<td>" + (b.resident_name ? esc(b.resident_name) : '<span class="muted">空床</span>') + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="bed-edit" data-id="' + num(b.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="bed-del" data-id="' + num(b.id) + '"' +
                  ' data-name="' + esc(b.code + " 床") + '">停用</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

/* ─────────────────────────── 老人档案 ─────────────────────────── */

function orderedResidents() {
  return (roster && roster.residents ? roster.residents.slice() : []).sort((a, b) => {
    const left = a.bed_code == null ? Infinity : Number(a.bed_code);
    const right = b.bed_code == null ? Infinity : Number(b.bed_code);
    if (left === right) return Number(a.id) - Number(b.id);
    return left - right;
  });
}

function residentsPanel() {
  if (!roster) return rosterUnavailable();
  const residents = orderedResidents();
  const noBed = residents.filter((r) => !r.bed_id).length;

  return (
    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>在院老人</h2>" +
        '<span class="a-hint">' + residents.length + " 位" + (noBed ? " · " + noBed + " 位还没分床" : "") + "</span>" +
        '<div class="a-toolbar-right"><button type="button" class="btn sm" data-act="resident-new">新增老人</button></div>' +
      "</div>" +
      (residents.length ? residentTable(residents) : (
        '<div class="empty"><b>还没有老人档案</b>' +
        "点「新增老人」建档；床位可以先不分配，但分配了床位才会进入交接和床边设备。" +
        '<button class="btn" type="button" data-act="resident-new">新增老人</button></div>'
      )) +
      '<p class="a-caliber">只有空床位会出现在可选列表里；已被占用的床位后端也会拒绝。转出后档案保留，但不再进入交接。</p>' +
    "</section>"
  );
}

function residentTable(residents) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>床位</th><th>姓名 / 备注</th><th>性别</th><th>年龄</th><th>标签</th><th>探视</th><th>入院</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          residents.map((r) => (
            "<tr>" +
              '<td class="a-key">' + (r.bed_code ? esc(r.bed_code) + " 床" : '<span class="pill amber">未分床</span>') + "</td>" +
              "<td>" +
                "<b>" + esc(r.name) + "</b>" +
                (r.note ? '<div class="a-sub a-clip" title="' + esc(r.note) + '">' + esc(r.note) + "</div>" : "") +
              "</td>" +
              "<td>" + dash(r.gender) + "</td>" +
              '<td class="num">' + dash(r.age) + "</td>" +
              "<td>" + (r.tag ? '<span class="pill">' + esc(r.tag) + "</span>" : '<span class="muted">—</span>') + "</td>" +
              "<td>" + dash(r.visit_slot) + "</td>" +
              '<td class="num">' + dash(r.admission_date) + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="resident-edit" data-id="' + num(r.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="resident-discharge" data-id="' + num(r.id) + '"' +
                  ' data-name="' + esc(r.name) + '">转出</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

/* ─────────────────────────── 员工 ─────────────────────────── */

function staffPanel() {
  if (!roster) return rosterUnavailable();
  const staff = roster.staff || [];
  return (
    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>账号</h2>" +
        '<span class="a-hint">' + staff.length + " 个在用账号</span>" +
        '<div class="a-toolbar-right"><button type="button" class="btn sm" data-act="staff-new">新增账号</button></div>' +
      "</div>" +
      (staff.length ? staffTable(staff) : (
        '<div class="empty"><b>还没有员工账号</b>' +
        "先建一个护理员账号，护理员才能登录交班。院长账号只剩一个时，不能停用或降级自己。" +
        '<button class="btn" type="button" data-act="staff-new">新增账号</button></div>'
      )) +
      '<p class="a-caliber">账号规则：小写字母、数字、点、下划线，3–40 位；密码至少 8 位并同时含字母和数字。' +
      "停用后账号立即失效、从名册里消失；最后一个院长账号后端会拒绝停用或降级。</p>" +
    "</section>"
  );
}

function staffTable(staff) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>姓名</th><th>账号</th><th>工号</th><th>角色</th><th>班组</th><th>电话</th><th>最近登录</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          staff.map((s) => (
            "<tr>" +
              "<td><b>" + esc(s.display_name) + "</b>" +
                (s.title && s.title !== (ROLE_LABEL[s.role] || "") ? '<div class="a-sub">' + esc(s.title) + "</div>" : "") + "</td>" +
              '<td class="a-mono">' + esc(s.username) + "</td>" +
              (s.staff_no ? '<td class="a-mono">' + esc(s.staff_no) + "</td>" : '<td><span class="muted">没填</span></td>') +
              "<td>" + pill(ROLE_LABEL[s.role] || s.role || "—", ROLE_PILL[s.role] || "") + "</td>" +
              "<td>" + (s.team_name ? esc(s.team_name) : '<span class="muted">未分组</span>') + "</td>" +
              '<td class="num">' + dash(s.phone) + "</td>" +
              '<td class="num">' + esc(when(s.last_login_at)) + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="staff-edit" data-id="' + num(s.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="staff-off" data-id="' + num(s.id) + '"' +
                  ' data-name="' + esc(s.display_name) + '">停用</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

/* ─────────────────────────── 家属与设备 ─────────────────────────── */

function familyPanel() {
  if (!roster) return rosterUnavailable();
  const residents = orderedResidents();
  const links = (roster.families || []).filter((f) => f.active);
  const kiosks = roster.kiosks || [];
  const beds = roster.beds || [];

  const grouped = {};
  links.forEach((f) => {
    if (!grouped[f.resident_id]) grouped[f.resident_id] = [];
    grouped[f.resident_id].push(f);
  });

  return (
    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>家属绑定</h2>" +
        '<span class="a-hint">' + links.length + " 条在用 · 邀请默认 7 天有效</span>" +
        '<div class="a-toolbar-right"><span class="a-hint">一个老人可以绑多位家属</span></div>' +
      "</div>" +
      (residents.length
        ? '<div class="a-fam-list">' + residents.map((r) => famCard(r, grouped[r.id] || [])).join("") + "</div>"
        : emptyBox("还没有在院老人", "先在「老人档案」建档，才能生成家属邀请。", '<button class="btn" type="button" data-tab="residents">去老人档案</button>')) +
    "</section>" +

    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>床边设备</h2>" +
        '<span class="a-hint">' + kiosks.length + " 台在用 · 一台设备绑一张床</span>" +
        '<div class="a-toolbar-right">' +
          (beds.length ? '<button type="button" class="btn sm" data-act="kiosk-new">生成配对码</button>' : "") +
        "</div>" +
      "</div>" +
      (beds.length
        ? (kiosks.length
            ? kioskTable(kiosks)
            : emptyBox("还没有床边设备", "点「生成配对码」，在平板上打开本系统 → 登录页「床边平板」输入 6 位数字。配对码 15 分钟内有效。", '<button class="btn" type="button" data-act="kiosk-new">生成配对码</button>'))
        : emptyBox("还没有床位", "床边设备绑的是床位，先去「名册」加床，再回来配对。", '<button class="btn" type="button" data-tab="org">去名册</button>')) +
      '<p class="a-caliber">设备绑定的是床位，不是老人：老人换床后需要重新配对；办理转出会同时解除家属绑定和这台设备。</p>' +
    "</section>"
  );
}

function famCard(r, links) {
  return (
    '<div class="a-fam">' +
      '<div class="a-fam-hd">' +
        "<b>" + esc(r.name) + "</b>" +
        '<span class="a-fam-bed">' + (r.bed_code ? esc(r.bed_code) + " 床" : "未分床") + "</span>" +
        (r.bed_code
          ? '<button type="button" class="btn sm ghost" data-act="family-invite" data-resident="' + num(r.id) + '"' +
            ' data-name="' + esc(r.name) + '">生成邀请</button>'
          : '<span class="a-fam-note" title="家属端按床位进入，没有床位链接打不开">先分床才能邀请</span>') +
      "</div>" +
      '<div class="a-fam-body">' +
        (!r.bed_code ? '<div class="a-fam-empty">这位老人还没分床，家属端暂时打不开；先在「老人档案」分配一张床。</div>' : "") +
        (links.length
          ? links.map((f) => famLinkRow(f, !!r.bed_code)).join("")
          : (r.bed_code
            ? '<div class="a-fam-empty">还没有家属绑定 —— 点「生成邀请」，把链接发给家属（7 天内有效）。</div>'
            : "")) +
      "</div>" +
    "</div>"
  );
}

function famLinkRow(f, canInvite) {
  const joined = !!f.joined_at;
  return (
    '<div class="a-link">' +
      '<div class="a-link-main">' +
        "<b>" + esc(f.name) + "</b>" +
        (f.relation ? pill(f.relation, "clay") : "") +
        (f.phone ? '<span class="a-phone">' + esc(f.phone) + "</span>" : "") +
      "</div>" +
      '<div class="a-link-state">' +
        (joined ? pill("已加入", "green") : pill("待加入", "amber")) +
        "<span>" + (joined ? "加入于 " + esc(when(f.joined_at)) : "邀请有效至 " + esc(when(f.invite_expires_at))) + "</span>" +
        (joined
          ? '<span class="a-receipt ' + (f.confirmed_at ? "ok" : f.viewed_at ? "seen" : "none") + '">' +
              (f.confirmed_at
                ? "已确认 · " + esc(when(f.confirmed_at)) + "（" + num(f.confirmed_items) + " 条）"
                : f.viewed_at
                  ? "看过 · " + esc(when(f.viewed_at)) + " · 未确认"
                  : "还没打开过") +
            "</span>"
          : "") +
      "</div>" +
      '<div class="a-link-act">' +
        (canInvite
          ? '<button type="button" class="btn sm ghost" data-act="family-reissue" data-id="' + num(f.id) + '"' +
            ' data-name="' + esc(f.name) + '">重新生成</button>'
          : "") +
        '<button type="button" class="btn sm danger" data-act="family-revoke" data-id="' + num(f.id) + '"' +
          ' data-name="' + esc(f.name) + '">解除</button>' +
      "</div>" +
    "</div>"
  );
}

function kioskTable(kiosks) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense a-kiosk">' +
        "<thead><tr>" +
          "<th>床位</th><th>老人</th><th>设备</th><th>状态</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          kiosks.map((k) => {
            const paired = !!k.paired_at;
            const pending = !paired && !!k.pair_code;
            return (
              "<tr>" +
                '<td class="a-key">' + (k.bed_code ? esc(k.bed_code) + " 床" : '<span class="muted">床位已停用</span>') + "</td>" +
                "<td>" + (k.resident_name ? esc(k.resident_name) : '<span class="muted">空床</span>') + "</td>" +
                "<td>" + esc(k.name || "床边设备") + "</td>" +
                "<td>" +
                  (paired
                    ? pill("已配对", "green") + '<div class="a-sub">' + esc(when(k.paired_at)) + "</div>"
                    : (pending
                      ? pill("待配对", "amber") + '<div class="a-sub">配对码 <span class="code">' + esc(k.pair_code) + "</span> · 至 " + esc(when(k.pair_expires_at)) + "</div>"
                      : pill("未配对", ""))) +
                "</td>" +
                '<td class="actions">' +
                  '<button type="button" class="btn sm danger" data-act="kiosk-del" data-id="' + num(k.id) + '"' +
                    ' data-name="' + esc(k.bed_code ? k.bed_code + " 床" : "这台设备") + '">解除</button>' +
                "</td>" +
              "</tr>"
            );
          }).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

/* ─────────────────────────── 审计与发件箱 ─────────────────────────── */

function auditPanel() {
  if (!roster) return rosterUnavailable();
  const audit = roster.audit || [];
  const outbox = roster.outbox || [];
  const queued = outbox.filter((x) => x.status === "queued").length;
  const sent = outbox.filter((x) => x.status === "sent").length;
  const failed = outbox.filter((x) => x.status === "failed").length;

  return (
    '<section class="section">' +
      '<div class="a-toolbar"><h2>管理操作流水</h2><span class="a-hint">最近 ' + audit.length + " 条 · 名册的每次改动都在这里</span></div>" +
      (audit.length ? auditTable(audit) : emptyBox("还没有管理操作记录", "你做的第一次修改会出现在这里。", "")) +
    "</section>" +

    '<section class="section">' +
      '<div class="a-toolbar">' +
        "<h2>发件箱</h2>" +
        '<span class="a-hint">待发 ' + queued + " · 已送达 " + sent + " · 失败 " + failed +
          " · 通道 " + esc(outboxChannel()) + "</span>" +
        '<div class="a-toolbar-right">' +
          '<button type="button" class="btn sm ghost" data-act="outbox-test">发一条测试通知</button>' +
        "</div>" +
      "</div>" +
      (outbox.length ? outboxTable(outbox) : emptyBox("发件箱是空的", "家属通知生成后，每一条的收件人、状态、失败原因都记在这里。", "")) +
      '<p class="a-caliber">发件箱是异步投递：交班不等待短信网关。失败会按退避重试，重试次数和原因都留在这一行；' +
      "点「重发」会把状态重置为待发、次数清零。</p>" +
    "</section>"
  );
}

function outboxChannel() {
  const d = roster && roster.outboxDescribe;
  if (!d || !d.channel) return "console（只记录，不外出）";
  if (d.channel === "console") return "console（只记录，不外出）";
  return d.channel + (d.target ? " → " + d.target : "");
}

function auditTable(rows) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>说明</th></tr></thead>" +
        "<tbody>" +
          rows.map((row) => (
            "<tr>" +
              '<td class="num">' + esc(when(row.at)) + "</td>" +
              "<td>" + esc(row.actor || "—") + "</td>" +
              "<td>" + pill(ACTION_LABEL[row.action] || row.action || "—", "") + "</td>" +
              "<td>" + esc(row.target || "—") + "</td>" +
              '<td class="muted">' + (row.detail ? esc(row.detail) : "—") + "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

function outboxState(row) {
  if (row.status === "queued" && Number(row.attempts) > 0) return "重试中";
  return OUTBOX_LABEL[row.status] || row.status || "—";
}

function outboxTable(rows) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>时间</th><th>收件人</th><th>内容</th><th>状态</th><th>次数</th><th>失败原因</th><th class='a-th-actions'>操作</th></tr></thead>" +
        "<tbody>" +
          rows.map((row) => (
            "<tr>" +
              '<td class="num">' + esc(when(row.at)) + "</td>" +
              '<td class="a-clip">' + esc(row.to || "—") + "</td>" +
              "<td>" +
                "<b>" + esc(row.title || "") + "</b>" +
                (row.body ? '<div class="a-sub a-clip" title="' + esc(row.body) + '">' + esc(row.body) + "</div>" : "") +
                '<div class="a-sub">' + esc(row.kind || "") + (row.channel ? " · " + esc(CHANNEL_LABEL[row.channel] || row.channel) : "") + "</div>" +
              "</td>" +
              "<td>" + pill(outboxState(row), OUTBOX_PILL[row.status] || "") + "</td>" +
              '<td class="num">' + num(row.attempts) + "</td>" +
              '<td class="muted a-clip"' + (row.error ? ' title="' + esc(row.error) + '"' : '') + '>' + (row.error ? esc(row.error) : "—") + "</td>" +
              '<td class="actions">' +
                (row.status === "failed"
                  ? '<button type="button" class="btn sm ghost" data-act="outbox-retry" data-id="' + num(row.id) + '"' +
                    ' data-name="' + esc(row.to || "家属") + '">重发</button>'
                  : "") +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

/* ─────────────────────────── 交互：页面按钮 ─────────────────────────── */

function handleAct(act, el) {
  if (el.dataset.busy === "1") return undefined;
  if (act === "refresh") return onRefresh(el);
  if (act === "archive-lookup") return lookupDay(el);
  if (act === "print-day") {
    // 打印的是当前这一页：页签、按钮、查账条都在 @media print 里藏掉。
    window.print();
    return undefined;
  }
  if (act === "goto-org") {
    switchTab("org");
    return undefined;
  }
  if (act === "jump-sheets" || act === "jump-open") {
    // 数字卡点开：滚到它对应的那一块。不弹层——院长要的是在同一页往下看。
    const node = document.getElementById(act === "jump-open" ? "block-open" : "block-sheets");
    if (node) {
      node.scrollIntoView({ behavior: "smooth", block: "start" });
      node.classList.add("a-flash");
      setTimeout(() => node.classList.remove("a-flash"), 1200);
    }
    return undefined;
  }
  if (act === "archive-open") {
    archiveDay = el.dataset.day || null;
    archiveHint = "";
    try {
      history.pushState(null, "", "/admin#archive/" + encodeURIComponent(archiveDay || ""));
    } catch (exc) { /* noop */ }
    paint({ keepScroll: false });
    return undefined;
  }
  if (act === "archive-back") {
    archiveDay = null;
    try { history.replaceState(null, "", "/admin#archive"); } catch (exc) { /* noop */ }
    paint({ keepScroll: false });
    return undefined;
  }
  if (act === "shift-members") {
    return showShiftMembers(Number(el.dataset.i) || 0);
  }
  if (act === "confirm-receipt") {
    return showReceipt();
  }
  if (act === "bed-new") return openBedSheet(null);
  if (act === "bed-edit") {
    const bed = findBed(el.dataset.id);
    if (!bed) return missingRow();
    return openBedSheet(bed);
  }
  if (act === "bed-del") return removeBed(el);
  if (act === "floor-del") return removeFloor(el);
  if (act === "team-del") return removeTeam(el);
  if (act === "resident-new") return openResidentSheet(null);
  if (act === "resident-edit") {
    const resident = findResident(el.dataset.id);
    if (!resident) return missingRow();
    return openResidentSheet(resident);
  }
  if (act === "resident-discharge") return dischargeResident(el);
  if (act === "staff-new") return openStaffSheet(null);
  if (act === "staff-edit") {
    const staff = findStaff(el.dataset.id);
    if (!staff) return missingRow();
    return openStaffSheet(staff);
  }
  if (act === "staff-off") return deactivateStaff(el);
  if (act === "family-invite") return inviteFamily(el);
  if (act === "family-reissue") return reissueFamily(el);
  if (act === "family-revoke") return revokeFamily(el);
  if (act === "kiosk-new") return issuePairCode(null);
  if (act === "kiosk-del") return removeKiosk(el);
  if (act === "outbox-retry") return retryOutbox(el);
  if (act === "outbox-test") return testOutbox(el);
  return undefined;
}

function missingRow() {
  toast("这条记录已经不在当前名册里，点「刷新」再看", "err");
}

async function onRefresh(el) {
  try {
    const result = await withBtn(el, "刷新中", () => reloadAll({ keepScroll: true }));
    if (!result) return;
    if (result.rosterErr || result.viewErr) {
      toast("刷新失败：" + (result.rosterErr || result.viewErr), "err");
    } else {
      toast("已刷新", "ok");
    }
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "刷新失败", "err");
  }
}

/* ─────────────────────────── 交互：名册 ─────────────────────────── */

async function submitInlineForm(kind, form) {
  if (form.dataset.busy === "1") return;
  form.dataset.busy = "1";
  const err = form.querySelector('[data-role="err"]');
  const btn = form.querySelector('button[type="submit"]');
  if (err) { err.hidden = true; err.textContent = ""; }
  try {
    if (kind === "org") {
      const name = val(form, "name");
      if (!name) throw new Error("机构名称不能为空");
      const payload = {
        op: "update",
        name: name,
        short_name: val(form, "short_name"),
        address: val(form, "address"),
        phone: val(form, "phone"),
      };
      await withBtn(btn, "正在保存", () => post("/api/admin/org", payload));
      await afterWrite("机构资料已保存");
      return;
    }
    if (kind === "floor") {
      const name = val(form, "name");
      if (!name) throw new Error("楼层名称不能为空");
      await withBtn(btn, "正在添加", () => post("/api/admin/floors", { op: "create", name: name }));
      await afterWrite("楼层已添加");
      return;
    }
    if (kind === "team") {
      const name = val(form, "name");
      if (!name) throw new Error("班组名称不能为空");
      const floor = val(form, "floor_id");
      const payload = { op: "create", name: name, floor_id: floor ? Number(floor) : null };
      await withBtn(btn, "正在添加", () => post("/api/admin/teams", payload));
      await afterWrite("班组已添加");
    }
  } catch (exc) {
    const message = exc && exc.message ? exc.message : "保存失败";
    if (err) { err.textContent = message; err.hidden = false; }
    else toast(message, "err");
  } finally {
    delete form.dataset.busy;
  }
}

function findBed(id) {
  const key = Number(id);
  return (roster && roster.beds ? roster.beds : []).find((b) => b.id === key) || null;
}

function findResident(id) {
  const key = Number(id);
  return (roster && roster.residents ? roster.residents : []).find((r) => r.id === key) || null;
}

function findStaff(id) {
  const key = Number(id);
  return (roster && roster.staff ? roster.staff : []).find((s) => s.id === key) || null;
}

async function openBedSheet(bed) {
  if (!roster) return;
  const floors = roster.floors || [];
  const teams = roster.teams || [];
  const body =
    '<div class="form-row">' +
      textField("床位号", "code", bed ? bed.code : "", {
        type: "number", required: true, min: 1, max: 999, inputmode: "numeric",
        placeholder: "1–999", help: "1–999，全院唯一；停用过的号码不会自动释放",
      }) +
      textField("房间", "room", bed ? bed.room : "", { optional: true, maxlength: 20, placeholder: "例如 302" }) +
    "</div>" +
    '<div class="form-row">' +
      selectField("楼层", "floor_id", [{ value: "", label: "未分配" }].concat(
        floors.map((f) => ({ value: String(f.id), label: f.name }))
      ), bed && bed.floor_id ? String(bed.floor_id) : "") +
      selectField("班组", "team_id", [{ value: "", label: "未分配" }].concat(
        teams.map((t) => ({ value: String(t.id), label: t.name }))
      ), bed && bed.team_id ? String(bed.team_id) : "") +
    "</div>";

  const payload = await openDialog({
    title: bed ? "编辑 " + bed.code + " 床" : "加一张床",
    sub: bed ? "改床位号会改变交接和床边设备使用的「几床」；已经生成的交接单不会跟着改写。" : "床位号是业务主键，交接单和床边设备都按它走。",
    body: body,
    okLabel: bed ? "保存床位" : "加这张床",
    onSubmit: async (form) => {
      const code = val(form, "code");
      if (!/^\d+$/.test(code)) throw new Error("床位号要填整数（1–999）");
      const codeNum = Number(code);
      if (codeNum < 1 || codeNum > 999) throw new Error("床位号要在 1–999 之间");
      const floor = val(form, "floor_id");
      const team = val(form, "team_id");
      const data = {
        op: bed ? "update" : "create",
        code: codeNum,
        room: val(form, "room"),
        floor_id: floor ? Number(floor) : null,
        team_id: team ? Number(team) : null,
      };
      if (bed) data.id = bed.id;
      return post("/api/admin/beds", data);
    },
  });
  if (!payload) return;
  await afterWrite(bed ? "床位已保存" : "床位已添加");
}

async function removeBed(el) {
  const bed = findBed(el.dataset.id);
  if (!bed) return missingRow();
  const label = el.dataset.name || bed.code + " 床";
  const ok = await confirmBox(
    "停用 " + label + "？",
    "停用后这张床不再出现在名册和交接里，床边的平板绑定也会一起解除。如果上面还有在院老人，后端会拒绝——先给老人转出或换床。",
    { okLabel: "停用床位", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "停用中", () => post("/api/admin/beds", { op: "delete", id: bed.id }));
    await afterWrite("床位已停用");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "停用失败", "err");
  }
}

async function removeFloor(el) {
  const id = Number(el.dataset.id);
  const name = el.dataset.name || "这个楼层";
  const ok = await confirmBox(
    "删除楼层「" + name + "」？",
    "只有没有在用床位的楼层能删。删除后，挂在这个楼层的班组会变成「未分配」，床位和员工不会被删掉。",
    { okLabel: "删除楼层", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "删除中", () => post("/api/admin/floors", { op: "delete", id: id }));
    await afterWrite("楼层已删除");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "删除失败", "err");
  }
}

async function removeTeam(el) {
  const id = Number(el.dataset.id);
  const name = el.dataset.name || "这个班组";
  const ok = await confirmBox(
    "删除班组「" + name + "」？",
    "挂在它下面的床位和员工会变成「未分配」，不会被删掉。已经生成的交接单不受影响。",
    { okLabel: "删除班组", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "删除中", () => post("/api/admin/teams", { op: "delete", id: id }));
    await afterWrite("班组已删除");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "删除失败", "err");
  }
}

/* ─────────────────────────── 交互：老人档案 ─────────────────────────── */

async function openResidentSheet(resident) {
  if (!roster) return;
  const body =
    '<div class="form-row">' +
      textField("姓名", "name", resident ? resident.name : "", { required: true, maxlength: 30 }) +
      selectField("性别", "gender", genderChoices(resident ? resident.gender : ""), resident ? resident.gender || "" : "") +
    "</div>" +
    '<div class="form-row">' +
      textField("年龄", "age", resident && resident.age != null ? resident.age : "", {
        type: "number", min: 40, max: 120, inputmode: "numeric", optional: true,
        help: "后端只收 40–120 之间的整数",
      }) +
      selectField("床位", "bed_id", bedChoices(resident), resident && resident.bed_id ? String(resident.bed_id) : "") +
    "</div>" +
    '<div class="form-row">' +
      textField("标签", "tag", resident ? resident.tag : "", {
        optional: true, maxlength: 30, placeholder: "例如 高血压 / 失智 / 糖尿病",
      }) +
      textField("探视时间", "visit_slot", resident ? resident.visit_slot : "", {
        optional: true, maxlength: 20, placeholder: "周三上午", help: "家属端「下次探视」默认用这个",
      }) +
    "</div>" +
    '<div class="form-row">' +
      textField("入院日期", "admission_date", resident ? resident.admission_date : "", { optional: true, maxlength: 20, placeholder: "例如 2024-03-01", help: "按你们习惯写，页面原样显示" }) +
      "<div></div>" +
    "</div>" +
    areaField("备注", "note", resident ? resident.note : "", {
      optional: true, maxlength: 300, rows: 3, placeholder: "长期注意点，会作为事实进入交接",
    });

  const payload = await openDialog({
    title: resident ? "编辑 " + resident.name : "新增老人",
    sub: resident
      ? "改床位会改变这位老人之后的交接对象；已经生成的交接单不会迁移。取消床位会让家属端和床边设备失去这张床。"
      : "只有空床位会出现在列表里；也可以先建档、以后再分床，但分床前不进入交接。",
    body: body,
    okLabel: resident ? "保存档案" : "建档",
    onSubmit: async (form) => {
      const name = val(form, "name");
      if (!name) throw new Error("老人姓名不能为空");
      const ageText = val(form, "age");
      let age = null;
      if (ageText) {
        if (!/^\d+$/.test(ageText)) throw new Error("年龄要填整数");
        age = Number(ageText);
        if (age < 40 || age > 120) throw new Error("年龄要在 40–120 之间（后端限制）");
      }
      const bed = val(form, "bed_id");
      const data = {
        op: resident ? "update" : "create",
        name: name,
        gender: val(form, "gender"),
        age: age,
        tag: val(form, "tag"),
        note: val(form, "note"),
        visit_slot: val(form, "visit_slot"),
        admission_date: val(form, "admission_date"),
        bed_id: bed ? Number(bed) : null,
      };
      if (resident) data.id = resident.id;
      return post("/api/admin/residents", data);
    },
  });
  if (!payload) return;
  await afterWrite(resident ? "档案已保存" : "已建档");
}

function genderChoices(current) {
  const options = [
    { value: "", label: "未填写" },
    { value: "男", label: "男" },
    { value: "女", label: "女" },
  ];
  if (current && current !== "男" && current !== "女") {
    options.push({ value: current, label: current });
  }
  return options;
}

function bedChoices(resident) {
  const options = [{ value: "", label: "暂不分配" }];
  (roster.beds || []).forEach((bed) => {
    const mine = resident && resident.bed_id === bed.id;
    if (bed.resident_id && !mine) return;
    const bits = [bed.code + " 床"];
    bits.push(bed.room || "未写房间");
    bits.push(bed.floor_name || "未分配楼层");
    options.push({ value: String(bed.id), label: bits.join(" · ") + (mine ? "（当前）" : "") });
  });
  return options;
}

async function dischargeResident(el) {
  const resident = findResident(el.dataset.id);
  if (!resident) return missingRow();
  const name = resident.name || el.dataset.name || "这位老人";
  const ok = await confirmBox(
    "转出 " + name + "？",
    "转出后床位立即释放，家属绑定和床边设备会一起解除；档案保留在历史里（交接单和审计还要能对上人），但这里不再显示。",
    { okLabel: "确认转出", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "转出中", () => post("/api/admin/residents", { op: "discharge", id: resident.id }));
    await afterWrite(name + " 已转出");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "转出失败", "err");
  }
}

/* ─────────────────────────── 交互：员工 ─────────────────────────── */

function usernameOk(value) {
  return /^[a-z0-9][a-z0-9._-]{2,39}$/.test(value);
}

function passwordOk(value) {
  return value.length >= 8 && value.length <= 128 && /[A-Za-z]/.test(value) && /\d/.test(value);
}

async function openStaffSheet(staff) {
  if (!roster) return;
  const teams = roster.teams || [];
  const edit = !!staff;
  const passwordId = nextId();
  const body =
    '<div class="form-row">' +
      textField("姓名", "display_name", staff ? staff.display_name : "", { required: true, maxlength: 30 }) +
      selectField("角色", "role", [
        { value: "nurse", label: "护理员" },
        { value: "relief", label: "替班" },
        { value: "admin", label: "院长" },
      ], staff ? staff.role : "nurse") +
    "</div>" +
    '<div class="form-row">' +
      textField("职称", "title", staff ? staff.title : "", { optional: true, maxlength: 30, help: "不填就用角色默认" }) +
      textField("工号", "staff_no", staff ? staff.staff_no : "", {
        optional: true, maxlength: 20,
        help: "账本上认人靠它；不填就只写姓名",
      }) +
    "</div>" +
    '<div class="form-row">' +
      selectField("班组", "team_id", [{ value: "", label: "未分组" }].concat(
        teams.map((t) => ({ value: String(t.id), label: t.name }))
      ), staff && staff.team_id ? String(staff.team_id) : "") +
      '<div></div>' +
    "</div>" +
    '<div class="form-row">' +
      (edit
        ? '<div class="field"><label>账号</label><input value="' + esc(staff.username) + '" disabled>' +
          '<span class="help">账号建好后不能改。</span></div>'
        : textField("账号", "username", "", {
            required: true, maxlength: 40, autocomplete: "off",
            placeholder: "例如 lixiulian",
            help: "小写字母、数字、点、下划线，3–40 位",
          })) +
      textField("电话", "phone", staff ? staff.phone : "", { optional: true, maxlength: 30, inputmode: "tel" }) +
    "</div>" +
    (edit
      ? '<div class="form-row">' +
          selectField("状态", "active", [
            { value: "1", label: "启用" },
            { value: "0", label: "停用" },
          ], staff.active ? "1" : "0") +
          '<div></div>' +
        "</div>"
      : "") +
    '<div class="field"><label for="' + passwordId + '">' + (edit ? "重置密码" : "密码") +
      (edit ? ' <span class="a-opt">选填</span>' : "") + "</label>" +
      '<input id="' + passwordId + '" name="password" type="password" autocomplete="new-password" maxlength="128"' +
        ' placeholder="' + (edit ? "留空 = 不修改" : "至少 8 位，含字母和数字") + '">' +
      '<span class="help">至少 8 位，必须同时有字母和数字。</span></div>' +
    (edit ? '<p class="a-note">停用或降级最后一个院长账号时，后端会拒绝并在这里显示原因。</p>' : "");

  const payload = await openDialog({
    title: edit ? "编辑 " + staff.display_name : "新增员工账号",
    sub: edit ? "改角色、停用、重置密码都在这里；账号本身不能改。" : "角色决定他能做什么：院长管名册，护理员交班，替班接班确认。",
    body: body,
    okLabel: edit ? "保存" : "建账号",
    onSubmit: async (form) => {
      const name = val(form, "display_name");
      if (!name) throw new Error("姓名不能为空");
      const password = String(form.elements.password ? form.elements.password.value : "");
      const role = val(form, "role");
      const team = val(form, "team_id");
      if (!edit) {
        const username = val(form, "username");
        if (!usernameOk(username)) throw new Error("账号要 3–40 位，只能用小写字母、数字、点、下划线");
        if (!passwordOk(password)) throw new Error("密码至少 8 位，且要同时有字母和数字");
        return post("/api/admin/staff", {
          op: "create",
          display_name: name,
          username: username,
          password: password,
          role: role,
          title: val(form, "title"),
          staff_no: val(form, "staff_no"),
          phone: val(form, "phone"),
          team_id: team ? Number(team) : null,
        });
      }
      if (password && !passwordOk(password)) throw new Error("新密码至少 8 位，且要同时有字母和数字");
      const data = {
        op: "update",
        id: staff.id,
        display_name: name,
        title: val(form, "title"),
        staff_no: val(form, "staff_no"),
        role: role,
        team_id: team ? Number(team) : null,
        phone: val(form, "phone"),
        active: val(form, "active") === "1",
      };
      if (password) data.password = password;
      return post("/api/admin/staff", data);
    },
  });
  if (!payload) return;
  await afterWrite(edit ? "账号已保存" : "账号已创建");
}

async function deactivateStaff(el) {
  const staff = findStaff(el.dataset.id);
  if (!staff) return missingRow();
  const name = staff.display_name || el.dataset.name || "这个账号";
  const ok = await confirmBox(
    "停用「" + name + "」的账号？",
    "停用后账号立即失效并退出登录，名册里不再显示。如果这是最后一个院长账号，后端会拒绝。",
    { okLabel: "停用账号", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "停用中", () => post("/api/admin/staff", { op: "delete", id: staff.id }));
    await afterWrite("账号已停用");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "停用失败", "err");
  }
}

/* ─────────────────────────── 交互：家属 ─────────────────────────── */

async function inviteFamily(el) {
  if (!roster) return;
  const resident = findResident(el.dataset.resident);
  if (!resident) return missingRow();
  const name = resident ? resident.name : (el.dataset.name || "这位老人");
  const body =
    '<div class="form-row">' +
      textField("家属姓名", "name", "", { required: true, maxlength: 30 }) +
      textField("关系", "relation", "", { optional: true, maxlength: 20, placeholder: "女儿 / 儿子 / 配偶" }) +
    "</div>" +
    '<div class="form-row">' +
      textField("电话", "phone", "", { optional: true, maxlength: 30, inputmode: "tel", help: "发件箱会用这个号码联系" }) +
      textField("有效期", "days", 7, {
        type: "number", min: 1, max: 365, inputmode: "numeric",
        help: "默认 7 天，按天计算",
      }) +
    "</div>" +
    '<p class="a-note">生成后会把完整链接给你，复制发给家属即可；打开链接不用注册。</p>';

  const result = await openDialog({
    title: "为 " + name + " 生成家属邀请",
    sub: "一个老人可以绑多位家属，每位一条链接。",
    body: body,
    okLabel: "生成邀请",
    onSubmit: async (form) => {
      const famName = val(form, "name");
      if (!famName) throw new Error("家属姓名不能为空");
      const daysText = val(form, "days") || "7";
      if (!/^\d+$/.test(daysText)) throw new Error("有效期要填整数天数");
      const days = Number(daysText);
      if (days < 1 || days > 365) throw new Error("有效期要在 1–365 天之间");
      if (!resident) throw new Error("这位老人不在在院名册里，刷新后再试");
      if (!resident.bed_code) throw new Error("这位老人还没分床，家属端需要床位才能打开；先到「老人档案」分配床位");
      const data = await post("/api/admin/families", {
        op: "invite",
        resident_id: resident.id,
        name: famName,
        relation: val(form, "relation"),
        phone: val(form, "phone"),
        days: days,
      });
      if (!data || !data.code) throw new Error("服务端没有返回邀请码");
      return { code: data.code, days: days, famName: famName };
    },
  });
  if (!result) return;
  await afterWrite("家属邀请已生成");
  showLink("家属邀请已生成", "把链接发给 " + result.famName + "，有效期 " + result.days + " 天。", result.code);
}

async function reissueFamily(el) {
  const id = Number(el.dataset.id);
  const name = el.dataset.name || "这位家属";
  const ok = await confirmBox(
    "重新生成「" + name + "」的邀请？",
    "旧邀请码立即作废。如果她已经加入，需要重新用新链接进入；原链接失效。",
    { okLabel: "重新生成", danger: false }
  );
  if (!ok) return;
  try {
    const result = await withBtn(el, "生成中", () => post("/api/admin/families", { op: "reissue", id: id, days: 7 }));
    if (!result || !result.code) throw new Error("服务端没有返回邀请码");
    await afterWrite("邀请已重新生成");
    showLink("新的家属邀请", "旧链接已失效，把这条发给 " + name + "。", result.code);
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "重新生成失败", "err");
  }
}

async function revokeFamily(el) {
  const id = Number(el.dataset.id);
  const name = el.dataset.name || "这位家属";
  const ok = await confirmBox(
    "解除「" + name + "」的家属绑定？",
    "解除后她立即看不到老人信息，也不能再进入家属端。记录会留在审计里；需要时可以重新生成邀请。",
    { okLabel: "解除绑定", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "解除中", () => post("/api/admin/families", { op: "revoke", id: id }));
    await afterWrite("家属绑定已解除");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "解除失败", "err");
  }
}

function showLink(title, note, code) {
  const link = location.origin + "/join?code=" + encodeURIComponent(code);
  return openDialog({
    title: title,
    sub: note,
    body:
      '<div class="a-secret">' +
        '<div class="a-invite">' +
          '<div class="a-invite-main">' +
            '<div class="a-secret-label">邀请链接</div>' +
            '<div class="a-linkbox">' +
              '<span class="code a-url">' + esc(link) + "</span>" +
              '<button type="button" class="btn sm ghost" data-copy="' + esc(link) + '">复制链接</button>' +
            "</div>" +
            '<div class="a-secret-note">邀请码 <span class="code">' + esc(code) + "</span></div>" +
          "</div>" +
          '<figure class="a-invite-qr">' +
            '<img alt="家属扫码进入" width="132" height="132" src="/api/admin/families/qr?code=' +
              encodeURIComponent(code) + '">' +
            '<figcaption>让家属扫这个</figcaption>' +
          "</figure>" +
        "</div>" +
        '<div class="a-secret-note">链接里的邀请码只绑这一位老人。家属扫一下或点开链接就进入家属端，不用账号密码。</div>' +
      "</div>",
    okLabel: "关闭",
  });
}

/* ─────────────────────────── 交互：设备 ─────────────────────────── */

async function issuePairCode(bedId) {
  if (!roster) return;
  const beds = roster.beds || [];
  if (!beds.length) {
    toast("还没有床位，先到「名册」加一张床", "err");
    return;
  }
  const kioskByBed = {};
  (roster.kiosks || []).forEach((k) => { kioskByBed[k.bed_id] = k; });

  const options = beds.map((b) => {
    const extra = [b.room || "", b.floor_name || ""].filter(Boolean).join(" · ");
    const existing = kioskByBed[b.id] ? (kioskByBed[b.id].paired_at ? " · 已配对" : " · 待配对") : "";
    return {
      value: String(b.id),
      label: b.code + " 床" + (extra ? " · " + extra : "") + existing,
    };
  });

  const result = await openDialog({
    title: "生成床边设备配对码",
    sub: "在平板上打开本系统 → 登录页「床边平板 · 用配对码」，输入这 6 位数字。",
    body:
      '<div class="form-row">' +
        selectField("床位", "bed_id", options, bedId ? String(bedId) : String(beds[0].id)) +
        selectField("有效期", "minutes", [
          { value: "15", label: "15 分钟" },
          { value: "30", label: "30 分钟" },
          { value: "60", label: "60 分钟" },
        ], "15") +
      "</div>" +
      '<p class="a-note">配对码只显示一次；如果过期，重新生成即可。一台平板只绑一张床。</p>',
    okLabel: "生成配对码",
    onSubmit: async (form) => {
      const bed = val(form, "bed_id");
      const minutes = val(form, "minutes");
      if (!bed) throw new Error("先选一张床位");
      const data = await post("/api/admin/kiosks", {
        op: "pair_code",
        bed_id: Number(bed),
        minutes: Number(minutes || 15),
      });
      if (!data || !data.code) throw new Error("服务端没有返回配对码");
      return { code: data.code, bedId: Number(bed), minutes: Number(minutes || 15) };
    },
  });
  if (!result) return;
  await afterWrite("配对码已生成");
  const bed = findBed(result.bedId);
  showCode(bed ? bed.code : "", result.code, result.minutes);
}

function showCode(bedCode, code, minutes) {
  return openDialog({
    title: "配对码：" + code,
    sub: (bedCode ? bedCode + " 床 · " : "") + minutes + " 分钟内有效",
    body:
      '<div class="a-secret">' +
        '<div class="a-bigcode">' + esc(code) + "</div>" +
        '<div class="a-secret-note">在平板上打开本系统，点登录页底部「床边平板 · 用配对码」，输入这 6 位数字。</div>' +
        '<div class="a-secret-note">这台平板会绑定到这张床；老人换床或转出后需要重新配对。</div>' +
        '<div class="a-linkbox"><button type="button" class="btn sm ghost" data-copy="' + esc(code) + '">复制配对码</button></div>' +
      "</div>",
    okLabel: "关闭",
  });
}

async function removeKiosk(el) {
  const id = Number(el.dataset.id);
  const label = el.dataset.name || "这台设备";
  const ok = await confirmBox(
    "解除「" + label + "」的床边设备？",
    "这台平板会立即失去当前床位，需要重新生成配对码才能再用。已经绑定的老人档案不受影响。",
    { okLabel: "解除设备", danger: true }
  );
  if (!ok) return;
  try {
    await withBtn(el, "解除中", () => post("/api/admin/kiosks", { op: "remove", id: id }));
    await afterWrite("设备绑定已解除");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "解除失败", "err");
  }
}

/* ─────────────────────────── 交互：发件箱 ─────────────────────────── */

async function testOutbox(el) {
  try {
    const got = await withBtn(el, "发送中", () => store.act("outbox.test", {}));
    toast("测试通知已进队列，几秒后看下面这张表的状态。", "ok");
    if (got && got.outbox) afterWrite("测试通知已排队");
    else refreshRoster();
  } catch (exc) {
    toast((exc && exc.message) || "发不出去", "err");
  }
}

async function retryOutbox(el) {
  const id = Number(el.dataset.id);
  const to = el.dataset.name || "家属";
  const ok = await confirmBox(
    "重发这条通知给「" + to + "」？",
    "会重新排队并重置失败次数。如果通道是真的短信网关，家属会再收到一次。",
    { okLabel: "重发", danger: false }
  );
  if (!ok) return;
  try {
    await withBtn(el, "重发中", () => store.act("outbox.retry", { id: id }));
    await afterWrite("已重新排队");
  } catch (exc) {
    toast(exc && exc.message ? exc.message : "重发失败", "err");
  }
}

/* ─────────────────────────── 弹层 ─────────────────────────── */

/**
 * 院长端的表单弹层。
 * onSubmit(form) 里做写操作；成功返回值关闭弹层，抛错把后端人话显示在弹层顶部。
 * 复用 app.css 的 .modal，不另外造一套视觉。
 */
function openDialog(opts) {
  const o = opts || {};
  return new Promise((resolve) => {
    const id = "a-sheet-" + (++dialogSeq);
    const scrim = document.createElement("div");
    scrim.className = "modal-scrim";

    const fields = o.body || "";
    const footer =
      '<button type="button" class="btn ghost" data-close="1">' + esc(o.onSubmit ? "取消" : (o.okLabel || "关闭")) + "</button>" +
      (o.onSubmit ? '<button type="submit" class="btn" form="' + id + '" data-submit="1">' + esc(o.okLabel || "保存") + "</button>" : "");

    scrim.innerHTML =
      '<div class="modal' + (o.wide === false ? "" : " wide") + '" role="dialog" aria-modal="true" aria-labelledby="' + id + '-title">' +
        '<header><h3 id="' + id + '-title">' + esc(o.title || "") + "</h3>" +
          (o.sub ? '<div class="sub">' + esc(o.sub) + "</div>" : "") +
        "</header>" +
        '<div class="body">' +
          '<form id="' + id + '" class="a-dialog-form" novalidate>' +
            '<div class="errline" data-role="err" hidden></div>' +
            fields +
          "</form>" +
        "</div>" +
        "<footer>" + footer + "</footer>" +
      "</div>";

    const form = scrim.querySelector("form");
    const err = scrim.querySelector('[data-role="err"]');
    const submit = scrim.querySelector("[data-submit]");
    let closed = false;
    let busy = false;

    const close = (value) => {
      if (closed) return;
      closed = true;
      document.removeEventListener("keydown", onKey);
      scrim.remove();
      resolve(value);
    };

    const onKey = (ev) => {
      if (ev.key === "Escape" && !busy) close(null);
    };

    const showErr = (message) => {
      err.textContent = message;
      err.hidden = false;
      err.scrollIntoView({ block: "nearest" });
    };

    scrim.addEventListener("click", (ev) => {
      const copyBtn = ev.target.closest("[data-copy]");
      if (copyBtn) {
        copyText(copyBtn.dataset.copy || "");
        return;
      }
      if (ev.target.closest("[data-close]") && !busy) {
        close(null);
        return;
      }
      if (ev.target === scrim && !busy) close(null);
    });

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!o.onSubmit || busy) return;
      err.hidden = true;
      err.textContent = "";
      busy = true;
      const previous = submit ? submit.innerHTML : "";
      if (submit) {
        submit.disabled = true;
        submit.innerHTML = '<span class="spin"></span> ' + esc(o.okLabel || "保存");
      }
      try {
        const result = await o.onSubmit(form);
        busy = false;
        close(result === undefined ? true : result);
      } catch (exc) {
        busy = false;
        if (submit) {
          submit.disabled = false;
          submit.innerHTML = previous;
        }
        showErr(exc && exc.message ? exc.message : "保存失败，请重试");
      }
    });

    document.addEventListener("keydown", onKey);
    document.body.appendChild(scrim);
    setTimeout(() => {
      if (closed) return;
      const first = scrim.querySelector("input:not([disabled]):not([type=hidden]), select, textarea");
      if (first) first.focus();
    }, 30);
  });
}

function copyText(value) {
  const text = String(value || "");
  if (!text) return;
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(
      () => toast("已复制", "ok"),
      () => fallbackCopy(text)
    );
    return;
  }
  fallbackCopy(text);
}

function fallbackCopy(text) {
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "1");
  area.style.position = "fixed";
  area.style.top = "-1000px";
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (exc) { ok = false; }
  area.remove();
  toast(ok ? "已复制" : "复制失败，请手动选中复制", ok ? "ok" : "err");
}

/* ─────────────────────────── 表单与文案小件 ─────────────────────────── */

let idSeq = 0;
function nextId() {
  idSeq += 1;
  return "a-f" + idSeq;
}

function helpText(o) {
  return o.help ? '<span class="help">' + esc(o.help) + "</span>" : "";
}

function optionalMark(o) {
  return o.optional ? ' <span class="a-opt">选填</span>' : "";
}

function textField(label, name, value, opts) {
  const o = opts || {};
  const id = nextId();
  const attrs = [
    'id="' + id + '"',
    'name="' + esc(name) + '"',
    'type="' + esc(o.type || "text") + '"',
    'value="' + esc(value == null ? "" : value) + '"',
    'autocomplete="' + esc(o.autocomplete || "off") + '"',
  ];
  if (o.placeholder) attrs.push('placeholder="' + esc(o.placeholder) + '"');
  if (o.maxlength) attrs.push('maxlength="' + Number(o.maxlength) + '"');
  if (o.min !== undefined) attrs.push('min="' + esc(o.min) + '"');
  if (o.max !== undefined) attrs.push('max="' + esc(o.max) + '"');
  if (o.inputmode) attrs.push('inputmode="' + esc(o.inputmode) + '"');
  if (o.required) attrs.push("required");
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      "<input " + attrs.join(" ") + ">" +
      helpText(o) +
    "</div>"
  );
}

function selectField(label, name, options, value, opts) {
  const o = opts || {};
  const id = nextId();
  const current = value == null ? "" : String(value);
  const body = options.map((item) => {
    const optionValue = item.value == null ? "" : String(item.value);
    return (
      '<option value="' + esc(optionValue) + '"' +
        (optionValue === current ? " selected" : "") +
        (item.disabled ? " disabled" : "") + ">" +
        esc(item.label) +
      "</option>"
    );
  }).join("");
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      '<select id="' + id + '" name="' + esc(name) + '">' + body + "</select>" +
      helpText(o) +
    "</div>"
  );
}

function areaField(label, name, value, opts) {
  const o = opts || {};
  const id = nextId();
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      '<textarea id="' + id + '" name="' + esc(name) + '"' +
        (o.maxlength ? ' maxlength="' + Number(o.maxlength) + '"' : "") +
        (o.rows ? ' rows="' + Number(o.rows) + '"' : "") +
        (o.placeholder ? ' placeholder="' + esc(o.placeholder) + '"' : "") + ">" +
        esc(value || "") +
      "</textarea>" +
      helpText(o) +
    "</div>"
  );
}

function floorOptions(floors, value) {
  const current = value == null ? "" : String(value);
  return '<option value=""' + (current === "" ? " selected" : "") + ">未分楼层</option>" +
    floors.map((f) => (
      '<option value="' + num(f.id) + '"' + (String(f.id) === current ? " selected" : "") + ">" + esc(f.name) + "</option>"
    )).join("");
}

function pill(label, tone) {
  return '<span class="pill' + (tone ? " " + tone : "") + '">' + esc(label) + "</span>";
}

function dash(value) {
  return value == null || value === "" ? '<span class="muted">—</span>' : esc(value);
}

/* 名字给人看，工号给系统认人：一层楼两个「李秀莲」不稀奇，工号不会重。
   凡写「谁」的地方——交班人、签字人、关闭人——都带上工号，
   翻回头查账时才分得清是哪一位做的。 */
function byText(name, id) {
  const label = esc(name || "—");
  if (!id) return label;
  return label + ' <span class="a-pid">' + esc(id) + "</span>";
}

function num(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) ? n : (fallback == null ? 0 : fallback);
}

function bedLabel(bed) {
  return bed ? bed + " 床" : "未指定床位";
}

function when(value) {
  if (!value) return "—";
  const text = String(value);
  const m = text.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (!m) return text;
  return m[2] + "-" + m[3] + " " + m[4] + ":" + m[5];
}

function clockText(date) {
  const d = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(d.getTime())) return "—";
  return [d.getHours(), d.getMinutes(), d.getSeconds()]
    .map((n) => String(n).padStart(2, "0")).join(":");
}

function emptyBox(title, text, actionHtml) {
  return (
    '<div class="empty"><b>' + esc(title) + "</b>" + esc(text) + (actionHtml || "") + "</div>"
  );
}

function loadingCard(text) {
  return '<div class="card pad"><div class="a-zero">' + esc(text) + "</div></div>";
}

function errorCard(text, hint) {
  return (
    '<div class="card pad">' +
      '<div class="errline">' + esc(text) + "</div>" +
      (hint ? '<p class="a-caliber">' + esc(hint) + "</p>" : "") +
      '<div class="a-formfoot"><button type="button" class="btn sm" data-act="refresh">重试</button></div>' +
    "</div>"
  );
}

function rosterUnavailable() {
  if (rosterErr) {
    return errorCard("名册没读出来：" + rosterErr, "院长端的所有改动都写在这份名册上，读不到就不能改。");
  }
  return loadingCard("正在读名册…");
}

/* 按钮上的 loading 态。请求完成后如果按钮还在，恢复原文案。 */
async function withBtn(btn, label, task) {
  if (!btn) return task();
  if (btn.dataset.busy === "1") return undefined;
  const html = btn.innerHTML;
  btn.dataset.busy = "1";
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> ' + esc(label || "处理中");
  try {
    return await task();
  } finally {
    if (btn.isConnected) {
      delete btn.dataset.busy;
      btn.disabled = false;
      btn.innerHTML = html;
    }
  }
}
