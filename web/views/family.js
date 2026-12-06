/* 家属端（微信里打开）：只看自己那一位，从上到下回答三个问题——
   今天怎么样、今晚怎么安排、下次什么时候来。
   服务端按邀请码绑定的老人裁剪视图；这个页面里没有别的床位，也没有用药明细。
   改探视、撤销、确认待核实的话，全部走 store.act 让服务端改状态，页面只跟着渲染。 */
import { store } from "../lib/store.js";
import { esc, fmtTime, bedLabel } from "../lib/dom.js";
import { toast } from "../lib/ui.js";

const CARE_KINDS = ["meal", "vital", "rest", "act", "talk"];

/* 20×20 线性图标：描边随字色，不引外部资源（离线 APK 里没有 CDN） */
const ICON = {
  sun: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 3v2.2M12 18.8V21M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6M3 12h2.2M18.8 12H21M4.9 19.1l1.6-1.6M17.5 6.5l1.6-1.6"/></svg>',
  moon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.6A8.6 8.6 0 0 1 9.4 3.5a8.6 8.6 0 1 0 11.1 11.1Z"/></svg>',
  calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5.5" width="17" height="15" rx="3"/><path d="M8 3v4M16 3v4M3.5 10.2h17"/></svg>',
  user: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8.4" r="3.7"/><path d="M4.8 20.2c.6-3.6 3.6-5.7 7.2-5.7s6.6 2.1 7.2 5.7"/></svg>',
  clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.6"/><path d="M12 7.3V12l3.3 2"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.6l4.4 4.3L19 6.9"/></svg>',
  pencil: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20l4.3-.9L19 8.4a2.3 2.3 0 0 0-3.3-3.3L5 15.7 4 20Z"/><path d="M14.5 6.5l3 3"/></svg>',
  chev: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.5 5.5l6.5 6.5-6.5 6.5"/></svg>',
  say: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.4 12.2c0 4.2-3.8 7.6-8.4 7.6-1 0-2-.2-2.9-.5L4 21l1.3-3.6a7.2 7.2 0 0 1-2.1-5.2C3.2 8 7 4.6 11.6 4.6s8.8 3.4 8.8 7.6Z"/></svg>',
};

