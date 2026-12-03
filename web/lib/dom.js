/* DOM 小工具。不引框架：四个端加起来也没多少交互，一个 html 字符串 + 事件委托就够。 */

export function esc(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function mount(root, html) {
  root.innerHTML = html;
  return root;
}

/* 事件委托：容器上听一次，按选择器分发。适合「每次都整体重渲染」的页面。 */
export function delegate(root, eventName, selector, handler) {
  root.addEventListener(eventName, (ev) => {
    const hit = ev.target.closest(selector);
    if (hit && root.contains(hit)) handler(ev, hit);
  });
}

export function fmtTime(value) {
  if (!value) return "";
  return String(value).slice(0, 5);
}

export function bedLabel(bed) {
  return bed ? bed + " 床" : "未绑定床位";
}

/* 把 datetime-local 的值和 ISO 互转用不到，先留一个安全取值 */
export function val(form, name) {
  const node = form.elements[name];
  return node ? String(node.value || "").trim() : "";
}
