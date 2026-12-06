/* 今日看板的小件：覆盖率面板、交接单行、班次行。 */
import { esc } from "../../lib/dom.js";
import { bedLabel, byText, num, pill, shiftTone } from "./labels.js";
import { itemChip } from "./widgets.js";


export function coveragePanel(c) {
  if (!c || !c.total) return "";
  const pct = (n) => ((n / c.total) * 100).toFixed(1);
  const beds = (list) => (list && list.length ? "（" + list.map((b) => b + " 床").join("、") + "）" : "");
  if (c.started === false) {
    // 还没有任何交接单时，「没提到」不是结论——那是还没开始交班。
    // 这时候画满一条红，等于把 08:00 的空早班说成「漏了 6 个人」。
    // 注意用 === false：老存档快照里没有这个字段，不能因此把有单的那天也说成没交班。
    return (
      '<section class="card pad a-block">' +
        '<h3>这一班交全了吗<span class="sub">还没有交接单</span></h3>' +
        '<p class="a-zero">今天还没有人交班，所以还谈不上漏没漏。' +
          "名册上 " + c.total + " 位，等第一张交接单生成，这里才会出现谁被说到、谁只被一句「都正常」带过、谁一次都没提到。</p>" +
      "</section>"
    );
  }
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

export function sheetRow(x) {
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

export function shiftRow(s, i) {
  // who 是从「谁交的班 / 谁签的字」推出来的；还没人交班时它就是空的。
  // 空着不写，这一行只剩一个时间窗，看起来像"没数据"；写清楚才好判断。
  const who = s.who || (i === 0 ? "还没有人交班" : "还没有人接班");
  return (
    '<button type="button" class="a-shift a-shift-btn" data-act="shift-members" data-i="' + num(i, 0) + '"' +
      ' title="看这一班系统看见谁动过手">' +
      '<span class="a-shift-l">' +
        "<b>" + esc(s.name || "班次") + "</b>" +
        "<span>" + [who, s.range].filter(Boolean).map(esc).join(" · ") + "</span>" +
      "</span>" +
      '<span class="a-shift-r">' +
        pill(s.state || "—", shiftTone(s.state)) +
        (s.at ? '<span class="a-shift-t">' + esc(s.at) + "</span>" : "") +
        '<span class="a-shift-more">看这一班 ›</span>' +
      "</span>" +
    "</button>"
  );
}