export function mount(root) {
  let view = store.view;
  let loading = !view;
  let loadError = "";
  let busy = false;
  let draft = "";
  let disposed = false;
  let lastReadback = view ? String(view.readback || "") : "";

  /* ─────────────────────── 数据 ─────────────────────── */

  function onChange() {
    if (disposed) return;
    view = store.view;
    if (store.isTyping()) return;   // 正在输入时不要换掉输入框
    paint();
  }

  async function refresh() {
    try {
      const got = await store.loadView();
      if (!got) throw new Error("没有拿到家属端的数据");
      loadError = "";
    } catch (err) {
      loadError = (err && err.message) || "打不开";
    }
    loading = false;
    if (disposed) return;
    view = store.view;
    paint();
  }

  async function act(action, payload) {
    if (busy) return null;
    busy = true;
    dropFocus();
    try {
      return await store.act(action, payload);
    } catch (err) {
      toast((err && err.message) || "没成功，请再试一次。", "err");
      return null;
    } finally {
      busy = false;
      view = store.view;
      if (!disposed && !store.isTyping()) paint();
    }
  }

  /* ─────────────────────── 渲染 ─────────────────────── */

  /** 卡片抬头：图标 + 标题 + 右侧一句可省的注脚 */
  function cardHead(icon, title, hint) {
    return (
      '<div class="f-card-h">' +
        '<span class="f-ico">' + (ICON[icon] || ICON.sun) + "</span>" +
        '<h2 class="f-kicker">' + esc(title) + "</h2>" +
        (hint ? '<span class="f-hint">' + esc(hint) + "</span>" : "") +
      "</div>"
    );
  }

  function brandRow() {
    return (
      '<div class="f-brandrow">' +
        '<span class="f-brand">接班</span>' +
        '<span class="f-role">家属端</span>' +
      "</div>"
    );
  }

  function headHtml() {
    const info = view.resident || {};
    const name = String(info.name || "").trim() ||
      (info.bed != null ? bedLabel(info.bed) : "老人档案");
    const initial = Array.from(name)[0] || "·";
    const chips = [];
    if (info.bed != null) chips.push(bedLabel(info.bed));
    if (info.age) chips.push(String(info.age) + " 岁");
    return (
      '<header class="f-hero">' +
        brandRow() +
        '<div class="f-who">' +
          '<span class="f-mono" aria-hidden="true">' + esc(initial) + "</span>" +
          '<div class="f-who-t">' +
            '<h1 class="f-name">' + esc(name) + "</h1>" +
            (chips.length
              ? '<div class="f-chips">' +
                  chips.map(function (bit) { return '<span class="f-chip">' + esc(bit) + "</span>"; }).join("") +
                "</div>"
              : "") +
            (view.date ? '<div class="f-date">' + esc(view.date) + "</div>" : "") +
          "</div>" +
        "</div>" +
      "</header>"
    );
  }

  function timelineRows(items) {
    return items.map(function (item) {
      const kind = item && CARE_KINDS.indexOf(item.k) >= 0 ? item.k : "act";
      return (
        '<li class="f-tl-i f-k-' + kind + '">' +
          '<span class="f-tl-t">' + esc(fmtTime(item && item.t)) + "</span>" +
          '<span class="f-tl-mid"><span class="f-tl-dot" aria-hidden="true"></span></span>' +
          '<span class="f-tl-x">' + esc((item && item.text) || "") + "</span>" +
        "</li>"
      );
    }).join("");
  }

  /* 服务端的 today 是同一条护理记录按类别拼的一句摘要，和下面的时间线同源。
     两样都摆，等于把同一句话读两遍；所以有时间线就只看时间线（带钟点，更好读），
     摘要只留作时间线缺失时的兜底。 */
  function todayHtml() {
    const today = String(view.today || "").trim();
    const items = Array.isArray(view.timeline) ? view.timeline : [];
    const hint = view.handoverAt
      ? fmtTime(view.handoverAt) + " 交接"
      : (items.length ? items.length + " 条记录" : "");
    const body = items.length
      ? '<ol class="f-tl">' + timelineRows(items) + "</ol>"
      : (today
          ? '<p class="f-text">' + esc(today) + "</p>"
          : '<p class="f-none">今天还没有护理记录。</p>');
    return '<section class="f-card">' + cardHead("sun", "今天怎么样", hint) + body + "</section>";
  }

  function watchHtml() {
    const watch = String(view.watch || "").trim();
    const empty = view.handoverAt
      ? "今天的交接里没有特别标出要留意的事。"
      : "今天的交班记录还没生成，晚一点再来看。";
    return (
      '<section class="f-card">' +
        cardHead("moon", "今晚安排") +
        (watch
          ? '<p class="f-text">' + esc(watch) + "</p>"
          : '<p class="f-none">' + esc(empty) + "</p>") +
      "</section>"
    );
  }

  /* 交班单还没出来的时候，今天/今晚/当班其实说的是同一句「还没开始」。
     与其摆三张空卡片，不如并成一张，把页面留给真正要看的东西。 */
  function waitingHtml() {
    return (
      '<section class="f-card f-wait">' +
        cardHead("clock", "今天的交班") +
        '<p class="f-wait-t">交班单还没生成</p>' +
        '<p class="f-wait-x">护理员交接后，今天的情况、今晚要注意什么、谁在当班，都会出现在这里。</p>' +
      "</section>"
    );
  }

  function needsWaiting() {
    const staff = view.staff || {};
    return !view.handoverAt
      && !String(view.today || "").trim()
      && !String(view.watch || "").trim()
      && !(Array.isArray(view.timeline) && view.timeline.length)
      && !String(staff.name || "").trim();
  }

  function visitHtml() {
    const visit = String(view.visit || "").trim() || "还没定";
    return (
      '<section class="f-card">' +
        cardHead("calendar", "探视时间") +
        '<div class="f-visit">' + esc(visit) + "</div>" +
        (view.visitPending
          ? '<p class="f-flag">' + ICON.say + "护理员改过一次，等你确认。</p>"
          : "") +
        '<div class="f-actions">' +
          '<button class="f-btn f-btn-soft" type="button" data-f="open">' +
            ICON.pencil + "修改探视时间" +
            '<span class="f-chev" aria-hidden="true">' + ICON.chev + "</span>" +
          "</button>" +
        "</div>" +
      "</section>"
    );
  }

  function readbackHtml() {
    const text = String(view.readback || "").trim();
    if (!text && !view.canUndo) return "";
    return (
      '<section class="f-readback" role="status" data-readback="1">' +
        (text ? '<p class="f-readback-x">' + esc(text) + "</p>" : "") +
        (view.canUndo
          ? '<button class="f-btn f-btn-quiet" type="button" data-f="undo">撤销上一次修改</button>'
          : "") +
      "</section>"
    );
  }

  function pendingHtml() {
    const items = Array.isArray(view.pending) ? view.pending : [];
    return items.map(function (item) {
      const index = item ? Number(item.i) : NaN;
      if (!Number.isInteger(index) || index < 0) return "";
      return (
        '<section class="f-card f-pend">' +
          cardHead("say", "想请你确认一句") +
          '<p class="f-quote">' + esc((item && item.text) || "") + "</p>" +
          (item && item.conflict ? '<p class="f-conflict">' + esc(item.conflict) + "</p>" : "") +
          '<p class="f-note">这一条我们没有当成事实用，等你确认。</p>' +
          '<div class="f-pend-actions">' +
            '<button class="f-btn" type="button" data-f="pending" data-i="' + esc(index) +
              '" data-accept="1">属实</button>' +
            '<button class="f-btn f-btn-ghost" type="button" data-f="pending" data-i="' + esc(index) +
              '" data-accept="0">以档案为准</button>' +
          "</div>" +
        "</section>"
      );
    }).join("");
  }

  /* 「我看到了」：家属点过之后，护理端和院长端都能看到这条回执。
     没点过之前，这里只说清楚「今天有几条要看」，不催、不拦。 */
  function receiptHtml() {
    const r = view.receipt || {};
    const current = Number(r.currentItems || 0);
    if (!current) return "";
    const done = Boolean(r.confirmedAt);
    const pending = Number(r.pendingItems || 0);
    if (done && pending <= 0) {
      return (
        '<section class="f-card f-receipt">' +
          cardHead("check", "已确认看过") +
          '<p class="f-line">' + esc(fmtTime(r.confirmedAt) || "") +
            " 确认看过这张交接单（" + esc(String(r.confirmedItems || 0)) + " 条）。</p>" +
        "</section>"
      );
    }
    return (
      '<section class="f-card f-receipt">' +
        cardHead("check", done ? "有新的内容" : "今天的交接") +
        '<p class="f-line">' + (done
          ? "你上次看过之后又多了 " + esc(String(pending)) + " 条。"
          : "这一张单上有 " + esc(String(current)) + " 条要你看。") + "</p>" +
        '<button class="f-btn f-btn-soft f-btn-soft-c" type="button" data-f="confirm">我看到了</button>' +
      "</section>"
    );
  }

  function staffHtml() {
    const staff = view.staff || {};
    const name = String(staff.name || "").trim();
    if (!name) {
      return (
        '<section class="f-card">' +
          cardHead("user", "今天谁在当班") +
          '<p class="f-none">今天的交接单还没生成，暂时看不到当班的人。</p>' +
        "</section>"
      );
    }
    const initial = Array.from(name)[0] || "";
    return (
      '<section class="f-card">' +
        cardHead("user", "今天谁在当班") +
        '<div class="f-staff">' +
          '<div class="f-avatar" aria-hidden="true">' + esc(initial) + "</div>" +
          '<div class="f-staff-info">' +
            '<div class="f-staff-name">' + esc(name) + "</div>" +
            (staff.shift ? '<div class="f-staff-meta">' + esc(staff.shift) + "</div>" : "") +
            (staff.next ? '<div class="f-staff-meta">' + esc(staff.next) + "</div>" : "") +
          "</div>" +
        "</div>" +
        (view.handoverAt
          ? '<p class="f-note">交接单 ' + esc(fmtTime(view.handoverAt)) + " 生成。</p>"
          : "") +
      "</section>"
    );
  }

  function footHtml() {
    return (
      '<footer class="f-foot">' +
        "<p>这里只写观察到什么、已经做了什么；不显示用药明细，也不做医疗判断。</p>" +
        '<div class="f-foot-mark">接班 · 家属端</div>' +
      "</footer>"
    );
  }

  function sheetHtml() {
    if (!view.sheetOpen) return "";
    const visit = String(view.visit || "");
    const options = Array.isArray(view.options) ? view.options : [];
    const opts = options.map(function (option) {
      const value = String(option == null ? "" : option);
      if (!value) return "";
      const current = value === visit;
      return (
        '<button class="f-opt' + (current ? " is-cur" : "") + '" type="button" ' +
          'data-f="visit" data-value="' + esc(value) + '">' +
          '<span class="f-opt-x">' + esc(value) + "</span>" +
          (current ? '<span class="f-opt-cur">现在</span>' : "") +
        "</button>"
      );
    }).join("");

    return (
      '<div class="f-scrim" data-f="close"></div>' +
      '<div class="f-sheet" role="dialog" aria-modal="true" aria-labelledby="fSheetTitle">' +
        '<div class="f-sheet-bar" aria-hidden="true"></div>' +
        '<h2 class="f-sheet-title" id="fSheetTitle">下次探视改到什么时候？</h2>' +
        '<p class="f-sheet-sub">现在是「' + esc(visit) + "」。</p>" +
        '<div class="f-opts">' + opts + "</div>" +
        '<form class="f-sheet-form" novalidate>' +
          '<label class="f-sheet-label" for="fRaw">也可以直接说一句</label>' +
          '<div class="f-sheet-row">' +
            '<input id="fRaw" name="raw" class="f-sheet-input" type="text" autocomplete="off" ' +
              'maxlength="60" placeholder="比如：改成周五下午" value="' + esc(draft) + '">' +
            '<button class="f-btn" type="submit">发送</button>' +
          "</div>" +
        "</form>" +
        '<button class="f-sheet-cancel" type="button" data-f="close">先不改了</button>' +
      "</div>"
    );
  }

  function bodyHtml() {
    const waiting = needsWaiting();
    return (
      (waiting ? waitingHtml() : todayHtml() + watchHtml()) +
      receiptHtml() +
      visitHtml() +
      readbackHtml() +
      pendingHtml() +
      (waiting ? "" : staffHtml())
    );
  }

  function pageHtml() {
    return (
      '<div class="f-page">' +
        headHtml() +
        '<div class="f-body">' + bodyHtml() + footHtml() + "</div>" +
        sheetHtml() +
      "</div>"
    );
  }

  function standaloneHtml() {
    const head = '<header class="f-hero f-hero-solo">' + brandRow() + "</header>";
    if (loading) {
      return (
        '<div class="f-page">' + head +
          '<div class="f-body"><p class="f-none f-center">正在打开…</p></div>' +
        "</div>"
      );
    }
    const unbound = /绑定/.test(loadError);
    const title = unbound ? "这个入口还没有绑定到老人" : "暂时打不开";
    const sub = unbound
      ? "请让院里的工作人员重新发一条家属邀请。"
      : (loadError || "网络好像不太顺，等一会儿再试。");
    return (
      '<div class="f-page">' + head +
        '<div class="f-body">' +
          '<div class="f-empty">' +
            "<h1>" + esc(title) + "</h1>" +
            "<p>" + esc(sub) + "</p>" +
            '<button class="f-btn" type="button" data-f="retry">再试一次</button>' +
          "</div>" +
        "</div>" +
      "</div>"
    );
  }

  function paint() {
    if (disposed) return;
    if (!view) {
      root.innerHTML = standaloneHtml();
      return;
    }
    root.innerHTML = pageHtml();
    const readback = root.querySelector("[data-readback]");
    const text = String(view.readback || "");
    if (readback && text && text !== lastReadback) {
      try { readback.scrollIntoView({ block: "nearest" }); } catch (exc) { /* 老浏览器 */ }
    }
    lastReadback = text;
  }

  /* ─────────────────────── 动作 ─────────────────────── */

  async function changeVisit(raw) {
    const text = String(raw || "").trim();
    if (!text) return;
    const got = await act("family.change", { raw: text });
    if (got) draft = "";
  }

  async function resolvePending(hit) {
    const index = Number(hit.getAttribute("data-i"));
    const accept = hit.getAttribute("data-accept") === "1";
    if (!Number.isInteger(index) || index < 0) return;
    await act("family.resolve", { index: index, accept: accept });
  }

  /* ─────────────────────── 事件 ─────────────────────── */

  function dropFocus() {
    const el = document.activeElement;
    if (el && el.blur && root.contains(el)) {
      try { el.blur(); } catch (exc) { /* 已经失焦 */ }
    }
  }

  function onClick(ev) {
    const hit = ev.target && ev.target.closest ? ev.target.closest("[data-f]") : null;
    if (!hit || !root.contains(hit)) return;
    const what = hit.getAttribute("data-f");
    if (what === "open") {
      ev.preventDefault();
      act("family.open", { open: true });
    } else if (what === "close") {
      ev.preventDefault();
      act("family.open", { open: false });
    } else if (what === "visit") {
      ev.preventDefault();
      changeVisit(hit.getAttribute("data-value") || "");
    } else if (what === "undo") {
      ev.preventDefault();
      act("family.undo");
    } else if (what === "pending") {
      ev.preventDefault();
      resolvePending(hit);
    } else if (what === "confirm") {
      ev.preventDefault();
      act("family.confirm");
    } else if (what === "retry") {
      ev.preventDefault();
      refresh();
    }
  }

  function onSubmit(ev) {
    const form = ev.target && ev.target.closest ? ev.target.closest(".f-sheet-form") : null;
    if (!form) return;
    ev.preventDefault();
    const input = form.querySelector('input[name="raw"]');
    const raw = String((input && input.value) || draft || "").trim();
    if (!raw) {
      toast("先选一个时间，或写一句「改成周五下午」。", "err");
      if (input) input.focus();
      return;
    }
    changeVisit(raw);
  }

  function onInput(ev) {
    if (ev.target && ev.target.id === "fRaw") draft = String(ev.target.value || "");
  }

  function onFocusOut(ev) {
    if (!ev.target || ev.target.id !== "fRaw") return;
    window.setTimeout(function () {
      if (disposed || store.isTyping()) return;
      view = store.view;
      paint();
    }, 0);
  }

  function onKeyDown(ev) {
    if (ev.key !== "Escape") return;
    if (!view || !view.sheetOpen) return;
    ev.preventDefault();
    act("family.open", { open: false });
  }

  /* ─────────────────────── 生命周期 ─────────────────────── */

  const off = store.on(onChange);

  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("input", onInput);
  root.addEventListener("focusout", onFocusOut);
  root.addEventListener("keydown", onKeyDown);

  paint();
  refresh();

  return function cleanup() {
    disposed = true;
    off();
    root.removeEventListener("click", onClick);
    root.removeEventListener("submit", onSubmit);
    root.removeEventListener("input", onInput);
    root.removeEventListener("focusout", onFocusOut);
    root.removeEventListener("keydown", onKeyDown);
  };
}
