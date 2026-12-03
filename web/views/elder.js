/* 老人端（床边 kiosk）：一屏只做两件事——说一句，叫护士。
   没有导航、没有侧栏，也没有别人的床位；服务端按这台设备绑定的床位裁剪视图。
   语音走浏览器录音 + /api/asr；语音没配好时不假装听见，说清楚，并留一个键盘兜底。 */
import { get } from "../lib/api.js";
import { store } from "../lib/store.js";
import { esc, fmtTime, bedLabel } from "../lib/dom.js";
import { Rec } from "../lib/recorder.js";

const NO_BED = "这台设备还没有绑定床位，请联系院长";
const VOICE_OFF = "语音没配，可以用键盘输入";
const IDLE_SAY = "您想说什么，就按一下";
const SONG = /《([^》]+)》/;

export function mount(root) {
  const me = store.me || {};
  let view = store.view;
  let phase = "idle";          // idle / starting / recording / busy / sending
  let cancelStart = false;
  let working = "";            // 发送时的一句话，免得把「叫人」也写成「在听」
  let note = "";
  let noteKind = "";           // "" / "warn"
  let asr = Rec.supported ? "unknown" : "off";
  let loading = !view;
  let loadError = "";
  let kbOpen = false;
  let kbText = "";
  let timer = 0;
  let disposed = false;

  /* ─────────────────────── 状态判定 ─────────────────────── */

  /* 有视图就以视图为准：床位空了以后不能拿登录时的旧名字顶上。 */
  function residentName() {
    if (view) return String(view.resident || "").trim();
    return String(me.residentName || "").trim();
  }

  /* ready / empty（床在、没人） / unbound（连床位都没有） / error / loading */
  function mode() {
    if (view && view.bed != null) return residentName() ? "ready" : "empty";
    if (loading) return "loading";
    if (loadError && /绑定/.test(loadError)) return "unbound";
    if (!me.bed) return "unbound";
    if (loadError) return "error";
    return "loading";
  }

  function musicLabel() {
    if (!view || !view.music) return "";
    const hit = SONG.exec(String(view.say || ""));
    return hit ? "音乐 · 《" + hit[1] + "》" : "音乐";
  }

  function statusText() {
    if (phase === "starting") return "正在打开麦克风…";
    if (phase === "recording") return "在听，松开就说给您听";
    if (phase === "busy") return "正在听您说…";
    if (phase === "sending") return working || "正在记下…";
    if (note) return note;
    if (asr === "off") return VOICE_OFF;
    return "";
  }

  function statusClass() {
    if (phase !== "idle" || !statusText()) return "e-note";
    if (noteKind === "warn" || (!note && asr === "off")) return "e-note is-warn";
    return "e-note";
  }

  function talkLabel() {
    if (phase === "recording") return "松开就好";
    if (phase === "busy") return "正在听…";
    if (phase === "sending") return "稍等一下";
    if (asr === "off") return "用键盘说";
    return "按住说话";
  }

  /* ─────────────────────── 渲染 ─────────────────────── */

  function readyHtml() {
    const call = view.call || {};
    const callOpen = !!call.open;
    const callAt = call.at ? fmtTime(call.at) : "";
    const say = String(view.say || "").trim();
    const music = musicLabel();

    let callNote = "";
    if (callOpen) {
      callNote = "已经叫过了，不用再按";
    } else if (call.at) {
      const by = call.by ? "（" + esc(call.by) + "）" : "";
      callNote = "上次呼叫 " + esc(fmtTime(call.at)) + " 已处理" + by +
        (call.resolution ? "：" + esc(call.resolution) : "");
    }

    const callBtn = callOpen
      ? '<button class="e-call is-open" type="button" disabled aria-disabled="true">' +
        "护士马上来" + (callAt ? " · " + esc(callAt) : "") + "</button>"
      : '<button class="e-call" type="button" data-e="call">叫护士</button>';

    const talkBtn =
      '<button class="e-talk' +
        (phase === "starting" ? " is-starting" : "") +
        (phase === "recording" ? " is-live" : "") +
        (phase === "busy" ? " is-busy" : "") +
        (phase === "sending" ? " is-sending" : "") +
        (asr === "off" ? " is-off" : "") +
        '" type="button" data-e="talk" aria-label="' + esc(talkLabel()) + '">' +
        esc(talkLabel()) +
      "</button>";

    const kbForm = kbOpen
      ? '<form class="e-kb-form" data-e="kb-form" novalidate>' +
          '<label class="e-kb-label" for="eKbInput">说给护理站听</label>' +
          '<div class="e-kb-row">' +
            '<input id="eKbInput" name="text" class="e-kb-input" type="text" autocomplete="off" ' +
              'spellcheck="false" maxlength="120" placeholder="把想说的话打在这里" value="' + esc(kbText) + '">' +
            '<button class="e-kb-send" type="submit">发送</button>' +
          "</div>" +
        "</form>"
      : "";

    const kbLink = kbOpen
      ? '<button class="e-kb-link" type="button" data-e="kb-link">收起键盘</button>'
      : (asr === "off" ? "" : '<button class="e-kb-link" type="button" data-e="kb-link">用键盘说</button>');

    return (
      '<div class="e-kiosk' + (kbOpen ? " is-keyboard" : "") + '">' +
        '<header class="e-top">' +
          '<span class="e-date">' + esc(view.date) + "</span>" +
          '<span class="e-clock">' + esc(view.clock) + "</span>" +
        "</header>" +
        '<div class="e-who">' +
          '<span class="e-name">' + esc(residentName()) + "</span>" +
          (view.bed != null ? '<span class="e-bed">' + esc(bedLabel(view.bed)) + "</span>" : "") +
        "</div>" +
        '<div class="e-main">' +
          '<p class="e-say' + (say ? "" : " is-idle") + '" role="status" aria-live="polite">' +
            esc(say || IDLE_SAY) +
          "</p>" +
          (music ? '<div class="e-music">' + esc(music) + "</div>" : "") +
        "</div>" +
        '<div class="e-talk-box">' +
          talkBtn +
          '<div class="' + statusClass() + '">' + esc(statusText()) + "</div>" +
        "</div>" +
        '<div class="e-actions">' +
          callBtn +
          '<div class="e-callnote">' + callNote + "</div>" +
        "</div>" +
        '<footer class="e-foot">' + kbForm + kbLink + "</footer>" +
      "</div>"
    );
  }

  function blankHtml(title, sub, retry) {
    return (
      '<div class="e-kiosk e-blank">' +
        '<div class="e-blank-box">' +
          '<div class="e-blank-title">' + esc(title) + "</div>" +
          (sub ? '<div class="e-blank-sub">' + esc(sub) + "</div>" : "") +
          (retry ? '<button class="e-blank-btn" type="button" data-e="retry">再试一次</button>' : "") +
        "</div>" +
      "</div>"
    );
  }

  function paint(focusKb) {
    if (disposed) return;
    const state = mode();
    if (state === "ready") {
      root.innerHTML = readyHtml();
    } else if (state === "empty") {
      root.innerHTML = blankHtml(
        NO_BED,
        bedLabel(view.bed) + "还没有老人档案。请让院长在名册里补上，补好这里就能用。",
        false
      );
    } else if (state === "unbound") {
      root.innerHTML = blankHtml(NO_BED, "绑定之后，这里就能说话和叫人。", false);
    } else if (state === "error") {
      root.innerHTML = blankHtml("暂时打不开护理站", loadError || "网络好像不太顺。", true);
    } else {
      root.innerHTML = '<div class="e-kiosk e-blank"><div class="e-blank-title">正在打开…</div></div>';
    }

    if (focusKb && kbOpen) {
      const input = root.querySelector("#eKbInput");
      if (input) {
        input.focus();
        try { input.setSelectionRange(input.value.length, input.value.length); } catch (exc) { /* 老浏览器 */ }
      }
    }
  }

  /* ─────────────────────── 数据 ─────────────────────── */

  function onChange() {
    if (disposed) return;
    const next = store.view;
    if (next === view) return;
    view = next;
    if (phase !== "idle") return;      // 录音 / 等待回包时不换版面
    if (store.isTyping()) return;
    paint();
  }

  async function refresh() {
    try {
      const got = await store.loadView();
      if (!got) throw new Error("没有拿到床边数据");
      loadError = "";
    } catch (err) {
      loadError = (err && err.message) || "打不开";
    }
    loading = false;
    if (disposed) return;
    view = store.view;
    if (phase === "idle" && !store.isTyping()) paint();
  }

  async function sync() {
    if (disposed || document.hidden) return;
    if (phase !== "idle" || store.isTyping()) return;
    try {
      const got = await store.loadView();
      if (!got) return;
      loadError = "";
    } catch (err) {
      // 已经有画面就继续用上一帧，别把床边闪成错误页
      if (view) return;
      loadError = (err && err.message) || "打不开";
      if (!disposed && phase === "idle") paint();
    }
  }

  async function probeAsr() {
    if (!Rec.supported) {
      asr = "off";
      if (!disposed && phase === "idle" && !store.isTyping()) paint();
      return;
    }
    try {
      const health = await get("/api/health");
      asr = health && health.asr && health.asr.ready ? "on" : "off";
    } catch (err) {
      asr = "unknown";   // 探测失败不代表没配；按下去再让服务端回答
    }
    if (!disposed && phase === "idle" && !store.isTyping()) paint();
  }

  /* ─────────────────────── 动作 ─────────────────────── */

  async function send(action, payload, label) {
    if (disposed || phase !== "idle") return;
    phase = "sending";
    working = label || "";
    note = "";
    noteKind = "";
    paint();
    try {
      await store.act(action, payload);
    } catch (err) {
      note = (err && err.message) || "没成功，请再试一次。";
      noteKind = "warn";
    } finally {
      phase = "idle";
      working = "";
      if (!disposed) {
        view = store.view;
        paint();
      }
    }
  }

  async function callNurse() {
    if (phase !== "idle") return;
    if (view && view.call && view.call.open) return;
    await send("elder.call", null, "正在叫护士…");
  }

  async function transcribe(blob) {
    const res = await fetch("/api/asr", {
      method: "POST",
      headers: {
        "Content-Type": blob.type || "audio/webm",
        "X-CSRF-Token": store.csrf,
      },
      credentials: "same-origin",
      body: blob,
    });
    let data = null;
    try { data = await res.json(); } catch (exc) { /* 服务端没回 JSON */ }
    if (!res.ok) {
      throw new Error((data && data.error) || "语音识别没成功");
    }
    if (!data || data.ok !== true) {
      throw new Error((data && data.error) || "语音识别没成功");
    }
    const text = String(data.text || "").trim();
    if (!text) throw new Error("没听清，您再说一遍？");
    return text;
  }

  function handleAsrError(err) {
    const message = (err && err.message) || "";
    if (/未配置|没配/.test(message)) {
      asr = "off";
      kbOpen = true;
      note = VOICE_OFF;
      noteKind = "warn";
      return;
    }
    if (/8\s*MB|太长|超过/.test(message)) {
      note = "说得有点久，短一点再说。";
    } else {
      note = "没听清，您再说一遍？";
    }
    noteKind = "warn";
  }

  async function startTalk() {
    if (phase !== "idle") return;
    if (asr === "off") {
      kbOpen = true;
      paint(true);
      return;
    }
    note = "";
    noteKind = "";
    cancelStart = false;
    phase = "starting";
    paint();
    try {
      await Rec.start();
    } catch (err) {
      phase = "idle";
      note = "麦克风没打开。可以按「叫护士」，也可以打字说。";
      noteKind = "warn";
      kbOpen = true;
      if (!disposed) paint(true);
      return;
    }
    if (cancelStart) {
      cancelStart = false;
      try { await Rec.stop(); } catch (err) { /* 收不到就算了 */ }
      phase = "idle";
      if (!disposed) paint();
      return;
    }
    phase = "recording";
    if (!disposed) paint();
  }

  function endTalk() {
    if (phase === "starting") { cancelStart = true; return; }
    if (phase !== "recording") return;
    finishTalk();
  }

  async function finishTalk() {
    phase = "busy";
    note = "";
    noteKind = "";
    paint();
    let blob = null;
    try { blob = await Rec.stop(); } catch (err) { blob = null; }
    if (disposed) return;
    if (!blob) {
      phase = "idle";
      note = "没听清，您再说一遍？";
      noteKind = "warn";
      if (!disposed) paint();
      return;
    }
    let text = "";
    try {
      text = await transcribe(blob);
    } catch (err) {
      phase = "idle";
      handleAsrError(err);
      if (!disposed) paint();
      return;
    }
    phase = "idle";
    if (disposed) return;
    await send("elder.say", { text: text });
  }

  function sendKb() {
    if (phase !== "idle") return;
    const text = kbText.trim();
    const input = root.querySelector("#eKbInput");
    if (!text) {
      if (input) input.focus();
      note = "先写一句话，再按发送。";
      noteKind = "warn";
      paint(true);
      return;
    }
    if (input) input.blur();
    kbOpen = false;
    kbText = "";
    send("elder.say", { text: text });
  }

  /* ─────────────────────── 事件 ─────────────────────── */

  function onPointerDown(ev) {
    const talk = ev.target && ev.target.closest ? ev.target.closest('[data-e="talk"]') : null;
    if (!talk) return;
    ev.preventDefault();
    if (asr === "off") {
      kbOpen = true;
      paint(true);
      return;
    }
    startTalk();
  }

  function onPointerUp() {
    endTalk();
  }

  function onClick(ev) {
    const hit = ev.target && ev.target.closest ? ev.target.closest("[data-e]") : null;
    if (!hit || !root.contains(hit)) return;
    const what = hit.getAttribute("data-e");
    if (what === "call") {
      ev.preventDefault();
      callNurse();
    } else if (what === "retry") {
      ev.preventDefault();
      refresh();
    } else if (what === "kb-link") {
      ev.preventDefault();
      kbOpen = !kbOpen;
      paint(kbOpen);
    }
  }

  function onSubmit(ev) {
    const form = ev.target && ev.target.closest ? ev.target.closest('[data-e="kb-form"]') : null;
    if (!form) return;
    ev.preventDefault();
    sendKb();
  }

  function onInput(ev) {
    if (ev.target && ev.target.id === "eKbInput") kbText = String(ev.target.value || "");
  }

  function onKeyDown(ev) {
    const talk = ev.target && ev.target.closest ? ev.target.closest('[data-e="talk"]') : null;
    if (!talk) return;
    if (ev.key !== " " && ev.key !== "Enter") return;
    ev.preventDefault();
    if (ev.repeat) return;
    if (asr === "off") {
      kbOpen = true;
      paint(true);
      return;
    }
    startTalk();
  }

  function onKeyUp(ev) {
    const talk = ev.target && ev.target.closest ? ev.target.closest('[data-e="talk"]') : null;
    if (!talk) return;
    if (ev.key !== " " && ev.key !== "Enter") return;
    ev.preventDefault();
    endTalk();
  }

  function onWindowBlur() {
    endTalk();
  }

  /* ─────────────────────── 生命周期 ─────────────────────── */

  const off = store.on(onChange);

  root.addEventListener("pointerdown", onPointerDown);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerUp);
  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("input", onInput);
  root.addEventListener("keydown", onKeyDown);
  root.addEventListener("keyup", onKeyUp);
  window.addEventListener("blur", onWindowBlur);

  paint();
  refresh();
  probeAsr();
  timer = window.setInterval(sync, 60000);   // 对一次表：kiosk 上的时间不能停在上次改动那一刻

  return function cleanup() {
    disposed = true;
    off();
    window.clearInterval(timer);
    root.removeEventListener("pointerdown", onPointerDown);
    window.removeEventListener("pointerup", onPointerUp);
    window.removeEventListener("pointercancel", onPointerUp);
    root.removeEventListener("click", onClick);
    root.removeEventListener("submit", onSubmit);
    root.removeEventListener("input", onInput);
    root.removeEventListener("keydown", onKeyDown);
    root.removeEventListener("keyup", onKeyUp);
    window.removeEventListener("blur", onWindowBlur);
    if (phase === "starting") cancelStart = true;
    if (phase === "recording") {
      try {
        const pending = Rec.stop();
        if (pending && pending.catch) pending.catch(() => {});
      } catch (exc) { /* 已经停了 */ }
    }
    phase = "idle";
  };
}
