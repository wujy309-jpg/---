/* 家属端（微信里打开）：只看自己那一位，从上到下回答三个问题——
   今天怎么样、今晚怎么安排、下次什么时候来。
   服务端按邀请码绑定的老人裁剪视图；这个页面里没有别的床位，也没有用药明细。
   改探视、撤销、确认待核实的话，全部走 store.act 让服务端改状态，页面只跟着渲染。 */
import { store } from "../lib/store.js";
import { esc, fmtTime, bedLabel } from "../lib/dom.js";
import { toast } from "../lib/ui.js";

const CARE_KINDS = ["meal", "vital", "rest", "act", "talk"];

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

  function headHtml() {
    const info = view.resident || {};
    const name = String(info.name || "").trim() ||
      (info.bed != null ? bedLabel(info.bed) : "老人档案");
    const bits = [];
    if (info.bed != null) bits.push(bedLabel(info.bed));
    if (info.age) bits.push(String(info.age) + " 岁");
    if (view.date) bits.push(String(view.date));
    return (
      '<header class="f-head">' +
        '<h1 class="f-name">' + esc(name) + "</h1>" +
        (bits.length ? '<div class="f-meta">' + bits.map(esc).join(" · ") + "</div>" : "") +
      "</header>"
    );
  }

  function todayHtml() {
    const today = String(view.today || "").trim();
    return (
      '<section class="f-card">' +
        '<h2 class="f-kicker">今天怎么样</h2>' +
        (today
          ? '<p class="f-text">' + esc(today) + "</p>"
          : '<p class="f-none">今天还没有护理记录</p>') +
      "</section>"
    );
  }

  function watchHtml() {
    const watch = String(view.watch || "").trim();
    const empty = view.handoverAt
      ? "今天的交接里没有特别标出要留意的事。"
      : "今天的交班记录还没生成，晚一点再来看。";
    return (
      '<section class="f-card">' +
        '<h2 class="f-kicker">今晚安排</h2>' +
        (watch
          ? '<p class="f-text">' + esc(watch) + "</p>"
          : '<p class="f-none">' + esc(empty) + "</p>") +
      "</section>"
    );
  }

  function timelineHtml() {
    const items = Array.isArray(view.timeline) ? view.timeline : [];
    // 上面「今天怎么样」已经说过没有记录；没有再摆一张同样空的卡片。
    if (!items.length) return "";
    const rows = items.map(function (item) {
      const kind = item && CARE_KINDS.indexOf(item.k) >= 0 ? item.k : "act";
      return (
        '<li class="f-tl-i f-k-' + kind + '">' +
          '<span class="f-tl-dot" aria-hidden="true"></span>' +
          '<span class="f-tl-t">' + esc(fmtTime(item && item.t)) + "</span>" +
          '<span class="f-tl-x">' + esc((item && item.text) || "") + "</span>" +
        "</li>"
      );
    }).join("");
    return (
      '<section class="f-card">' +
        '<h2 class="f-kicker">今天的护理记录</h2>' +
        '<ol class="f-tl">' + rows + "</ol>" +
      "</section>"
    );
  }

  function visitHtml() {
    const visit = String(view.visit || "").trim() || "还没定";
    return (
      '<section class="f-card">' +
        '<h2 class="f-kicker">探视时间</h2>' +
        '<div class="f-visit">' + esc(visit) + "</div>" +
        (view.visitPending ? '<p class="f-flag">护理员改过一次，等你确认。</p>' : "") +
        '<div class="f-actions">' +
          '<button class="f-btn" type="button" data-f="open">修改探视时间</button>' +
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
          '<h2 class="f-kicker">想请你确认一句</h2>' +
          '<p class="f-quote">她说：「' + esc((item && item.text) || "") + "」</p>" +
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
          '<div class="f-card-t">已确认看过</div>' +
          '<p class="f-line">' + esc(fmtTime(r.confirmedAt) || "") +
            " 已经确认看过这张交接单（" + esc(String(r.confirmedItems || 0)) + " 条）。</p>" +
        "</section>"
      );
    }
    return (
      '<section class="f-card f-receipt">' +
        '<div class="f-card-t">' + (done ? "有新的内容" : "今天的交接") + "</div>" +
        '<p class="f-line">' + (done
          ? "你上次看过之后又多了 " + esc(String(pending)) + " 条。"
          : "这一张单上有 " + esc(String(current)) + " 条要你看。") + "</p>" +
        '<button class="f-btn" type="button" data-f="confirm">我看到了</button>' +
      "</section>"
    );
  }

  function staffHtml() {
    const staff = view.staff || {};
    const name = String(staff.name || "").trim();
    if (!name) {
      return (
        '<section class="f-card">' +
          '<h2 class="f-kicker">今天谁在当班</h2>' +
          '<p class="f-none">今天的交接单还没生成，暂时看不到当班的人。</p>' +
        "</section>"
      );
    }
    const initial = Array.from(name)[0] || "";
    return (
      '<section class="f-card">' +
        '<h2 class="f-kicker">今天谁在当班</h2>' +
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
        '<p class="f-sheet-sub">现在安排的是「' + esc(visit) + "」。</p>" +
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

  function pageHtml() {
    return (
      '<div class="f-page">' +
        '<div class="f-bar"><b>接班</b><span>家属端</span></div>' +
        '<div class="f-body">' +
          headHtml() +
          todayHtml() +
          watchHtml() +
          timelineHtml() +
          visitHtml() +
          readbackHtml() +
          receiptHtml() +
          pendingHtml() +
          staffHtml() +
          '<p class="f-foot">这里只写观察到什么、已经做了什么；不显示用药明细，也不做医疗判断。</p>' +
        "</div>" +
        sheetHtml() +
      "</div>"
    );
  }

  function standaloneHtml() {
    const bar = '<div class="f-bar"><b>接班</b><span>家属端</span></div>';
    if (loading) {
      return (
        '<div class="f-page">' + bar +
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
      '<div class="f-page">' + bar +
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
