/* 标签词表与纯格式化：把服务端的英文枚举翻成中文，把时间/数字变成能读的字符串。
没有状态、不碰 DOM、不请求接口——改文案只改这里。 */
import { esc } from "../../lib/dom.js";
import { toast } from "../../lib/ui.js";

export const TABS = [
  { id: "board", label: "今日看板" },
  { id: "archive", label: "往期" },
  { id: "org", label: "名册" },
  { id: "residents", label: "老人档案" },
  { id: "staff", label: "员工" },
  { id: "family", label: "家属与设备" },
  { id: "audit", label: "审计" },
];

export const ROLE_LABEL = { admin: "院长", nurse: "护理员", relief: "替班" };

export const ROLE_PILL = { admin: "clay", nurse: "blue", relief: "amber" };

/* 未闭合事项的类别：和 state.open_risk() 的 kind 一一对应。 */
export const KIND_LABEL = { risk: "九防", med: "用药", call: "呼叫", pending: "待核实", task: "遗留" };

export const KIND_PILL = { risk: "red", med: "amber", call: "red", pending: "amber", task: "" };

/* 交接单条目的类别：anomaly / todo / advice / miss / fact / note。 */
export const ITEM_LABEL = { anomaly: "观察", todo: "要跟", advice: "建议", miss: "缺一条", fact: "长期", note: "记录" };

/* audit.action 是英文的「实体.动作」，页面显示中文，搜索和排查仍能对上审计表。 */
export const ACTION_LABEL = {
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
  "family.elder_code": "生成家属绑定码",
  "family.claim": "家属扫码绑定",
  "family.reissue": "重新生成邀请",
  "family.revoke": "解除家属绑定",
  "kiosk.paircode": "生成配对码",
  "kiosk.remove": "解除设备绑定",
};

const OUTBOX_LABEL = { queued: "待发", sent: "已送达", failed: "失败" };

export const CHANNEL_LABEL = { console: "仅记录，不发出", webhook: "Webhook 网关" };

export const OUTBOX_PILL = { queued: "amber", sent: "green", failed: "red" };


export function num(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) ? n : (fallback == null ? 0 : fallback);
}

export function pill(label, tone) {
  return '<span class="pill' + (tone ? " " + tone : "") + '">' + esc(label) + "</span>";
}

export function dash(value) {
  return value == null || value === "" ? '<span class="muted">—</span>' : esc(value);
}

export function when(value) {
  if (!value) return "—";
  const text = String(value);
  const m = text.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (!m) return text;
  return m[2] + "-" + m[3] + " " + m[4] + ":" + m[5];
}

export function clockText(date) {
  const d = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(d.getTime())) return "—";
  return [d.getHours(), d.getMinutes(), d.getSeconds()]
    .map((n) => String(n).padStart(2, "0")).join(":");
}

export function byText(name, id) {
  const label = esc(name || "—");
  if (!id) return label;
  return label + ' <span class="a-pid">' + esc(id) + "</span>";
}

export function bedLabel(bed) {
  return bed ? bed + " 床" : "未指定床位";
}

export function careTitle(v) {
  const total = num((v && v.careTotal) || 0, 0);
  const shown = num((v && v.careShown) || 0, 0);
  if (!total || shown >= total) return "护理记录记了什么";
  return "护理记录记了什么（最近 " + shown + " 条，共 " + total + " 条）";
}

export function shiftTone(state) {
  const s = String(state || "");
  if (s === "已确认" || s === "已交接") return "green";
  if (s.indexOf("待确认") >= 0 || s.indexOf("交接中") >= 0) return "amber";
  return "";
}

export function outboxState(row) {
  if (row.status === "queued" && Number(row.attempts) > 0) return "重试中";
  return OUTBOX_LABEL[row.status] || row.status || "—";
}

export function optionalMark(o) {
  return o.optional ? ' <span class="a-opt">选填</span>' : "";
}

export function helpText(o) {
  return o.help ? '<span class="help">' + esc(o.help) + "</span>" : "";
}

export function usernameOk(value) {
  return /^[a-z0-9][a-z0-9._-]{2,39}$/.test(value);
}

export function passwordOk(value) {
  return value.length >= 8 && value.length <= 128 && /[A-Za-z]/.test(value) && /\d/.test(value);
}

let idSeq = 0;   // 表单控件的自增 id，只在本模块用
export function nextId() {
  idSeq += 1;
  return "a-f" + idSeq;
}

export function missingRow() {
  toast("这条记录已经不在当前名册里，点「刷新」再看", "err");
}

