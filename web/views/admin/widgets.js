/* 通用小部件：空状态、错误卡、数字卡、小格子、按钮行、可复制代码块。
只接受参数、只返回 HTML 字符串。 */
import { esc } from "../../lib/dom.js";
import { toast } from "../../lib/ui.js";
import { ITEM_LABEL, KIND_LABEL, KIND_PILL, byText, num, pill, when } from "./labels.js";


export function numCard(value, label, sub, tone, small, act, more) {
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

export function miniCell(value, label, hint) {
  return (
    '<div class="a-mini-item" title="' + esc(hint) + '">' +
      "<b>" + esc(value) + "</b><span>" + esc(label) + "</span>" +
    "</div>"
  );
}

export function emptyBox(title, text, actionHtml) {
  return (
    '<div class="empty"><b>' + esc(title) + "</b>" + esc(text) + (actionHtml || "") + "</div>"
  );
}

export function loadingCard(text) {
  return '<div class="card pad"><div class="a-zero">' + esc(text) + "</div></div>";
}

export function errorCard(text, hint) {
  return (
    '<div class="card pad">' +
      '<div class="errline">' + esc(text) + "</div>" +
      (hint ? '<p class="a-caliber">' + esc(hint) + "</p>" : "") +
      '<div class="a-formfoot"><button type="button" class="btn sm" data-act="refresh">重试</button></div>' +
    "</div>"
  );
}

export function itemChip(item) {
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

/* 按钮上的 loading 态。请求完成后如果按钮还在，恢复原文案。 */
export async function withBtn(btn, label, task) {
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

export function copyText(value) {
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

export function openRow(o) {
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

export function detailBlock(title, empty, rows, dk) {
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

/* 紧急条：院长唯一需要「立刻」知道的三件事。没有就一行也不占。 */
export function urgentLine(u) {
  const urgent = u || {};
  const bits = [];
  if (urgent.call) bits.push(urgent.call + " 个呼叫没人接");
  if (urgent.med) bits.push(urgent.med + " 个用药问题没确认");
  if (urgent.risk) bits.push(urgent.risk + " 件九防风险还没关");
  if (!bits.length) return "";
  return '<div class="a-urgent">⚠ ' + esc(bits.join(" · ")) +
    "——都在下面「未闭合」里；关掉时必须写一句怎么处理的。</div>";
}

/* 交接项卡的副标题：口述条目 + 长期事实分开说，别让「4 项」里混着档案里的话。 */
export function oralSub(st, sheetCount) {
  const bits = [sheetCount + " 张交接单"];
  const facts = num(st.facts, 0);
  if (facts > 0) bits.push("另有 " + facts + " 条长期事实");
  return bits.join(" · ");
}

/* 回执卡上只放短句：卡片只有 1/4 屏宽，长句会折三行。细节在弹层里说。 */
export function confirmSub(c, fallback) {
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

export function revisionsSection(rows, title) {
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

export function closedSection(closed, title) {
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

export function countsStrip(counts) {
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

