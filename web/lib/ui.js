/* 弹层与提示。所有异步确认都走这里，避免各页自己拼一套 DOM。 */
import { esc } from "./dom.js";

export function toast(message, kind) {
  const box = document.getElementById("toasts");
  if (!box) return;
  const node = document.createElement("div");
  node.className = "toast" + (kind ? " " + kind : "");
  node.textContent = message;
  box.appendChild(node);
  setTimeout(() => {
    node.style.transition = "opacity .2s";
    node.style.opacity = "0";
    setTimeout(() => node.remove(), 220);
  }, kind === "err" ? 4200 : 2600);
}

/**
 * 打开一个弹层。body 可以是 HTML 字符串或节点。
 * actions: [{label, value, kind?, primary?}]
 * 返回被点中的 value；点遮罩 / Esc 返回 null。
 */
export function modal(options) {
  const opts = Object.assign({ title: "", sub: "", body: "", actions: [], wide: false }, options || {});
  const scrim = document.createElement("div");
  scrim.className = "modal-scrim";
  const actionHtml = opts.actions.map((a, i) => (
    '<button class="btn ' + (a.kind || "") + '" data-i="' + i + '"' +
    (a.primary ? ' data-primary="1"' : "") + ">" + esc(a.label) + "</button>"
  )).join("");

  scrim.innerHTML =
    '<div class="modal' + (opts.wide ? " wide" : "") + '" role="dialog" aria-modal="true">' +
      '<header><h3>' + esc(opts.title) + '</h3>' +
        (opts.sub ? '<div class="sub">' + esc(opts.sub) + "</div>" : "") + "</header>" +
      '<div class="body"></div>' +
      (actionHtml ? '<footer>' + actionHtml + "</footer>" : "") +
    "</div>";

  const body = scrim.querySelector(".body");
  if (typeof opts.body === "string") body.innerHTML = opts.body;
  else if (opts.body) body.appendChild(opts.body);

  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => {
      if (done) return;
      done = true;
      document.removeEventListener("keydown", onKey);
      scrim.remove();
      resolve(value);
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") finish(null);
      if (ev.key === "Enter" && !ev.isComposing && !ev.target.matches("textarea")) {
        const primary = scrim.querySelector("[data-primary]");
        if (primary) { ev.preventDefault(); primary.click(); }
      }
    };
    scrim.addEventListener("click", (ev) => {
      const btn = ev.target.closest("footer .btn");
      if (btn) {
        const action = opts.actions[Number(btn.dataset.i)];
        if (action && action.onClick) {
          const keep = action.onClick(scrim);
          if (keep === false) return;
        }
        finish(action ? action.value : null);
        return;
      }
      if (ev.target === scrim) finish(null);
    });
    document.addEventListener("keydown", onKey);
    document.body.appendChild(scrim);
    const first = scrim.querySelector("input, textarea, select");
    if (first) setTimeout(() => first.focus(), 30);
  });
}

export function confirmBox(title, text, options) {
  const opts = Object.assign({ okLabel: "确定", danger: false, sub: "" }, options || {});
  return modal({
    title,
    sub: opts.sub,
    body: '<p style="margin:4px 0 10px;color:var(--ink-2);line-height:1.7">' + esc(text) + "</p>",
    actions: [
      { label: "取消", value: false, kind: "ghost" },
      { label: opts.okLabel, value: true, kind: opts.danger ? "danger" : "", primary: true },
    ],
  }).then((value) => value === true);
}

export function ask(options) {
  const opts = Object.assign({ title: "", label: "", value: "", placeholder: "", okLabel: "确定",
                               help: "", multiline: false }, options || {});
  let holder = { value: "" };
  return modal({
    title: opts.title,
    body:
      '<label class="field"><span>' + esc(opts.label) + "</span>" +
      (opts.multiline
        ? '<textarea name="v" placeholder="' + esc(opts.placeholder) + '">' + esc(opts.value) + "</textarea>"
        : '<input name="v" value="' + esc(opts.value) + '" placeholder="' + esc(opts.placeholder) + '">') +
      (opts.help ? '<span class="help">' + esc(opts.help) + "</span>" : "") + "</label>",
    actions: [
      { label: "取消", value: null, kind: "ghost" },
      {
        label: opts.okLabel, value: "ok", primary: true,
        onClick: (scrim) => {
          const input = scrim.querySelector('[name="v"]');
          const value = input ? input.value.trim() : "";
          if (!value) { input && input.focus(); return false; }
          holder.value = value;
          return true;
        },
      },
    ],
  }).then((value) => (value === "ok" ? holder.value : null));
}
