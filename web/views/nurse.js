/* 护理端 / 替班端：同一个模块，两种岗位。
     护理员（nurse）：班次条 → 四格 → 排队 → 花名册 / 交班对话；交接单逐条可改可删。
     替班（relief）：交接单概要、每位老人画像、问一句、确认接班。
   数据只读 store.view，动作只走 store.act；语音只上传 /api/asr。
   页面整体重渲染，但用户正在输入框里打字时跳过；自己发起的动作例外（否则回包不显示）。 */
import { store } from "../lib/store.js";
import { get, post, postBytes } from "../lib/api.js";
import { esc } from "../lib/dom.js";
import { toast, confirmBox, ask as askBox } from "../lib/ui.js";
import { Rec } from "../lib/recorder.js";

const KIND_LABEL = { risk: "风险", med: "用药", call: "呼叫", pending: "待确认", task: "待办" };
const KIND_PILL = { risk: "red", med: "red", call: "red", pending: "amber", task: "" };
const ITEM_LABEL = {
  anomaly: "观察", todo: "下一班执行", advice: "系统建议 · 行为级",
  miss: "缺项", fact: "档案", note: "备注",
};
const NOTE_KINDS = [["meal", "吃饭"], ["vital", "体征"], ["rest", "休息"], ["act", "活动"], ["talk", "说话"]];
const PILL_COLORS = new Set(["red", "amber", "green", "blue", "clay"]);

function asList(value) { return Array.isArray(value) ? value : []; }

function num(value) {
  const n = typeof value === "number" ? value : parseFloat(value);
  return Number.isFinite(n) ? n : 0;
}

function textOf(value) { return value == null ? "" : String(value); }

function dash(value) {
  const text = textOf(value).trim();
  return text || "—";
}

function metaBits(reason, shift) {
  const out = [];
  const why = textOf(reason).trim();
  const duty = textOf(shift).trim();
  if (why) out.push(why);
  if (duty && !why.includes(duty)) out.push(duty);
  return out;
}

function pill(label, color) {
  const tone = PILL_COLORS.has(color) ? " " + color : "";
  return '<span class="pill' + tone + '">' + esc(label) + "</span>";
}

function normItem(raw) {
  if (typeof raw === "string") return { t: raw, k: "anomaly", src: "nurse" };
  if (!raw || typeof raw !== "object") return { t: textOf(raw), k: "note", src: "nurse" };
  return { t: textOf(raw.t), k: raw.k || "note", src: raw.src || "nurse",
           by: raw.by || "", byId: raw.byId || "", at: raw.at || "" };
}

function itemBadge(item) {
  if (item.src === "补录") {
    // 事后补的，必须当场标出来：不然下一班以为这是签字时看到的那份。
    return pill("补录 " + [item.by, item.at].filter(Boolean).join(" "), "clay");
  }
  if (item.k === "advice") return pill(ITEM_LABEL.advice, "amber");
  if (item.k === "miss") return pill(ITEM_LABEL.miss, "red");
  if (item.k === "todo") return pill(ITEM_LABEL.todo, "amber");
  if (item.k === "anomaly") return pill(ITEM_LABEL.anomaly, "");
  if (item.k === "fact") return pill(ITEM_LABEL.fact, "");
  return "";
}

function kindLabel(kind) { return KIND_LABEL[kind] || KIND_LABEL.task; }

function bedOf(label) {
  const hit = /(\d+)\s*床/.exec(textOf(label));
  return hit ? Number(hit[1]) : null;
}

function residentOf(view, bed) {
  const target = num(bed);
  return asList(view && view.residents).find((row) => row && num(row.bed) === target) || null;
}

function activeBedOf(view) {
  const slots = (view && view.nurse && view.nurse.slots) || {};
  const direct = bedOf(slots.bed);
  if (direct) return direct;
  const summary = view && view.summary ? view.summary : {};
  return num(summary.total) === 1 ? num(asList(view.residents)[0] && view.residents[0].bed) : null;
}

function line(value) { return '<span class="n-ln">' + esc(value) + "</span>"; }

function wait(label, cls) {
  return '<span class="n-wait' + (cls ? " " + cls : "") + '">' + esc(label) + "</span>";
}

function slotCell(label, inner, opts) {
  const o = opts || {};
  const cls = ["n-slot-v", o.on ? "n-on" : "", o.miss ? "n-miss" : "", o.pop ? "n-pop" : ""]
    .filter(Boolean).join(" ");
  return '<div class="n-slot"><div class="n-slot-l">' + esc(label) + "</div>" +
    '<div class="' + cls + '">' + inner + "</div></div>";
}

function noteKindLabel(kind) {
  const hit = NOTE_KINDS.find((x) => x[0] === kind);
  return hit ? hit[1] : NOTE_KINDS[NOTE_KINDS.length - 1][1];
}

/* ───────────────────────── 班次条 / 紧急项 ───────────────────────── */

function shiftBar(view) {
  const shift = (view && view.shift) || {};
  const summary = (view && view.summary) || {};
  const total = num(summary.total) || asList(view && view.residents).length;
  const done = num(summary.done);
  const remaining = num(summary.remaining);

  const relief = view && view.role === "relief";
  const reliefNeedsConfirm = !!(view && view.confirm && view.confirm.needed);
  let state;
  if (shift.confirmed) state = pill("已确认接班", "green");
  else if (!total) state = pill("本班没有名册", "");
  else if (relief) state = reliefNeedsConfirm ? pill("待我确认", "amber") : pill("等待交班", "");
  else if (remaining > 0) state = pill("交接中 " + done + "/" + total, "clay");
  else state = pill("本班已交完 · 待确认", "amber");

  const seen = num((view && view.nurse && view.nurse.seenItems) || (view && view.confirm && view.confirm.seen));
  // 名字给人看，工号给系统认人：同名的人靠工号才分得开。
  const confirmedLine = shift.confirmed
    ? "由 " + dash(shift.confirmedBy) + (shift.confirmedById ? " " + esc(shift.confirmedById) : "") +
      " 在 " + dash(shift.confirmedAt) + " 确认" +
      (seen ? " · 看到 " + seen + " 项" : "")
    : (relief
      ? "确认后记录谁、几点、看到几张单、几条"
      : "接班确认由替班在替班端完成，交班的人不能代签");

  const areaLine = areaText(view && view.area);
  // 右格讲「交给谁」：不止交接时刻，把下一班的上下班时间也说全，
  // 夜里接班的人才知道这一班到几点结束。
  const nextName = dash(shift.nextName || shift.handoverTo);
  const nextRange = shift.nextFrom && shift.nextTo
    ? esc(shift.nextFrom) + "–" + esc(shift.nextTo)
    : esc(dash(shift.handoverAt));
  return '<section class="n-shift" aria-label="班次">' +
    '<div class="n-shift-main">' +
      '<div class="n-si"><b>' + esc(dash(shift.name)) + " " +
        esc(dash(shift.from)) + "–" + esc(dash(shift.to)) + "</b></div>" +
      '<div class="n-si"><b>' + esc(dash(shift.date)) + "</b></div>" +
      '<div class="n-si"><b>' + esc(nextName) + " " + nextRange + "</b></div>" +
    "</div>" +
    '<div class="n-shift-side">' +
      '<span class="n-clock" title="服务端时间">' + esc(dash(view && view.clock)) + "</span>" +
      state +
    "</div>" +
    (areaLine
      ? '<div class="n-area" title="今天的在岗范围"><span class="n-area-k">工作区</span>' +
        '<span class="n-area-v">' + esc(areaLine) + "</span></div>"
      : "") +
  "</section>";
}

/* 工作区：A1 号楼 2 楼 · A12001–A12015。
   服务端算好给什么就显示什么；没配楼层就不显示，绝不硬编。
   房间数（一层 15 间）不进这一行——这一行只说「我在哪一片」。 */
function areaText(area) {
  if (!area) return "";
  if (area.label) return String(area.label).replace(/\s*（[^）]*）\s*$/, "");
  const parts = [];
  if (area.building) parts.push(area.building + " 号楼");
  if (area.floorNo) parts.push(area.floorNo + " 楼");
  let line = parts.join(" ");
  if (area.roomFrom && area.roomTo) {
    line += (line ? " · " : "") + area.roomFrom + "–" + area.roomTo;
  }
  return line;
}

function alertStrip(view) {
  const list = asList(view && view.alert).filter((item) => item && !item.closed);
  if (!list.length) return "";
  const first = list[0];
  const sub = metaBits(first.reason, first.shift)
    .concat(list.length > 1 ? ["另有 " + (list.length - 1) + " 项"] : [])
    .join(" · ");
  return '<section class="n-alert" role="alert">' +
    '<div class="n-alert-main">' +
      '<div class="n-alert-line"><span class="n-alert-tag">紧急</span><b>' + esc(first.text) + "</b></div>" +
      (sub ? '<div class="n-alert-sub">' + esc(sub) + "</div>" : "") +
    "</div>" +
    '<div class="n-alert-actions">' +
      '<button type="button" class="btn sm n-alert-btn" data-n-act="close-open" ' +
        'data-n-id="' + esc(first.id) + '" data-n-open-kind="' + esc(first.kind || "task") + '">处理</button>' +
    "</div>" +
  "</section>";
}

/* ───────────────────────── 护理员：四格 / 排队 / 花名册 ───────────────────────── */

function currentPanel(view) {
  const nurse = (view && view.nurse) || {};
  const slots = nurse.slots || {};
  const residents = asList(view && view.residents);
  const empty = residents.length === 0;
  const anomalies = asList(slots.anomaly).map(textOf).filter(Boolean);
  const bedText = textOf(slots.bed);
  const doneText = textOf(slots.done);
  const todoText = textOf(slots.todo);
  const step = num(nurse.step);
  const just = asList(nurse.justFilled);
  const progress = [bedText, anomalies.length, doneText, todoText].filter(Boolean).length;

  const s1 = slotCell("① 几号床", bedText ? line(bedText) : wait(empty ? "—" : "等你说"), {
    on: !!bedText, pop: just.includes("s1"),
  });
  const s2 = slotCell("② 什么异常", anomalies.length
    ? anomalies.map(line).join("")
    : wait(empty ? "—" : "等你说"), {
    on: anomalies.length > 0, pop: just.includes("s2"),
  });
  const s3 = slotCell("③ 已经做了什么", doneText ? line(doneText) : wait(empty ? "—" : "等你说"), {
    on: !!doneText, pop: just.includes("s3"),
  });

  let s4;
  if (todoText) s4 = slotCell("④ 要你跟什么", line(todoText), { on: true, pop: just.includes("s4") });
  else if (step === 0) s4 = slotCell("④ 要你跟什么", wait(empty ? "—" : "等你说"), {});
  else {
    s4 = slotCell("④ 要你跟什么",
      wait(nurse.skipped ? "未确认（已跳过）" : "还没交代", "n-miss-line"), { miss: true });
  }

  const tags = [];
  if (nurse.tag) tags.push(pill("九防：" + textOf(nurse.tag), "red"));
  if (nurse.gate) tags.push(pill("九防规则已触发", "amber"));
  if (nurse.draft) tags.push(pill("待补录", "amber"));
  asList(nurse.side).map(textOf).filter(Boolean).forEach((note) => tags.push(pill(note, "green")));
  const multi = asList(nurse.multi).map(textOf).filter(Boolean);
  if (multi.length) tags.push(pill("这段还提到 " + multi.join("、") + "，请另起一次", "amber"));

  return '<section class="n-panel" aria-label="当前在交的老人">' +
    '<header class="n-panel-h"><h3>当前在交</h3><span class="n-sub">' +
      (empty ? "名册为空" : esc(textOf(nurse.bedLabel) || "未指定床位") + " · 四格 " + progress + "/4") +
    "</span></header>" +
    (empty
      ? '<div class="n-inline-empty">本班名册还是空的。等院长在「看板与名册」里加上老人，这里才有可交的人。</div>'
      : "") +
    '<div class="n-slots">' + s1 + s2 + s3 + s4 + "</div>" +
    (tags.length ? '<div class="n-tagrow">' + tags.join("") + "</div>" : "") +
  "</section>";
}

function queuePanel(view) {
  const list = asList(view && view.queue);
  const residents = asList(view && view.residents);
  const summary = (view && view.summary) || {};
  const total = num(summary.total) || residents.length;
  const allDone = total > 0 && num(summary.done) >= total;

  let emptyText;
  if (!residents.length) emptyText = "名册里还没有老人，暂时没有人可交。";
  else if (allDone) emptyText = "本班 " + total + " 位都已经交过了。";
  else emptyText = "排队里没有别人了；当前这位还在手上。";

  return '<section class="n-panel" aria-label="待交班队列">' +
    '<header class="n-panel-h"><h3>排队</h3><span class="n-sub">' +
      (list.length ? list.length + " 位待交" : "没有待交的人") + "</span></header>" +
    (list.length
      ? '<div class="n-queue-line">' + list.map((row) => (
          '<span class="n-queue-chip" data-st="' + esc(row.status === "待补录" ? "待补录" : "待交班") + '">' +
            "<b>" + esc(num(row.bed)) + " 床</b> " + esc(dash(row.name)) +
            "<em>" + esc(row.status === "待补录" ? "待补录" : "待交班") + "</em>" +
          "</span>"
        )).join("") + "</div>"
      : '<div class="n-emptyline">' + esc(emptyText) + "</div>") +
    '<button type="button" class="btn n-next" data-n-act="next"' +
      (list.length ? "" : " disabled") + ">" +
      (list.length ? "交下一位 →" : "没有待交") +
    "</button>" +
  "</section>";
}

function rosterPanel(view) {
  const rows = asList(view && view.residents);
  const changed = num((view && view.summary ? view.summary.changed : 0));

  return '<section class="n-panel" aria-label="本班花名册">' +
    '<header class="n-panel-h"><h3>本班花名册</h3><span class="n-sub">' +
      rows.length + " 位" + (changed ? " · 有变化 " + changed + " 位" : "") + "</span></header>" +
    (rows.length
      ? '<ul class="n-roster-grid">' + rows.map((row) => {
          const status = textOf(row.status) || "待交班";
          const meta = [];
          if (textOf(row.age)) meta.push(textOf(row.age) + " 岁");
          if (textOf(row.tag)) meta.push(textOf(row.tag));
          if (textOf(row.room)) meta.push(textOf(row.room));
          return '<li class="n-res" data-st="' + esc(status) + '">' +
            '<div class="n-res-top"><b>' + esc(num(row.bed)) + " 床 · " + esc(dash(row.name)) + "</b>" +
              '<span class="n-res-st">' + esc(status) + "</span></div>" +
            '<div class="n-res-meta">' + esc(meta.length ? meta.join(" · ") : "档案未填") + "</div>" +
          "</li>";
        }).join("") + "</ul>"
      : '<div class="empty n-empty"><b>还没有老人档案</b>院长添加名册后，这里会显示本班的人。</div>') +
  "</section>";
}

/* ───────────────────────── 护理员：对话 / 输入 / 语音 ───────────────────────── */

function bubbles(view, ui) {
  const dialog = asList(view && view.nurse && view.nurse.dialog);
  return dialog.map((message) => {
    if (!message || typeof message !== "object") return "";
    if (message.who === "nurse") {
      return '<div class="n-b n-b-nurse"><small>' + esc(ui.meName) + "</small>" +
        esc(message.text) + "</div>";
    }
    return '<div class="n-b n-b-sys"><small>' + esc(message.sub || "接班") + "</small>" +
      esc(message.text) + "</div>";
  }).join("");
}

function dialogMeta(nurse, count) {
  const bits = [];
  if (count) bits.push(count + " 句");
  if (nurse.engine === "agent") bits.push("智能体理解");
  else if (nurse.engine === "rule") bits.push("规则抽取");
  return bits.join(" · ") || "还没开始";
}

function dialogEmpty(view) {
  const nurse = (view && view.nurse) || {};
  if (!asList(view && view.residents).length) {
    return '<div class="n-chat-empty"><b>名册还是空的</b>院长添加老人档案后，这里才有可交的人。</div>';
  }
  if (nurse.sheet) {
    return '<div class="n-chat-empty"><b>这一位已经交过了</b>再说一句会补进原来的交接单；也可以按「交下一位」。</div>';
  }
  return '<div class="n-chat-empty"><b>她只需要说话</b>不用组织语言，也不用先填表。漏掉的，系统会单独问一句。</div>';
}

function draftPanel(ui) {
  if (ui.draft == null) return "";
  return '<div class="n-draft">' +
    '<label class="n-draft-lab" for="nDraftIn">听到的是这句，对吗？不对就直接改</label>' +
    '<form class="n-draft-row" data-n-form="draft">' +
      '<input id="nDraftIn" name="text" data-n-focus="draft" value="' + esc(ui.draft) + '" ' +
        'autocomplete="off" enterkeyhint="send" aria-label="转写结果">' +
      '<button class="btn sm" type="submit">对，入表</button>' +
      '<button class="btn ghost sm" type="button" data-n-act="draft-no">重说</button>' +
    "</form>" +
  "</div>";
}

function micClass(ui) {
  return ["n-mic",
    ui.micState === "rec" ? "n-rec" : "",
    ui.micState === "starting" || ui.micState === "busy" ? "n-busy" : "",
    ui.asrOff || !Rec.supported ? "n-off" : ""].filter(Boolean).join(" ");
}

function micLabel(ui) {
  if (!Rec.supported) return "用键盘输入";
  if (ui.asrOff) return "语音未配置 · 用键盘";
  if (ui.micState === "rec") return "松手结束";
  if (ui.micState === "starting") return "准备中…";
  if (ui.micState === "busy") return "转写中…";
  return "按住说话";
}

function micNote(ui) {
  if (!Rec.supported) return Rec.why + " 先用下方键盘输入。";
  if (ui.asrOff) {
    const reason = ui.asrNote || "语音未配置";
    return /键盘/.test(reason) ? reason : reason + "；请用键盘输入。";
  }
  if (ui.micState === "rec") return "在听……松手结束。";
  if (ui.micState === "starting") return "正在打开麦克风…";
  if (ui.micState === "busy") return "正在转写，稍等。";
  return "按住说话，松手转写；听不清或没配置语音时，直接用键盘。";
}

function voiceRow(view, ui) {
  const step = num(view && view.nurse && view.nurse.step);
  return '<div class="n-voice">' +
    '<button type="button" class="' + micClass(ui) + '" data-n-mic aria-label="按住说话，松手转写" ' +
      'aria-pressed="' + (ui.micState === "rec" ? "true" : "false") + '">' +
      '<span class="n-mic-o" aria-hidden="true"></span>' +
      "<span data-n-mic-label>" + esc(micLabel(ui)) + "</span>" +
    "</button>" +
    (step === 1 ? '<button type="button" class="n-skip" data-n-act="skip">跳过追问</button>' : "") +
    "</div>" +
    '<div class="n-micnote" data-n-micnote>' + esc(micNote(ui)) + "</div>";
}

/* ───────────────────────── 拍照记一餐 ─────────────────────────
   相机是这一屏的第三种输入：麦克风是「她说的」，键盘是「她打的」，
   相机是「她看见的」。三种都落成同一种记录，只是拍照这条要先给她看一眼
   ——模型认菜，人认份量。

   三个刻意的取舍：
     1. **图不上传第二遍、也不落盘**：服务端认完就丢，只把结构化结果回给她。
     2. **吃了多少由人选**：照片证明不了盘子里剩了多少。
     3. 没配视觉模型 / 认不出来，都不是死路 —— 切成手填，记录照样记。 */

const MEAL_SLOTS = ["早餐", "午餐", "晚餐", "加餐"];
const MEAL_EATEN = ["全部", "大半", "少量", "没吃"];
const MEAL_RATIO = [1, 0.7, 0.3, 0];
const MEAL_KIND = {
  staple: "谷薯", protein: "肉蛋鱼豆", veg: "蔬菜", fruit: "水果", dairy: "奶类",
  fat: "油脂", soup: "汤", drink: "饮料", snack: "点心", other: "其他",
};

function mealSlotNow() {
  const hour = new Date().getHours();
  return hour < 10 ? 0 : hour < 15 ? 1 : hour < 21 ? 2 : 3;
}

function mealBedLabel(bed) {
  const row = residentOf(store.view, bed);
  return num(bed) + " 床" + (row && row.name ? " · " + textOf(row.name) : "");
}

function mealTotals(items, eaten) {
  const ratio = MEAL_RATIO[eaten] == null ? 1 : MEAL_RATIO[eaten];
  const sum = (key) => Math.round(
    (items || []).reduce((acc, it) => acc + (num(it[key]) * num(it.grams)) / 100, 0) * ratio
  );
  return { kcal: sum("kcal100"), protein: sum("protein100"), carb: sum("carb100"), fat: sum("fat100") };
}

/* 压到最长边 1280、JPEG 82：一般 150–250 KB，手机流量和模型那边都划算。
   顺带把 EXIF 一并重编码掉——不是额外做的防护，是 canvas 重画的副产品。 */
function shrinkImage(file, maxSide) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      try {
        const w0 = img.naturalWidth || 0;
        const h0 = img.naturalHeight || 0;
        if (!w0 || !h0) { reject(new Error("empty")); return; }
        const scale = Math.min(1, (maxSide || 1280) / Math.max(w0, h0));
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(w0 * scale));
        canvas.height = Math.max(1, Math.round(h0 * scale));
        const ctx = canvas.getContext("2d");
        if (!ctx) { reject(new Error("no canvas")); return; }
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("encode"))),
                      "image/jpeg", 0.82);
      } catch (err) { reject(err); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("decode")); };
    img.src = url;
  });
}

function mealItemRow(item, index) {  const kcal = Math.round((num(item.kcal100) * num(item.grams)) / 100);
  return '<li class="n-meal-item">' +
    '<span class="n-meal-name">' + esc(textOf(item.name)) +
      (MEAL_KIND[item.kind] ? "<i>" + esc(MEAL_KIND[item.kind]) + "</i>" : "") + "</span>" +
    '<span class="n-meal-g">' +
      '<button type="button" class="n-meal-step" data-n-act="meal-step" data-n-i="' + index +
        '" data-n-d="-10" aria-label="减十克">−</button>' +
      '<input type="number" inputmode="numeric" data-n-grams="' + index + '" value="' + num(item.grams) +
        '" min="5" max="3000" step="10" aria-label="多少克">' +
      '<button type="button" class="n-meal-step" data-n-act="meal-step" data-n-i="' + index +
        '" data-n-d="10" aria-label="加十克">+</button>' +
    "</span>" +
    '<span class="n-meal-k">' + kcal + "<em>kcal</em></span>" +
    '<button type="button" class="n-meal-del" data-n-act="meal-del" data-n-i="' + index +
      '" aria-label="删掉这一道">删</button>' +
  "</li>";
}

function mealCard(ui) {
  const m = ui.meal;
  if (!m) return "";
  const head = '<header class="n-meal-h"><b>' + esc(m.bedLabel || "") + "</b>" +
    '<span class="n-meal-sub">' + esc(MEAL_SLOTS[mealSlotNow()]) +
      (m.engine === "vision" ? " · 照片认的，可以改" : " · 手填") + "</span>" +
    '<button type="button" class="n-meal-x" data-n-act="meal-cancel" aria-label="算了，不记这餐">×</button>' +
  "</header>";

  if (m.stage === "busy") {
    return '<div class="n-meal n-meal-busy" role="status" aria-live="polite">' + head +
      '<div class="n-meal-wait"><span class="n-meal-dot" aria-hidden="true"></span>正在看这张照片…</div>' +
    "</div>";
  }
  if (m.stage === "failed") {
    return '<div class="n-meal n-meal-failed">' + head +
      '<p class="n-meal-err">' + esc(m.error || "识别没成功") + "</p>" +
      '<div class="n-meal-acts">' +
        (m.blob ? '<button type="button" class="btn ghost sm" data-n-act="meal-retry">用这张再试</button>' : "") +
        '<button type="button" class="btn ghost sm" data-n-act="meal-manual">改成手填</button>' +
      "</div>" +
    "</div>";
  }

  const items = asList(m.items);
  const list = items.length
    ? '<ul class="n-meal-list">' + items.map(mealItemRow).join("") + "</ul>"
    : '<div class="n-meal-empty">没认出菜。写一句「午饭吃了半碗粥」也行。</div>';
  const t = mealTotals(items, m.eaten);
  const eats = MEAL_EATEN.map((label, i) =>
    '<button type="button" class="n-meal-eat-btn' + (m.eaten === i ? " n-on" : "") +
    '" data-n-act="meal-eaten" data-n-eaten="' + i + '" aria-pressed="' +
    (m.eaten === i ? "true" : "false") + '">' + label + "</button>"
  ).join("");

  return '<div class="n-meal">' + head + list +
    (items.length
      ? '<div class="n-meal-sum">约 <b>' + t.kcal + "</b> kcal · 蛋白 <b>" + t.protein +
        "</b> g · 碳水 <b>" + t.carb + "</b> g · 脂肪 <b>" + t.fat + "</b> g</div>"
      : "") +
    '<div class="n-meal-eat"><span>吃了多少</span><div class="n-meal-eats">' + eats + "</div></div>" +
    '<input class="n-meal-note" name="meal-note" data-n-meal-note value="' + esc(textOf(m.note)) +
      '" placeholder="补一句，例如「鱼刺多」（可不填）" maxlength="120" autocomplete="off">' +
    '<div class="n-meal-acts">' +
      '<button type="button" class="btn ghost sm" data-n-act="meal-cancel">算了</button>' +
      '<button type="button" class="btn" data-n-act="meal-save">记下这一餐</button>' +
    "</div>" +
  "</div>";
}

function lastMealLine(ui) {
  const m = ui.lastMeal;
  if (!m) return "";
  const tags = asList(m.tags).slice(0, 2).join(" · ");
  return '<div class="n-meal-done">已记下 · ' + esc(textOf(m.bedLabel)) + " " +
    esc(textOf(m.slotLabel)) + " · 约 " + num(m.kcal) + " kcal" +
    (tags ? " · " + esc(tags) : "") + "</div>";
}

function dock(view, ui) {
  const empty = asList(view && view.residents).length === 0;
  if (empty) {
    return '<div class="n-dock"><div class="n-dock-empty">名册里还没有老人，暂时不能交班。等院长添加档案后再来。</div></div>';
  }
  const nurse = (view && view.nurse) || {};
  const step = num(nurse.step);
  const placeholder = nurse.sheet ? "再补一句情况…" : step === 1 ? "回答上面那一句…" : "说说这位今天的情况…";
  return '<div class="n-dock">' + draftPanel(ui) +
    '<form class="n-sayform" data-n-form="say" autocomplete="off">' +
      '<input name="text" data-n-focus="say" placeholder="' + esc(placeholder) + '" ' +
        'autocomplete="off" spellcheck="false" enterkeyhint="send" aria-label="说一句交班内容">' +
      '<button class="n-cam" type="button" data-n-act="meal-shot" ' +
        'aria-label="拍一张餐盘，认出这一餐" title="拍照记一餐">拍照</button>' +
      '<button class="btn n-send" type="submit">发</button>' +
    "</form>" +
    voiceRow(view, ui) +
  "</div>";
}

function dialogPanel(view, ui) {
  const nurse = (view && view.nurse) || {};
  const messages = asList(nurse.dialog);
  return '<section class="n-panel n-dialog-panel" aria-label="交班对话">' +
    '<header class="n-panel-h"><h3>交班对话</h3><span class="n-sub">' +
      esc(dialogMeta(nurse, messages.length)) + "</span></header>" +
    '<div class="n-dialog" data-n-dialog>' +
      (messages.length ? bubbles(view, ui) : dialogEmpty(view)) +
    "</div>" +
    dock(view, ui) +
  "</section>";
}

/* ───────────────────────── 交接单 / 未闭合 / 护理记录 ───────────────────────── */

function sheetItem(raw, index, ui) {
  const item = normItem(raw);
  if (ui.editing === index) {
    return '<li class="n-item n-item-edit">' +
      '<form class="n-editform" data-n-form="edit" data-n-i="' + index + '">' +
        '<input name="text" data-n-focus="edit" value="' + esc(item.t) + '" ' +
          'autocomplete="off" enterkeyhint="done" aria-label="修改这一条">' +
        '<button class="btn sm" type="submit">存</button>' +
        '<button class="btn ghost sm" type="button" data-n-act="cancel-edit">取消</button>' +
      "</form>" +
      '<div class="n-hintx">清空后保存 = 删除这条</div>' +
    "</li>";
  }
  // 替班只读：改/删是交班的人的权限（nurse.edit），不在她这儿出现假的按钮
  const canEdit = !(ui && ui.readOnly);
  return '<li class="n-item' + (item.k === "miss" ? " n-miss" : "") + '">' +
    '<span class="n-item-t">' + esc(item.t) + "</span>" +
    itemBadge(item) +
    (canEdit ? '<span class="n-item-act">' +
      '<button type="button" class="n-icon" data-n-act="edit-item" data-n-i="' + index + '" ' +
        'title="改这一条" aria-label="改这一条">改</button>' +
      '<button type="button" class="n-icon n-icon-del" data-n-act="del-item" data-n-i="' + index + '" ' +
        'title="删除这一条" aria-label="删除这一条">删</button>' +
    "</span>" : "") +
  "</li>";
}

function bedTitle(handover) {
  if (textOf(handover && handover.bedLabel)) return textOf(handover.bedLabel);
  if (handover && handover.bed != null) return num(handover.bed) + " 床";
  return "未指定床位";
}

function sheetCard(handover, ui) {
  const items3 = asList(handover.items3);
  const items5 = asList(handover.items5);
  const missing = !!handover.todoMissing;
  const shift = handover.shift || {};
  const meta = [];
  if (textOf(shift.date)) meta.push(textOf(shift.date));
  if (textOf(shift.name)) meta.push(textOf(shift.name));
  if (textOf(shift.handoverTo)) meta.push("交给 " + textOf(shift.handoverTo));
  if (textOf(handover.by)) meta.push(textOf(handover.by));
  if (textOf(handover.at)) meta.push(textOf(handover.at));

  const done = textOf(handover.done3).trim();
  const side = asList(handover.side).map(textOf).filter(Boolean);

  return '<article class="n-sheet' + (missing ? " n-sheet-warn" : "") + '">' +
    '<header class="n-sheet-h">' +
      "<div><h3>" + esc(bedTitle(handover)) + "</h3>" +
        '<div class="n-sheet-meta">' + esc(meta.length ? meta.join(" · ") : "班次未记录") + "</div></div>" +
      '<div class="n-sheet-badges">' +
        (missing ? pill("④ 未确认", "red") : "") +
        '<span class="pill">' + (items3.length + items5.length) + " 条</span>" +
      "</div>" +
    "</header>" +
    '<ol class="n-items">' +
      (items3.length
        ? items3.map((raw, index) => sheetItem(raw, index, ui)).join("")
        : '<li class="n-item"><span class="n-item-t n-muted">交接单没有条目</span></li>') +
    "</ol>" +
    '<div class="n-sheet-done"><span class="n-k">已做</span><span>' +
      esc(done && done !== "—" ? done : "未填") + "</span></div>" +
    (items5.length
      ? '<div class="n-facts"><div class="n-k">长期事实 · 档案</div><ul>' +
          items5.map((raw) => "<li>" + esc(normItem(raw).t) + "</li>").join("") + "</ul></div>"
      : "") +
    (side.length
      ? '<div class="n-facts"><div class="n-k">另外记住的</div><ul>' +
          side.map((note) => "<li>" + esc(note) + "</li>").join("") + "</ul></div>"
      : "") +
    (missing
      ? '<p class="n-warnline">④「要你跟什么」还没交代。夜班会在单子上看到这个缺口。</p>'
      : "") +
  "</article>";
}

function otherSheets(rows) {
  return '<details class="n-fold"' + (rows.length <= 3 ? " open" : "") + ">" +
    "<summary>本班已交 " + rows.length + " 位 · 点开看摘要</summary>" +
    '<div class="n-fold-body">' + rows.map((row) => {
      const items = asList(row.items);
      return '<div class="n-sheet-row">' +
        '<div class="n-sheet-row-h"><b>' +
          esc(dash(row.bedLabel || (row.bed ? row.bed + " 床" : ""))) + "</b>" +
          "<span>" + esc([textOf(row.by), textOf(row.at)].filter(Boolean).join(" ") || "—") + "</span>" +
          (row.missing ? pill("④ 未确认", "red") : "") +
        "</div>" +
        (items.length
          ? '<ul class="n-mini-items">' + items.map((raw) => {
              const item = normItem(raw);
              return "<li>" + esc(item.t) + itemBadge(item) + "</li>";
            }).join("") + "</ul>"
          : '<div class="n-none">没有条目。</div>') +
      "</div>";
    }).join("") + "</div></details>";
}

function handoverSection(view, ui) {
  const handover = view && view.handover && typeof view.handover === "object" ? view.handover : null;
  const rows = asList(view && view.handovers);
  const items3 = handover ? asList(handover.items3) : [];
  if (ui.editing >= items3.length) ui.editing = -1;

  const residents = asList(view && view.residents);
  const queue = asList(view && view.queue);
  let emptyDetail = "还没有生成交接单。";
  if (!residents.length) emptyDetail = "本班名册是空的，还没有可生成的交接单。";
  else if (queue.length) emptyDetail = "还有 " + queue.length + " 位没交。交完一位，这里就会出现他的交接单。";
  else if (!handover) emptyDetail = "当前这位还没生成交接单；说一句或补录完后会出现在这里。";

  const others = rows.filter((row) => {
    if (!handover) return true;
    if (handover.bed == null && row.bed == null) return false;
    return String(row.bed) !== String(handover.bed);
  });

  const sub = handover
    ? bedTitle(handover) + " · " + (items3.length + asList(handover.items5).length) + " 条"
    : (rows.length ? "本班已交 " + rows.length + " 位 · " + num(view && view.count) + " 项" : "还没有生成");

  return '<section class="n-sec" id="nHandover" aria-label="交接单">' +
    '<header class="n-sec-h"><h2>交接单</h2><span class="n-sub">' + esc(sub) + "</span></header>" +
    '<div class="n-sec-body">' +
      (handover
        ? sheetCard(handover, ui)
        : '<div class="empty n-empty"><b>还没有交接单</b>' + esc(emptyDetail) + "</div>") +
      (others.length ? otherSheets(others) : "") +
    "</div>" +
  "</section>";
}

function aiKindClass(kind) {
  const k = textOf(kind);
  if (k === "九防" || k === "还欠" || k === "呼救" || k === "呼叫") return "n-ai-hot";
  if (k === "要你跟" || k === "待确认") return "n-ai-todo";
  if (k === "长期" || k === "档案") return "n-ai-fact";
  return "";
}

function aiSection(view, ui) {
  const ai = (ui && ui.ai) || {};
  const data = ai.data || null;
  const beds = asList(data && data.beds);
  const totals = (data && data.totals) || {};
  const asked = ai.ask || null;

  const sub = data
    ? [(data.engine === "model" ? "模型润色" : "规则总结"),
       num(totals.said) + " 条口述",
       (num(totals.records) ? num(totals.records) + " 条护理记录" : ""),
       num(totals.open) + " 项未闭合"].filter(Boolean).join(" · ")
    : (ai.error ? "没取到摘要" : "正在读今天的记录…");

  const body = beds.length
    ? '<ul class="n-ai-beds">' + beds.map((row) => {
        const points = asList(row.points);
        return '<li class="n-ai-bed">' +
          '<div class="n-ai-bed-h">' + esc(row.headline) +
            (num(row.openCount) ? pill("还欠 " + num(row.openCount) + " 项", "amber") : "") +
          "</div>" +
          '<ul class="n-ai-points">' + points.map((point) =>
            '<li class="' + aiKindClass(textOf(point.k)) + '"><b>' + esc(textOf(point.k) || "记录") + "</b>" +
              '<span class="n-ai-t">' + esc(textOf(point.t)) + "</span>" + aiRefs(asList(point.refs)) + "</li>").join("") +
          "</ul>" +
        "</li>";
      }).join("") + "</ul>"
    : '<div class="n-emptyline">' + (ai.loading ? "正在读…" : "今天还没有可总结的记录。先说一句，助手才有东西可读。") + "</div>";

  const answer = asked
    ? '<div class="n-ai-answer"><small>问：' + esc(asked.q) + "</small>" +
      '<div class="n-ai-answer-t' + (asked.empty ? " n-ai-empty" : "") + '">' + esc(asked.answer) + "</div>" +
      (asList(asked.points).length ? aiRefs(asked.points) : "") + "</div>"
    : "";

  return '<section class="n-sec" id="nAi" aria-label="交接助手">' +
    '<header class="n-sec-h"><h2>交接助手</h2><span class="n-sub">' + esc(sub) + "</span>" +
      '<button type="button" class="btn ghost sm" data-n-act="ai-refresh"' + (ai.loading ? " disabled" : "") + ">" +
      (ai.loading ? "读取中" : "重新总结") + "</button></header>" +
    '<div class="n-sec-body">' +
      '<div class="n-ai-note">这些句子全部来自今天的记录，每条都能点开看出处；记录里没有的，助手会说没有。</div>' +
      body + answer +
      '<form class="n-ai-form" data-n-form="ai" autocomplete="off">' +
        '<input name="q" data-n-focus="ai" placeholder="问一句，比如「3 床今晚要注意什么」" ' +
          'autocomplete="off" spellcheck="false" enterkeyhint="send" aria-label="问交接助手">' +
        '<button class="btn" type="submit"' + (ai.loading ? " disabled" : "") + ">问</button>" +
      "</form>" +
    "</div>" +
  "</section>";
}

function openSection(view) {
  const all = asList(view && view.open).filter((item) => item && typeof item === "object");
  const list = all.filter((item) => !item.closed);
  const closed = all.length - list.length;

  return '<section class="n-sec" aria-label="未闭合事项">' +
    '<header class="n-sec-h"><h2>未闭合事项</h2><span class="n-sub">' +
      list.length + " 项待处理" + (closed ? " · 已关 " + closed + " 项" : "") + "</span></header>" +
    '<div class="n-sec-body">' +
      (list.length
        ? '<ul class="n-open-list">' + list.map((item) => {
            const kind = textOf(item.kind) || "task";
            const bits = metaBits(item.reason, item.shift);
            const last = textOf(item.last) || (textOf(item.lastAt) ? textOf(item.lastAt).slice(11, 16) : "");
            if (last) bits.push("最后 " + last);
            const label = kind === "risk" || kind === "med"
              ? "填结果并关闭"
              : kind === "call" ? "已到床边" : "关闭";
            const btnKind = kind === "risk" || kind === "med" ? "danger" : (kind === "call" ? "" : "ghost");
            const btnClass = ["btn", "sm", btnKind].filter(Boolean).join(" ");
            return '<li class="n-open-item">' +
              pill(kindLabel(kind), KIND_PILL[kind] || "") +
              '<div class="n-open-main">' +
                '<div class="n-open-text">' + esc(item.text) + "</div>" +
                (bits.length ? '<div class="n-open-meta">' + esc(bits.join(" · ")) + "</div>" : "") +
              "</div>" +
              '<button type="button" class="' + btnClass + '" data-n-act="close-open" ' +
                'data-n-id="' + esc(item.id) + '" data-n-open-kind="' + esc(kind) + '">' + esc(label) + "</button>" +
            "</li>";
          }).join("") + "</ul>"
        : '<div class="n-emptyline">没有未闭合事项。</div>') +
    "</div>" +
  "</section>";
}

function noteSection(view, ui) {
  const residents = asList(view && view.residents);
  if (!residents.length) {
    return '<section class="n-sec" aria-label="护理记录">' +
      '<header class="n-sec-h"><h2>护理记录</h2><span class="n-sub">家属端的「今天怎么样」只看这里</span></header>' +
      '<div class="n-sec-body"><div class="empty n-empty"><b>没有可记的人</b>名册里还没有老人，暂时没有可记的对象。</div></div>' +
    "</section>";
  }

  const picked = ui.noteBed == null ? "" : String(ui.noteBed);
  const options = '<option value=""' + (picked ? "" : " selected") + ">选床位</option>" +
    residents.map((row) => {
      const value = String(num(row.bed));
      const label = num(row.bed) + " 床" + (textOf(row.name) ? " · " + textOf(row.name) : "");
      return '<option value="' + esc(value) + '"' + (picked === value ? " selected" : "") + ">" +
        esc(label) + "</option>";
    }).join("");

  const kinds = NOTE_KINDS.map(([kind, label]) =>
    '<button type="button" class="n-kind' + (ui.noteKind === kind ? " n-on" : "") + '" ' +
      'data-n-act="note-kind" data-n-kind="' + esc(kind) + '" aria-pressed="' +
      (ui.noteKind === kind ? "true" : "false") + '">' + esc(label) + "</button>"
  ).join("");

  return '<section class="n-sec" aria-label="护理记录">' +
    '<header class="n-sec-h"><h2>护理记录</h2><span class="n-sub">家属端的「今天怎么样」只看这里</span></header>' +
    '<div class="n-sec-body">' +
      '<form class="n-note-form" data-n-form="note" autocomplete="off">' +
        '<div class="n-note-grid">' +
          '<label class="n-field"><span class="n-k">哪一位</span>' +
            '<select name="bed" data-n-focus="note-bed">' + options + "</select></label>" +
          '<div class="n-field n-kindfield"><span class="n-k">记什么</span>' +
            '<div class="n-kindbar" role="group" aria-label="护理记录类型">' + kinds + "</div></div>" +
          '<label class="n-field n-note-text"><span class="n-k">写一句</span>' +
            '<textarea name="text" rows="2" data-n-focus="note-text" ' +
              'placeholder="例：午饭吃了半碗粥，说不想吃">' + esc(ui.noteDraft) + "</textarea></label>" +
          '<div class="n-note-actions"><button class="btn" type="submit">记一条</button></div>' +
        "</div>" +
      "</form>" +
      (ui.lastNote
        ? '<div class="okline n-lastnote">已记下 · ' + esc(num(ui.lastNote.bed)) + " 床 · " +
            esc(noteKindLabel(ui.lastNote.kind)) + "：" + esc(ui.lastNote.text) +
            (ui.lastNote.at ? " · " + esc(ui.lastNote.at) : "") + "</div>"
        : "") +
    "</div>" +
  "</section>";
}

/* ───────────────────────── 替班：概要 / 确认 / 画像 / 问句 ───────────────────────── */

function briefCard(view) {
  const brief = (view && view.brief) || {};
  const items = asList(brief.items);
  const beds = asList(brief.beds).map((bed) => num(bed) + " 床").join(" / ");

  return '<section class="n-rail-sec" aria-label="交接单概要">' +
    "<h4>交接单概要 <span>" + (brief.hasHandover ? num(brief.count) + " 张" : "还没交") + "</span></h4>" +
    (textOf(view && view.tag) ? '<div class="n-brief-tag">' + pill("九防：" + textOf(view.tag), "red") + "</div>" : "") +
    (brief.hasHandover
      ? '<div class="n-brief-meta">' +
          esc([textOf(brief.by), textOf(brief.at)].filter(Boolean).join(" ") || "记录人未标") +
          (brief.missing ? " " + pill("④ 未确认", "red") : "") +
        "</div>" +
        (beds ? '<div class="n-brief-beds">' + esc(beds) + "</div>" : "") +
        (items.length
          ? '<ul class="n-brief-items">' + items.map((raw) => {
              const item = normItem(raw);
              const bed = raw && raw.bed ? '<span class="n-brief-bed">' + esc(num(raw.bed)) + " 床</span>" : "";
              return "<li>" + bed + '<span class="n-brief-text">' + esc(item.t) + "</span>" +
                itemBadge(item) + "</li>";
            }).join("") + "</ul>"
          : '<p class="n-none">交接单没有条目。</p>')
      : '<p class="n-none">上一班还没生成交接单。现在能看的只有长期档案和未闭合事项。</p>') +
    '<div class="n-brief-foot">未闭合 ' + num(brief.openCount) + " · 待确认 " + num(brief.pending) +
      " · 老人问过 " + num(brief.asks) + "</div>" +
  "</section>";
}

function confirmCard(view) {
  const brief = (view && view.brief) || {};
  const confirm = (view && view.confirm) || {};

  if (!brief.hasHandover) {
    return '<section class="n-rail-sec n-confirm" aria-label="交接确认">' +
      "<h4>交接确认 <span>等交班</span></h4>" +
      '<p class="n-none">上一班还没交班，现在没有可接的东西。</p>' +
    "</section>";
  }

  if (!confirm.needed) {
    const seen = num(confirm.seen);
    return '<section class="n-rail-sec n-confirm" aria-label="交接确认">' +
      "<h4>交接确认 <span>已完成</span></h4>" +
      '<p class="okline">' + esc(dash(confirm.by)) + " 已确认 · " + esc(dash(confirm.at)) +
        (seen ? " · 看到 " + seen + " 项" : "") + "</p>" +
    "</section>";
  }

  const beds = asList(confirm.beds).map((bed) => num(bed) + " 床").join(" / ");
  return '<section class="n-rail-sec n-confirm" aria-label="交接确认">' +
    "<h4>交接确认 <span>待我确认</span></h4>" +
    "<p>" + num(confirm.count) + " 项" + (beds ? " · " + esc(beds) : "") + "，逐条看过再确认。</p>" +
    '<button type="button" class="btn block" data-n-act="confirm">确认接班</button>' +
    '<p class="n-note">会记录谁、几点、看到几张单、几条。交班的人不能替你签字。</p>' +
  "</section>";
}

function profileCard(view, bed, profile) {
  const info = residentOf(view, bed);
  const rows = asList(profile && profile.rows);
  const pending = asList(profile && profile.pending);
  const meta = [];
  if (info) {
    if (textOf(info.age)) meta.push(textOf(info.age) + " 岁");
    if (textOf(info.tag)) meta.push(textOf(info.tag));
    if (textOf(info.room)) meta.push(textOf(info.room));
  }

  return '<article class="n-prof">' +
    '<header class="n-prof-h"><b>' + esc(num(bed)) + " 床" +
      (info && textOf(info.name) ? " · " + esc(info.name) : "") + "</b>" +
      (meta.length ? "<span>" + esc(meta.join(" · ")) + "</span>" : "") +
    "</header>" +
    (textOf(profile && profile.sum) ? '<div class="n-prof-sum">' + esc(profile.sum) + "</div>" : "") +
    (rows.length
      ? rows.map((row) => (
          '<div class="n-prof-row"><div class="n-prof-t">' + esc(row.t) + "</div>" +
          '<div class="n-prof-m">' + (textOf(row.m) ? "<span>" + esc(row.m) + "</span>" : "") +
            asList(row.tags).map((tag) => {
              if (Array.isArray(tag)) return pill(textOf(tag[0]), textOf(tag[1]));
              return pill(textOf(tag), "");
            }).join("") +
          "</div></div>"
        )).join("")
      : '<div class="n-prof-note">这位老人还没有画像记录。</div>') +
    (textOf(profile && profile.note) ? '<div class="n-prof-note">' + esc(profile.note) + "</div>" : "") +
    pending.map((item) => '<div class="n-pend"><span class="n-q">?</span>待确认（不当事实用）：' +
      esc(item.text) + (textOf(item.conflict) || textOf(item.status)
        ? "<br><small>" + esc([textOf(item.conflict), textOf(item.status)].filter(Boolean).join(" · ")) +
          "</small>"
        : "") + "</div>").join("") +
  "</article>";
}

function profilesSection(view) {
  const profiles = view && view.profiles && typeof view.profiles === "object" ? view.profiles : {};
  const beds = Object.keys(profiles).sort((a, b) => (num(a) || 0) - (num(b) || 0));
  return '<section class="n-sec" aria-label="每位老人画像">' +
    '<header class="n-sec-h"><h2>每位老人</h2><span class="n-sub">' +
      beds.length + " 位 · 画像与长期事实</span></header>" +
    '<div class="n-prof-grid">' +
      (beds.length
        ? beds.map((bed) => profileCard(view, bed, profiles[bed])).join("")
        : '<div class="empty n-empty"><b>还没有老人档案</b>本班名册为空，暂时没有画像可看。</div>') +
    "</div>" +
  "</section>";
}

function reliefChat(view, ui) {
  const messages = asList(view && view.chat);
  if (!messages.length) {
    const brief = (view && view.brief) || {};
    const empty = asList(view && view.residents).length;
    let body;
    if (!empty) body = "<b>名册还是空的</b>暂时没有可以问的人。";
    else if (!brief.hasHandover) body = "<b>先看长期档案</b>上一班还没交班，现在只能问档案和未闭合事项。";
    else body = "<b>先看单，再问</b>问哪一位都行，说床号就行。";
    return '<div class="n-chat-empty">' + body + "</div>";
  }
  return messages.map((message) => {
    if (!message || typeof message !== "object") return "";
    if (message.profile != null) {
      const profile = view.profiles && view.profiles[String(message.profile)];
      return '<div class="n-b n-b-wide">' +
        (profile ? profileCard(view, message.profile, profile) : '<div class="n-none">这位老人的画像还没有数据。</div>') +
      "</div>";
    }
    if (message.who === "user") {
      return '<div class="n-b n-b-nurse"><small>' + esc(ui.meName) + "</small>" + esc(message.text) + "</div>";
    }
    const refs = asList(message.refs);
    return '<div class="n-b n-b-sys' + (message.ai ? " n-b-ai" : "") + '">' +
      "<small>" + esc(message.sub || (message.ai ? "交接助手" : "替班问询")) + "</small>" +
      esc(message.text) +
      (refs.length ? aiRefs(refs) : "") + "</div>";
  }).join("");
}

// 出处：几点、谁说的、原话。助手说的话点得回记录，才算数。
function aiRefs(points) {
  const rows = [];
  points.forEach((point) => {
    asList(point && point.refs).forEach((ref) => {
      if (!ref || !textOf(ref.text)) return;
      const meta = [textOf(ref.at), textOf(ref.who)].filter(Boolean).join(" · ");
      rows.push('<li><span class="n-ref-meta">' + esc(meta || "记录") + "</span>" +
        esc(textOf(ref.text)) + "</li>");
    });
  });
  if (!rows.length) return "";
  return '<details class="n-refs"><summary>' + rows.length + " 条出处</summary><ul>" +
    rows.join("") + "</ul></details>";
}

function reliefAskBar(view) {
  const residents = asList(view && view.residents);
  const beds = residents.map((row) => num(row.bed)).filter((bed) => bed > 0).slice(0, 4);
  const chips = beds.map((bed) =>
    '<button type="button" class="n-chip" data-n-act="ask-chip" data-n-text="' +
      esc(bed + " 床我要注意什么？") + '">' + esc(bed + " 床要注意什么？") + "</button>"
  ).join("");
  const disabled = residents.length ? "" : " disabled";
  const sample = beds.length ? beds[0] : 1;

  return '<div class="n-askbar">' +
    (chips ? '<div class="n-chips">' + chips + "</div>" : "") +
    '<form class="n-sayform" data-n-form="relief" autocomplete="off">' +
      '<input name="text" data-n-focus="relief" ' +
        'placeholder="' + esc(residents.length ? "说个床号问一句，比如「" + sample + " 床晚上怎么盯」" : "名册为空，暂时没有可问的人") + '" ' +
        'autocomplete="off" spellcheck="false" enterkeyhint="send" aria-label="问一句" ' +
        (residents.length ? "" : 'disabled aria-disabled="true"') + ">" +
      '<button class="btn" type="submit"' + disabled + ">问</button>" +
    "</form>" +
    '<div class="n-micnote">不对就直接说「不对，她女儿周五下午来」；改完会回读，家属手机上会出现待确认。</div>' +
  "</div>";
}

function reliefView(view, ui) {
  const brief = (view && view.brief) || {};
  return '<div class="n-view">' +
    shiftBar(view) + alertStrip(view) +
    '<div class="n-relief">' +
      '<section class="n-chat-panel" aria-label="替班问询">' +
        '<header class="n-panel-h"><h3>替班问询</h3><span class="n-sub">' +
          (brief.hasHandover ? "交接单 " + num(brief.count) + " 张" : "还没有交接单") + "</span></header>" +
        '<div class="n-chat" data-n-dialog>' + reliefChat(view, ui) + "</div>" +
        reliefAskBar(view) +
      "</section>" +
      '<aside class="n-rail">' + briefCard(view) + confirmCard(view) + "</aside>" +
    "</div>" +
    profilesSection(view) +
    openSection(view) +
  "</div>";
}

/* ───────────────────────── 视图挂载 ───────────────────────── */

function loadingHtml() {
  return '<div class="n-view"><div class="n-state n-loading">正在打开交接班…</div></div>';
}

function errorHtml(message) {
  return '<div class="n-view"><div class="n-state">' +
    '<div class="errline">' + esc(message || "视图没有加载出来") + "</div>" +
    '<button type="button" class="btn" data-n-act="reload">重试</button>' +
  "</div></div>";
}

export function mount(root) {
  let disposed = false;
  let off = null;
  let loadError = "";
  let scheduled = false;
  let pendingFocus = "";
  let lastPaneKey = "";
  let lastPersonLoading = false;
  let busy = false;
  let actDepth = 0;
  let releaseAttached = false;
  let micTimer = 0;

  const SIDE_KEY = "jieban.nurse.side";
  const SIDEW_KEY = "jieban.nurse.sidew";
  const SIDEW_DEFAULT = 292;
  const SIDEW_MIN = 220;
  const SIDEW_MAX = 460;
  function clampSideW(w) {
    return Math.max(SIDEW_MIN, Math.min(SIDEW_MAX, Math.round(w)));
  }
  function readSideW() {
    try {
      const v = parseInt(localStorage.getItem(SIDEW_KEY) || "", 10);
      return isFinite(v) ? clampSideW(v) : SIDEW_DEFAULT;
    } catch (exc) {
      return SIDEW_DEFAULT;
    }
  }
  let sideW = readSideW();

  function readSideOff() {
    try { return window.localStorage.getItem(SIDE_KEY) === "off"; } catch (err) { return false; }
  }

  function saveSideOff(off) {
    try { window.localStorage.setItem(SIDE_KEY, off ? "off" : "on"); } catch (err) { /* 无痕模式下存不了就只管这次 */ }
  }

  const ui = {
    meName: (store.me && store.me.name) || "我",
    editing: -1,
    draft: null,
    noteBed: undefined,
    noteBedPicked: false,
    noteKind: "act",
    noteDraft: "",
    lastNote: null,
    // 拍照记一餐：null = 没有正在编的卡片，否则 { stage, bed, items, eaten, … }
    meal: null,
    lastMeal: null,
    micState: "idle",
    asrOff: false,
    asrNote: "",
    micFor: "",
    holding: false,
    ai: { loading: false, data: null, error: "", ask: null },
    // 左边几块：日历 / 花名册 / 交接单（护理员还有主界面）。tab 决定右边显示哪一块。
    // 空串表示「还没定」：护理员落到主界面，替班落到交接单——替班进门先看单。
    tab: "",
    // 侧栏收起后右栏占满；状态记在 localStorage，刷新还认得
    sideOff: readSideOff(),
    pick: null,
    recordDraft: "",
    collectBusy: false,
    roster: { q: "" },
    cal: { month: "", days: {}, loading: false, open: false },
    day: null,
    // 花名册点进来的一位：哪个人、哪一天、那天的记录与助手整理
    person: { bed: null, date: null, loading: false, error: "", data: null, busy: false },
  };

  async function loadAi(force) {
    if (ui.ai.loading) return;
    if (ui.ai.data && !force) return;
    ui.ai.loading = true;
    ui.ai.error = "";
    render();
    try {
      const data = await get("/api/ai/summary");
      ui.ai.data = data.ai || null;
    } catch (err) {
      ui.ai.error = (err && err.message) || "摘要没取到";
    } finally {
      ui.ai.loading = false;
      render();
    }
  }

  async function askAi(question) {
    const q = textOf(question).trim();
    if (!q) return;
    const bed = activeBedOf(store.view);
    ui.ai.loading = true;
    render();
    try {
      const data = await post("/api/ai/ask", { q, bed: bed || null });
      const reply = (data && data.reply) || {};
      ui.ai.ask = { q, answer: textOf(reply.answer), points: asList(reply.points),
                    empty: !!reply.empty, engine: textOf(reply.engine) };
    } catch (err) {
      ui.ai.ask = { q, answer: (err && err.message) || "助手没答上来", points: [], empty: true };
    } finally {
      ui.ai.loading = false;
      render();
    }
  }

  /* 日历：一个月有记录的日子先在左边标点，点进去再拉那天。 */
  async function loadCal(month) {
    const target = month || ui.cal.month || monthOf(todayIso());
    if (ui.cal.loading && ui.cal.month === target) return;
    ui.cal.month = target;
    ui.cal.loading = true;
    render();
    try {
      const data = await get("/api/calendar?month=" + encodeURIComponent(target));
      if (ui.cal.month === target) ui.cal.days = (data && data.days) || {};
    } catch (err) {
      toast((err && err.message) || "日历没读出来", "err");
    } finally {
      ui.cal.loading = false;
      render();
    }
  }

  /* 点某一天：右边整页换成那天的记录 + 助手整理。 */
  async function loadDay(date) {
    const day = date || todayIso();
    ui.tab = "day";
    ui.cal.open = true;
    ui.day = { date: day, loading: true, records: {}, ai: null, error: "" };
    render();
    try {
      const data = await get("/api/day?date=" + encodeURIComponent(day));
      if (!ui.day || ui.day.date !== day) return;
      ui.day = { date: day, loading: false, error: "",
                 records: (data && data.records) || {}, ai: (data && data.ai) || null };
      const m = monthOf(day);
      if (ui.cal.month !== m) { ui.cal.month = m; loadCal(m); }
      else if (!(ui.cal.days || {})[day]) loadCal(m);
    } catch (err) {
      if (ui.day && ui.day.date === day) {
        ui.day.loading = false;
        ui.day.error = (err && err.message) || "那天的记录没读出来";
      }
    } finally {
      render();
    }
  }

  /* 在花名册里点一个人：带回主界面，输入栏直接对着她。 */
  function pickPerson(bed) {
    const n = num(bed);
    if (!n) return;
    ui.pick = n;
    ui.tab = "home";
    pendingFocus = "record";
    render();
  }

  /* 主界面输入栏：只做「收进来 + 拆成条目」，不改交接单、不建风险。 */
  async function submitRecord(form) {
    const ta = form.querySelector('textarea[name="text"]');
    const text = textOf(ta ? ta.value : "").trim();
    const bed = num(form.querySelector("[data-n-record-bed]") && form.querySelector("[data-n-record-bed]").getAttribute("data-n-record-bed"));
    if (!bed) {
      toast("先在左栏点一个人", "err");
      return;
    }
    if (!text) {
      toast("说一句再记", "err");
      if (ta) ta.focus();
      return;
    }
    if (ui.collectBusy) return;
    ui.collectBusy = true;
    render();
    try {
      const data = await post("/api/act", { action: "nurse.record", bed, text });
      ui.recordDraft = "";
      ui.pick = bed;
      if (store.setView && data && data.view) store.setView(data.view);
      toast("记下了", "ok");
      if (data && data.view && data.view.collect) ui.ai.data = null;
    } catch (err) {
      toast((err && err.message) || "没记上", "err");
    } finally {
      ui.collectBusy = false;
      render();
    }
  }

  function roleIsRelief() {
    const view = store.view;
    if (view && view.role) return view.role === "relief";
    return !!(store.me && store.me.role === "relief");
  }

  function schedule() {
    if (disposed || scheduled) return;
    scheduled = true;
    queueMicrotask(() => {
      scheduled = false;
      if (!disposed) render();
    });
  }

  function onView() {
    if (disposed) return;
    if (actDepth > 0) return;
    if (ui.micState !== "idle") return;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    if (active && active.tagName === "SELECT") return;
    if (store.isTyping()) return;
    schedule();
  }

  function focusByKey(key, selStart, selEnd) {
    if (!key) return;
    const nodes = root.querySelectorAll("[data-n-focus]");
    for (const node of nodes) {
      if (node.getAttribute("data-n-focus") !== key) continue;
      try { node.focus({ preventScroll: true }); } catch (exc) { try { node.focus(); } catch (exc2) { /* noop */ } }
      if (typeof node.setSelectionRange === "function" && selStart != null) {
        try { node.setSelectionRange(selStart, selEnd == null ? selStart : selEnd); } catch (exc) { /* noop */ }
      }
      return;
    }
  }

  function paneKeyOf(ui) {
    if (ui.tab === "person") return "person:" + num(ui.person && ui.person.bed);
    return ui.tab || "home";
  }

  function render() {
    if (disposed) return;
    const view = store.view;

    if (!view) {
      root.innerHTML = loadError ? errorHtml(loadError) : loadingHtml();
      return;
    }
    loadError = "";

    if (!ui.noteBedPicked && view.role !== "relief") {
      const bed = activeBedOf(view);
      const rows = asList(view.residents);
      ui.noteBed = bed && rows.some((row) => num(row.bed) === bed) ? bed : "";
    }
    if (!ui.meName && store.me) ui.meName = store.me.name || "我";
    if (!ui.cal.month && !ui.cal.loading) loadCal();
    // 替班进门先看单；她没有记录权限，主界面那页对她不出现。
    ui.readOnly = roleIsRelief();
    if (!ui.tab) ui.tab = roleIsRelief() ? "handover" : "home";
    if (roleIsRelief() && ui.tab === "home") ui.tab = "handover";

    const active = typeof document !== "undefined" ? document.activeElement : null;
    const textFocus = !!(active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA" || active.isContentEditable));
    const focused = textFocus && root.contains && root.contains(active) ? active.getAttribute("data-n-focus") : "";
    const selStart = active && typeof active.selectionStart === "number" ? active.selectionStart : null;
    const selEnd = active && typeof active.selectionEnd === "number" ? active.selectionEnd : null;
    const oldDialog = root.querySelector("[data-n-dialog]");
    const stick = oldDialog
      ? oldDialog.scrollHeight - oldDialog.scrollTop - oldDialog.clientHeight < 56
      : true;

    root.innerHTML = nurseView(view, ui);

    // 换页时给新页面一点位移+淡入：整块 DOM 是重建的，靠 transform/opacity
    // 做动画不触发重排，手机上也不掉帧。从单人页退回花名册走反方向。
    const paneNode = root.querySelector(".n-pane");
    if (paneNode) {
      const key = paneKeyOf(ui);
      const personLoading = !!(ui.tab === "person" && ui.person && ui.person.loading);
      // 进单人页会先画一帧「正在读…」，数据回来再重画一次。
      // 两次都算换页，否则第二次替换 DOM 会把第一帧的动画掐掉，看起来像没动。
      const arrived = key.indexOf("person:") === 0 && key === lastPaneKey && lastPersonLoading && !personLoading;
      // 正在读的那一帧不单独动画，等数据回来一次性淡入，避免「先淡入骨架、再淡入内容」闪两下
      if (lastPaneKey && !personLoading && (key !== lastPaneKey || arrived)) {
        const back = key === "roster" && lastPaneKey.indexOf("person") === 0;
        const cls = back ? "n-pane-back" : "n-pane-in";
        paneNode.classList.add(cls);
        paneNode.addEventListener("animationend", function () {
          paneNode.classList.remove("n-pane-in", "n-pane-back");
        }, { once: true });
      }
      lastPaneKey = key;
      lastPersonLoading = personLoading;
    }

    const dialogNode = root.querySelector("[data-n-dialog]");
    if (dialogNode && stick) dialogNode.scrollTop = dialogNode.scrollHeight;

    if (ui.editing >= 0) {
      focusByKey("edit");
    } else if (pendingFocus) {
      focusByKey(pendingFocus, null, null);
    } else if (focused) {
      focusByKey(focused, selStart, selEnd);
    }
    pendingFocus = "";
  }

  /* ───────── 新布局：左侧日历 / 花名册 / 主界面，右侧放选中模块 ───────── */

  function p2(n) { return (n < 10 ? "0" : "") + n; }
  function isoOf(d) { return d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate()); }
  function monthOf(iso) { return (iso || "").slice(0, 7); }
  function todayIso() {
    const v = store.view || {};
    const raw = v.clockAt || (v.shift && v.shift.startsAt) || "";
    const d = raw ? new Date(raw) : new Date();
    return isNaN(d.getTime()) ? isoOf(new Date()) : isoOf(d);
  }
  function monthShift(month, delta) {
    let y = +month.slice(0, 4);
    let m = +month.slice(5, 7) + delta;
    if (m < 1) { m = 12; y -= 1; }
    if (m > 12) { m = 1; y += 1; }
    return y + "-" + p2(m);
  }
  function dayText(iso) {
    if (!iso) return "";
    const d = new Date(iso + "T00:00:00");
    const week = "日一二三四五六";
    return (d.getMonth() + 1) + " 月 " + d.getDate() + " 日 · 周" + week.charAt(d.getDay());
  }

  function areaShort(view) {
    const a = (view && view.area) || null;
    if (!a) return "";
    if (a.building && a.floorName) return a.building + " 号楼 " + a.floorName;
    return a.label ? String(a.label).split(" · ")[0] : "";
  }

  const ICON = {
    cal: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="3" y="4.5" width="14" height="12" rx="2.5"/><path d="M3 8.5h14M7 3v3M13 3v3"/></svg>',
    people: '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="7.5" cy="7" r="2.6"/><path d="M3 16c0-2.6 2-4.2 4.5-4.2S12 13.4 12 16"/><path d="M13.5 5.2a2.4 2.4 0 0 1 0 4.6M14 16c0-1.7-.6-3-1.6-3.8"/></svg>',
    home: '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 8.8 10 3.5l6.5 5.3V16a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z"/><path d="M8 17v-4.6h4V17"/></svg>',
    panel: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2.6" y="3.4" width="14.8" height="13.2" rx="2.8"/><path d="M7.7 3.4v13.2"/></svg>',
    sheet: '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="4" y="2.8" width="12" height="14.4" rx="2.2"/><path d="M7 7h6M7 10.2h6M7 13.4h3.6"/></svg>'
  };

  function calBlock(view, ui) {
    const month = ui.cal.month || monthOf(todayIso());
    const y = +month.slice(0, 4);
    const m = +month.slice(5, 7);
    const first = new Date(y, m - 1, 1);
    const start = new Date(y, m - 1, 1 - first.getDay());
    const today = todayIso();
    const selected = (ui.day && ui.day.date) || "";
    const days = ui.cal.days || {};
    let cells = "";
    for (let i = 0; i < 42; i += 1) {
      const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
      const iso = isoOf(d);
      const own = d.getMonth() === m - 1;
      if (!own && (i > 34 || i < 7)) continue;
      const has = !!days[iso];
      cells += '<button type="button" class="n-cal-d' + (own ? "" : " n-cal-out") +
        (iso === today ? " n-cal-today" : "") + (iso === selected ? " n-cal-on" : "") +
        '" data-n-act="day" data-n-day="' + iso + '"' + (own ? "" : ' tabindex="-1"') + ">" +
        "<span>" + d.getDate() + "</span>" +
        (has ? '<i class="n-cal-dot" aria-hidden="true"></i>' : "") + "</button>";
    }
    return '<div class="n-cal">' +
      '<div class="n-cal-h">' +
        '<b>' + m + " 月 · " + y + "</b>" +
        '<button type="button" class="n-cal-toggle" data-n-act="cal-toggle">' +
          (ui.cal.open ? "收起" : "展开") + "</button>" +
        '<span class="n-cal-navs">' +
          '<button type="button" class="n-cal-nav" data-n-act="cal-prev" aria-label="上个月">‹</button>' +
          '<button type="button" class="n-cal-nav" data-n-act="cal-next" aria-label="下个月">›</button>' +
        "</span>" +
      "</div>" +
      '<div class="n-cal-week"><span>日</span><span>一</span><span>二</span><span>三</span>' +
        "<span>四</span><span>五</span><span>六</span></div>" +
      '<div class="n-cal-grid">' + cells + "</div>" +
    "</div>";
  }

  function sideItem(o) {
    return '<button type="button" class="n-side-item' + (o.on ? " n-on" : "") + '"' +
      ' data-n-act="tab" data-n-tab="' + o.tab + '">' +
      '<span class="n-side-ico">' + o.icon + "</span>" +
      '<span class="n-side-txt"><b>' + esc(o.title) + "</b>" +
        (o.sub ? "<i>" + esc(o.sub) + "</i>" : "") + "</span>" +
    "</button>";
  }

  function sidebar(view, ui) {
    const people = asList(view.residents).length;
    const q = textOf(ui.roster.q).trim();
    const picked = ui.pick || activeBedOf(view);
    const who = picked ? residentOf(view, picked) : null;
    return '<aside class="n-side" aria-label="工作区">' +
      '<div class="n-side-h"><span class="n-side-h-ico" aria-hidden="true">' + ICON.cal + "</span>" +
        '<button type="button" class="n-side-fold" data-n-act="side-fold" title="收起侧栏" aria-label="收起侧栏">' +
          ICON.panel + "</button></div>" +
      '<div class="n-side-cal n-block' + (ui.cal.open ? " n-cal-open" : "") + '">' + calBlock(view, ui) + "</div>" +
      sideItem({ tab: "roster", icon: ICON.people, title: "花名册", on: ui.tab === "roster" || ui.tab === "person" }) +
      (roleIsRelief() ? "" : sideItem({ tab: "home", icon: ICON.home, title: "主界面", on: ui.tab === "home" })) +
      sideItem({ tab: "handover", icon: ICON.sheet, title: "交接单", on: ui.tab === "handover" }) +
    "</aside>";
  }
  function statRow(view) {
    const s = (view && view.summary) || {};
    const openCount = asList(view && view.open).filter((o) => !o.closed).length;
    return '<div class="n-stats">' +
      '<div class="n-stat"><b>' + num(s.total) + "</b><span>在院</span></div>" +
      '<div class="n-stat"><b>' + num(s.remaining) + "</b><span>待交</span></div>" +
      '<div class="n-stat"><b>' + num(openCount) + "</b><span>未闭合</span></div>" +
    "</div>";
  }

  function queueRow(view, ui) {
    const rows = asList(view && view.queue);
    if (!rows.length) return "";
    const chips = rows.map((row) =>
      '<button type="button" class="n-chip" data-n-act="pick" data-n-bed="' + num(row.bed) + '">' +
        "<b>" + num(row.bed) + " 床</b>" + esc(row.name || "") +
        (row.draft ? '<i class="n-chip-i">待补录</i>' : "") + "</button>").join("");
    return '<div class="n-queue"><span class="n-queue-t">还没交</span><div class="n-chips">' + chips + "</div></div>";
  }

  function collectCard(view, ui) {
    const c = view && view.collect;
    if (!c) return "";
    const items = asList(c.items).map((it) =>
      '<li><b class="n-collect-k">' + esc(it.k) + "</b>" + esc(it.t) + "</li>").join("");
    return '<section class="n-card n-collect-card">' +
      '<div class="n-card-h"><b>助手整理</b><span class="n-sub">' + esc(c.at) + " · " + num(c.bed) + " 床 · " + esc(c.name || "") + "</span></div>" +
      '<div class="n-card-body">' +
        '<ul class="n-collect">' + items + "</ul>" +
        '<p class="n-collect-note">原话已经记进她的护理记录。这张只是把认出来的条目摆给你看一眼，不对就直接改原话再记一条。</p>' +
      "</div>" +
    "</section>";
  }

  function recordDock(view, ui) {
    const rows = asList(view.residents);
    const picked = ui.pick || activeBedOf(view);
    const who = picked ? residentOf(view, picked) : null;
    const chips = rows.map((row) =>
      '<button type="button" class="n-rpick' + (num(row.bed) === num(picked) ? " n-on" : "") +
        '" data-n-act="pick" data-n-bed="' + num(row.bed) + '" aria-pressed="' +
        (num(row.bed) === num(picked) ? "true" : "false") + '">' +
        num(row.bed) + " 床" + "</button>").join("");
    return '<div class="n-composer" data-n-collect="' + (ui.collectBusy ? "1" : "") + '">' +
      '<div class="n-composer-pick">' + chips + "</div>" +
      '<form class="n-composer-box" data-n-form="record">' +
        '<textarea name="text" rows="1" data-n-focus="record" data-n-record-bed="' + num(picked || "") +
          '" placeholder="' + esc(who ? "说 " + who.name + " 今天的情况…" : "说点什么…") + '">' +
          esc(ui.recordDraft || "") + "</textarea>" +
        '<button type="button" class="n-cmic' +
          (ui.micFor === "composer" && ui.micState === "rec" ? " n-rec" : "") +
          (ui.micState === "starting" || ui.micState === "busy" ? " n-busy" : "") +
          '" data-n-cmic aria-label="按住说话，松手转成字" title="按住说话">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true">' +
            '<path d="M12 15.2a3.2 3.2 0 0 0 3.2-3.2V6.2a3.2 3.2 0 1 0-6.4 0V12a3.2 3.2 0 0 0 3.2 3.2Z" />' +
            '<path d="M5.6 11.6a6.4 6.4 0 0 0 12.8 0M12 18.4V21" />' +
          "</svg></button>" +
        '<button class="n-cam" type="button" data-n-act="meal-shot" ' +
          'aria-label="拍一张餐盘，认出这一餐" title="拍照记一餐">' +
          '<svg viewBox="0 0 20 20" aria-hidden="true">' +
            '<path d="M3 7.4h2.5l1.2-1.9h6.6l1.2 1.9H17v8.4H3z"/>' +
            '<circle cx="10" cy="11.4" r="2.5"/>' +
          "</svg></button>" +
        '<button class="n-send" type="submit" aria-label="记下来"' + (ui.collectBusy ? " disabled" : "") +
          '><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 16V4.6M5.4 9.2 10 4.4l4.6 4.8" /></svg></button>' +
      "</form>" +
    "</div>";
  }

// 家属端的回执：她打开过、确认过，都记在这一条里。
// 护理员交班时最怕「家属说没看到」，这一条就是给人看的证据。
function receiptStrip(view) {
  const rows = asList(view && view.familyReceipts)
    .filter((r) => r && (r.confirmedAt || r.viewedAt));
  if (!rows.length) return "";
  const items = rows.map((r) => {
    const who = [r.bed ? r.bed + " 床" : "", r.name || r.relation || "家属"].filter(Boolean).join(" ");
    const at = (r.confirmedAt || r.viewedAt || "").slice(11, 16);
    const state = r.confirmedAt ? "已确认看到" : "看过还没确认";
    return '<span class="n-receipt' + (r.confirmedAt ? " ok" : "") + '">' +
      esc(who + " · " + state + (at ? " " + at : "")) + "</span>";
  }).join("");
  return '<div class="n-receipts" title="家属端的回执：她打开过、确认过，都会记在这里">' +
    '<span class="n-receipts-label">家属回执</span>' + items + "</div>";
}

  /* 交接单从主界面挪出来，单独一页：主界面只负责说。 */
  function handoverPane(view, ui) {
    return '<div class="n-pane n-pane-handover">' +
      '<div class="n-pane-h"><h2>交接单</h2><span class="n-sub">' +
        esc(asList(view.handovers).length ? "本班已交 " + asList(view.handovers).length + " 位 · " +
            num(view.count) + " 项" : "还没有生成") + "</span></div>" +
      '<div class="n-handover-scroll">' + handoverSection(view, ui) +
        // 替班的落点就是这一页，签字也得在这页上
        (roleIsRelief() ? '<div class="n-confirm-wrap">' + confirmCard(view) + "</div>" : "") +
      "</div>" +
    "</div>";
  }

  // 主界面只留「说一句」和交接单。统计、待交名单、助手整理都不在这儿露脸——
  // 助手在后台整理，结果去日历和花名册里看。空着是有意的：别让护理员盯着数字。
  function homePane(view, ui) {
    return '<div class="n-pane n-pane-home">' +
      '<div class="n-home-scroll n-home-blank"></div>' +
      '<div class="n-rdock-wrap">' + mealCard(ui) + lastMealLine(ui) +
        recordDock(view, ui) + "</div>" +
    "</div>";
  }

  /* 花名册点一位：进「这个人 · 这一天」的页面，不再跳回主界面。 */
  async function openPerson(bed, date) {
    const n = num(bed);
    if (!n) return;
    ui.tab = "person";
    ui.cal.open = true;
    await loadPerson(n, date || ui.person.date || todayIso());
  }

  async function loadPerson(bed, date) {
    const day = date || todayIso();
    ui.person.bed = num(bed);
    ui.person.date = day;
    ui.person.loading = true;
    ui.person.error = "";
    render();
    try {
      const data = await get("/api/person?bed=" + encodeURIComponent(bed) +
                             "&date=" + encodeURIComponent(day));
      if (!ui.person || ui.person.bed !== num(bed) || ui.person.date !== day) return;
      ui.person.loading = false;
      ui.person.data = data || null;
    } catch (err) {
      if (ui.person && ui.person.bed === num(bed) && ui.person.date === day) {
        ui.person.loading = false;
        ui.person.error = (err && err.message) || "这一天的记录没读出来";
      }
    } finally {
      render();
    }
  }

  /* 在「这个人」的页面上换一天：只换日期，不换人。 */
  function shiftPersonDay(delta) {
    if (!ui.person.bed) return;
    const base = ui.person.date ? new Date(ui.person.date + "T12:00:00") : new Date();
    base.setDate(base.getDate() + delta);
    const next = isoOf(base);
    if (next > todayIso()) return;
    loadPerson(ui.person.bed, next);
  }

  async function submitPersonNote(form) {
    const bed = ui.person.bed;
    const box = form.querySelector("textarea[name='text']");
    const text = box ? box.value : "";
    if (!textOf(text).trim()) {
      toast("先写一句今天的情况", "err");
      return;
    }
    if (ui.person.busy) return;
    ui.person.busy = true;
    render();
    try {
      await store.act("nurse.record", { bed: bed, text: text });
      if (box) box.value = "";
      ui.recordDraft = "";
      toast("记下了，" + ui.person.date.slice(5) + " 的记录已更新", "ok");
      await loadPerson(bed, ui.person.date);
    } catch (err) {
      toast((err && err.message) || "没记上，再试一次", "err");
    } finally {
      ui.person.busy = false;
      render();
    }
  }

  function personPane(view, ui) {
    const p = ui.person || {};
    const data = p.data || {};
    const row = residentOf(view, p.bed) || data.person || {};
    const day = p.date || todayIso();
    const isToday = day === todayIso();
    const meta = [row.tag, row.age ? row.age + " 岁" : "", row.room].filter(Boolean).join(" · ");
    // 日期导航放在标题行右边：一行里「从哪来 / 是谁 / 哪天」看齐
    const nav = '<div class="n-pday">' +
      '<button type="button" class="n-pday-b" data-n-act="person-prev" aria-label="前一天">‹</button>' +
      '<b class="n-pday-d">' + esc(dayText(day)) + "</b>" +
      '<button type="button" class="n-pday-b" data-n-act="person-next" aria-label="后一天"' +
        (isToday ? " disabled" : "") + ">›</button>" +
      (isToday ? "" : '<button type="button" class="n-link" data-n-act="person-today">回到今天</button>') +
      "</div>";
    const head = '<div class="n-pane-h n-person-h">' +
      '<button type="button" class="n-back" data-n-act="tab" data-n-tab="roster">‹ 花名册</button>' +
      "<h2>" + num(p.bed) + " 床 · " + esc(dash(row.name)) + "</h2>" +
      '<span class="n-sub">' + esc(meta) + "</span>" +
      nav +
      "</div>";
    if (p.loading) {
      return '<div class="n-pane n-pane-person">' + head +
        '<p class="n-empty">正在读这一天的记录…</p></div>';
    }
    if (p.error) {
      return '<div class="n-pane n-pane-person">' + head +
        '<p class="n-empty">' + esc(p.error) + "</p></div>";
    }
    const ai = data.ai || null;
    const aiRow = asList(ai && ai.beds)[0] || null;
    const points = asList(aiRow && aiRow.points);
    const engineText = ai && ai.engine === "model" ? "模型润色" : "按记录整理";
    const aiBox = points.length
      ? '<section class="n-card n-person-ai"><div class="n-card-h"><b>助手整理</b>' +
          '<span class="n-sub">' + engineText +
          (aiRow.openCount ? " · 还欠 " + num(aiRow.openCount) + " 项" : "") + "</span></div>" +
          '<ul class="n-ai-points">' + points.map(function (pt) {
            return '<li><b class="n-ai-k ' + aiKindClass(pt.k) + '">' + esc(pt.k) + "</b>" +
              '<span class="n-ai-t">' + esc(pt.t) + "</span></li>";
          }).join("") + "</ul>" +
        "</section>"
      : '<section class="n-card n-person-ai"><div class="n-card-h"><b>助手整理</b></div>' +
          '<p class="n-empty">这一天没有关于她的记录。不是「没事」，是没人记过。</p></section>';
    const recs = asList(data.records);
    const recList = recs.length
      ? '<section class="n-card"><div class="n-card-h"><b>当天原话</b>' +
          '<span class="n-sub">' + recs.length + " 条</span></div>" +
          '<ul class="n-recs">' + recs.map(function (it) {
            return '<li><span class="n-rec-t">' + esc(it.at || "") + "</span>" +
              '<span class="n-rec-k">' + esc(it.kind || "") + "</span>" +
              '<span class="n-rec-x">' + esc(it.text || "") + "</span>" +
              (it.who ? '<span class="n-rec-w">' + esc(it.who) + "</span>" : "") + "</li>";
          }).join("") + "</ul></section>"
      : "";
    // 替班只读：她可以说「不对，改成…」走问询，但不能替护理员往记录里写。
    const dock = roleIsRelief() ? "" : '<div class="n-person-dock">' +
      '<form class="n-composer-box" data-n-form="person">' +
        '<textarea name="text" rows="1" placeholder="补充"></textarea>' +
        '<button type="button" class="n-cmic' +
          (ui.micFor === "person" && ui.micState === "rec" ? " n-rec" : "") +
          (ui.micState === "starting" || ui.micState === "busy" ? " n-busy" : "") +
          '" data-n-cmic aria-label="按住说话，松手转成字" title="按住说话">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true">' +
            '<path d="M12 15.2a3.2 3.2 0 0 0 3.2-3.2V6.2a3.2 3.2 0 1 0-6.4 0V12a3.2 3.2 0 0 0 3.2 3.2Z" />' +
            '<path d="M5.6 11.6a6.4 6.4 0 0 0 12.8 0M12 18.4V21" />' +
          "</svg></button>" +
        '<button class="n-send" type="submit" aria-label="记下来"' + (p.busy ? " disabled" : "") +
          '><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 16V4.6M5.4 9.2 10 4.4l4.6 4.8" /></svg></button>' +
      "</form>" +
    "</div>";
    return '<div class="n-pane n-pane-person">' + head +
      '<div class="n-person-scroll">' + aiBox + recList + "</div>" + dock +
    "</div>";
  }

  function rosterList(view, q) {
    const rows = asList(view && view.residents);
    const key = textOf(q).trim().toLowerCase();
    const hit = rows.filter((row) => {
      if (!key) return true;
      const bed = textOf(row.bed);
      const name = textOf(row.name).toLowerCase();
      const room = textOf(row.room).toLowerCase();
      return bed === key || bed.indexOf(key) === 0 || name.indexOf(key) >= 0 || room.indexOf(key) >= 0;
    });
    if (!hit.length) {
      return '<div class="n-empty n-roster-empty">' +
        (rows.length ? "没找到「" + esc(key) + "」。换个床号或名字试试。" : "本工作区还没有老人档案。") +
        "</div>";
    }
    const cards = hit.map((row) => {
      const bed = num(row.bed);
      const status = textOf(row.status) || "待交班";
      const done = status.indexOf("已") === 0;
      const meta = [];
      if (textOf(row.tag)) meta.push(textOf(row.tag));
      if (textOf(row.age)) meta.push(textOf(row.age) + " 岁");
      if (textOf(row.room)) meta.push(textOf(row.room));
      return '<button type="button" class="n-person-card" data-n-act="person" data-n-bed="' + bed + '" ' +
          'title="打开 ' + esc(dash(row.name)) + ' 的记录">' +
        '<span class="n-pc-top"><i class="n-pc-bed">' + bed + " 床</i>" +
          '<i class="n-pc-st ' + (done ? "is-done" : "is-todo") + '">' + esc(status) + "</i></span>" +
        '<b class="n-pc-name">' + esc(dash(row.name)) + "</b>" +
        '<span class="n-pc-meta">' + esc(meta.length ? meta.join(" · ") : "档案未填") + "</span>" +
      "</button>";
    }).join("");
    return '<div class="n-people">' + cards + "</div>";
  }

  function rosterPane(view, ui) {
    return '<div class="n-pane n-pane-roster">' +
      '<div class="n-pane-h"><h2>花名册</h2><span class="n-sub">' + asList(view.residents).length + " 位 · 本工作区</span></div>" +
      '<div class="n-search">' +
        '<input name="q" value="' + esc(ui.roster.q) + '" data-n-focus="roster" ' +
          'placeholder="搜床号（3）或名字（王秀兰）" inputmode="search" autocomplete="off">' +
        (ui.roster.q ? '<button type="button" class="n-search-x" data-n-act="roster-clear">清空</button>' : "") +
      "</div>" +
      '<div class="n-roster-list" data-n-roster-list>' + rosterList(view, ui.roster.q) + "</div>" +
    "</div>";
  }

  function dayPane(view, ui) {
    const day = ui.day || {};
    const ai = day.ai || null;
    if (day.loading) {
      return '<div class="n-pane n-pane-day"><div class="n-pane-h"><h2>' + esc(dayText(day.date)) +
        '</h2></div><p class="n-empty">正在读那天的记录…</p></div>';
    }
    if (day.error) {
      return '<div class="n-pane n-pane-day"><div class="n-pane-h"><h2>' + esc(dayText(day.date)) +
        "</h2></div><p class=\"n-empty\">" + esc(day.error) + "</p></div>";
    }
    const records = day.records || {};
    const beds = Object.keys(records).map((k) => +k).sort((a, b) => a - b);
    const aiBeds = asList(ai && ai.beds);
    const cards = aiBeds.map((row) => {
      const pts = asList(row.points).map((p) =>
        '<li><b class="n-ai-k ' + aiKindClass(p.k) + '">' + esc(p.k) + "</b>" + '<span class="n-ai-t">' + esc(p.t) + "</span></li>").join("");
      return '<section class="n-card n-day-bed" role="button" tabindex="0" data-n-act="person" data-n-bed="' +
          num(row.bed) + '" data-n-day="' + esc(day.date || "") + '">' +
        '<div class="n-card-h"><b>' + num(row.bed) + " 床 · " + esc(row.name || "") +
          (row.openCount ? ' <i class="n-badge-hot">还欠 ' + num(row.openCount) + " 项</i>" : "") +
        "</b></div>" +
        '<ul class="n-ai-points">' + pts + "</ul>" +
      "</section>";
    }).join("");
    const list = beds.map((bed) => {
      const row = residentOf(view, bed);
      const items = asList(records[bed]).map((it) =>
        "<li><span class=\"n-rec-t\">" + esc(it.at || "") + "</span>" +
        '<span class="n-rec-k">' + esc(it.kind || "") + "</span>" +
        '<span class="n-rec-x">' + esc(it.text || "") + "</span>" +
        (it.who ? '<span class="n-rec-w">' + esc(it.who) + "</span>" : "") + "</li>").join("");
      return '<section class="n-card n-day-rec">' +
        '<div class="n-card-h"><b>' + num(bed) + " 床 · " + esc((row && row.name) || "") + "</b>" +
          '<span class="n-sub">' + asList(records[bed]).length + " 条</span></div>" +
        '<ul class="n-recs">' + items + "</ul>" +
      "</section>";
    }).join("");
    const empty = !beds.length && !aiBeds.length;
    return '<div class="n-pane n-pane-day">' +
      '<div class="n-pane-h"><h2>' + esc(dayText(day.date)) + "</h2>" +
        '<button type="button" class="n-link" data-n-act="day-today">回到今天</button></div>' +
      (empty
        ? '<p class="n-empty">这一天没有记录。不是「没事」，是没人记过。</p>'
        : '<div class="n-day-ai">' +
            '<div class="n-day-ai-h"><b>助手整理</b><span class="n-sub">' +
              (ai && ai.engine === "model" ? "模型润色" : "按记录整理") + " · " + num(aiBeds.length) + " 位</span></div>" +
            cards +
          "</div>" + list) +
    "</div>";
  }

  function applySide(off) {
    const shell = root.querySelector(".n-shell");
    if (!shell) { render(); return; }
    shell.classList.toggle("n-side-off", off);
    const main = shell.querySelector(".n-main");
    if (!main) return;
    const rail = main.querySelector(".n-rail");
    if (off && !rail) {
      main.insertAdjacentHTML("afterbegin", railBar(ui));
    } else if (!off && rail) {
      rail.remove();
    }
  }

  function railBar(ui) {
    const today = todayIso();
    const item = (o) => '<button type="button" class="n-rail-b' + (o.on ? " n-on" : "") + '"' +
      (o.act === "tab" ? ' data-n-act="tab" data-n-tab="' + o.tab + '"' : "") +
      (o.act === "day" ? ' data-n-act="day" data-n-day="' + today + '"' : "") +
      (o.act === "fold" ? ' data-n-act="side-fold"' : "") +
      ' title="' + esc(o.title) + '" aria-label="' + esc(o.title) + '">' + o.icon + "</button>";
    return '<nav class="n-rail" aria-label="工作区">' +
      item({ act: "fold", icon: ICON.panel, title: "展开侧栏" }) +
      item({ act: "day", icon: ICON.cal, title: "日历", on: ui.tab === "day" }) +
      item({ act: "tab", tab: "roster", icon: ICON.people, title: "花名册", on: ui.tab === "roster" || ui.tab === "person" }) +
      item({ act: "tab", tab: "handover", icon: ICON.sheet, title: "交接单", on: ui.tab === "handover" }) +
      (roleIsRelief() ? "" : item({ act: "tab", tab: "home", icon: ICON.home, title: "主界面", on: ui.tab === "home" })) +
    "</nav>";
  }

  function nurseView(view) {
    const tab = ui.tab || (roleIsRelief() ? "handover" : "home");
    const pane = tab === "roster" ? rosterPane(view, ui)
      : (tab === "day" ? dayPane(view, ui)
      : (tab === "person" ? personPane(view, ui)
      : (tab === "handover" ? handoverPane(view, ui) : homePane(view, ui))));
    return '<div class="n-view n-view-v2">' +
      shiftBar(view) +
      '<div class="n-shell' + (ui.sideOff ? " n-side-off" : "") + '" style="--n-side-w:' + sideW + 'px">' +
        sidebar(view, ui) +
        '<div class="n-side-grip" data-n-grip title="拖动调整宽度，双击恢复默认"></div>' +
        '<div class="n-main">' +
          (ui.sideOff ? railBar(ui) : "") +
          alertStrip(view) +
          pane +
        "</div>" +
      "</div>" +
    "</div>";
  }

  function load() {
    loadError = "";
    if (!store.view) root.innerHTML = loadingHtml();
    store.loadView().then(() => {
      if (!disposed) schedule();
    }).catch((err) => {
      if (disposed) return;
      const message = (err && err.message) || "视图没有加载出来";
      if (store.view) toast(message, "err");
      else loadError = message;
      render();
    });
  }

  async function runAction(action, payload) {
    if (busy || ui.micState !== "idle") return false;
    busy = true;
    actDepth += 1;
    if (action !== "nurse.edit") ui.editing = -1;
    let ok = false;
    try {
      await store.act(action, payload);
      ok = true;
    } catch (err) {
      toast((err && err.message) || "动作没成功", "err");
    } finally {
      actDepth = Math.max(0, actDepth - 1);
      busy = false;
      render();
    }
    return ok;
  }

  /* ── 拍照记一餐：拿图 → 认 → 她确认 ── */

  function mealFail(message, blob) {
    if (!ui.meal) return;
    ui.meal = Object.assign({}, ui.meal, {
      stage: "failed", error: message, blob: blob || ui.meal.blob || null,
    });
    render();
  }

  async function startMeal(source, bed) {
    ui.lastMeal = null;
    ui.meal = {
      stage: "busy", bed: num(bed), bedLabel: mealBedLabel(bed),
      items: [], note: "", eaten: 1, engine: "vision", error: "", blob: null,
    };
    render();

    let blob = null;
    if (source instanceof Blob && source.name) {
      // 相机/相册给的原始文件：压一遍。读不出来就退回原图，别因为压图失败就没有下文。
      try { blob = await shrinkImage(source); } catch (err) { blob = source; }
    } else if (source instanceof Blob) {
      blob = source;                       // 重试：已经是压好的那张
    }
    if (!blob) { mealFail("这张照片读不出来，换一张，或者手填。"); return; }
    ui.meal.blob = blob;

    let res = null;
    try {
      res = await postBytes("/api/meal/photo", blob, "image/jpeg");
    } catch (err) {
      mealFail((err && err.message) || "识别没成功", blob);
      return;
    }
    if (!ui.meal) return;                  // 过程中被取消了
    if (!res || !res.ok) {
      mealFail((res && res.error) || "识别没成功", blob);
      return;
    }
    ui.meal = {
      stage: "ready", bed: num(bed), bedLabel: mealBedLabel(bed),
      items: asList(res.items), note: textOf(res.note), eaten: 1,
      engine: "vision", error: "", blob,
    };
    render();
  }

  function takeMealPhoto() {
    // ui.pick 是「刚点的那个人」，比服务端四格里的 bed 更即时：
    // 她点完人就地拍一张，这时四格可能还没轮到这一位。
    const bed = num(ui.pick) || activeBedOf(store.view);
    if (!bed) {
      toast("先在排队或花名册里点一位，再拍", "err");
      return;
    }
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*";
    input.capture = "environment";
    input.style.position = "fixed";
    input.style.left = "-9999px";
    input.addEventListener("change", () => {
      const file = input.files && input.files[0];
      if (input.parentNode) input.parentNode.removeChild(input);
      if (file) startMeal(file, bed);
    }, { once: true });
    document.body.appendChild(input);
    // 必须是同步的 click：异步之后浏览器就不再把它当用户手势，相机不给开
    input.click();
  }

  function stepGrams(index, delta) {
    const m = ui.meal;
    const item = m && m.items && m.items[index];
    if (!item) return;
    const grams = Math.max(5, Math.min(3000, num(item.grams) + delta));
    m.items[index] = Object.assign({}, item, { grams });
    render();
  }

  async function saveMeal() {
    const m = ui.meal;
    if (!m || m.stage !== "ready" || busy) return;
    const items = asList(m.items).map((it) => ({
      name: textOf(it.name), kind: textOf(it.kind), grams: num(it.grams),
      kcal100: num(it.kcal100), protein100: num(it.protein100),
      carb100: num(it.carb100), fat100: num(it.fat100), texture: textOf(it.texture),
    }));
    if (!items.length && !textOf(m.note).trim()) {
      toast("写一句再记，或者先把菜加上", "err");
      return;
    }
    const bed = num(m.bed);
    const ok = await runAction("nurse.meal", {
      bed, slot: mealSlotNow(), eaten: m.eaten, items,
      note: textOf(m.note), engine: m.engine === "vision" ? "vision" : "manual",
    });
    if (!ok) return;
    const rows = asList(store.view && store.view.meals);
    const last = rows.filter((row) => num(row.bed) === bed).slice(-1)[0] || null;
    ui.meal = null;
    ui.lastMeal = last ? Object.assign({ bedLabel: mealBedLabel(bed) }, last) : null;
    render();
    toast("记下了", "ok");
  }

  function findOpen(id) {
    return asList(store.view && store.view.open).find((item) => item && String(item.id) === String(id)) || null;
  }

  async function closeOpen(node) {
    if (busy) return;
    const id = node.getAttribute("data-n-id") || "";    const kind = node.getAttribute("data-n-open-kind") || "task";
    if (!id) return;
    const item = findOpen(id);
    let note = "";
    if (kind === "risk" || kind === "med") {
      note = await askBox({
        title: kind === "med" ? "关闭用药问题" : "关闭风险事项",
        label: kind === "med" ? "用药问题怎么答复的？" : "怎么处理的？",
        placeholder: "写一句处理结果，夜班要能看到",
        help: item ? item.text : "",
        okLabel: "关闭",
        multiline: true,
      });
      if (note == null) return;
    } else if (kind === "call") {
      note = await askBox({
        title: "呼叫已处理？",
        label: "到床边了吗？写一句",
        value: "已到床边",
        help: item ? item.text : "",
        okLabel: "关闭",
      });
      if (note == null) return;
    } else {
      const ok = await confirmBox("关闭这条未闭合事项？", (item && item.text) || "关闭后不可撤销。", {
        okLabel: "已处理",
      });
      if (!ok) return;
    }
    await runAction("open.close", { id, note });
  }

  async function deleteItem(index) {
    if (busy) return;
    const handover = store.view && store.view.handover;
    const raw = handover ? asList(handover.items3)[index] : null;
    if (raw == null) return;
    const ok = await confirmBox("删掉这一条？", normItem(raw).t, { okLabel: "删除", danger: true });
    if (!ok) return;
    ui.editing = -1;
    await runAction("nurse.edit", { index, text: "" });
  }

  async function submitEdit(form) {
    if (busy) return;
    const index = parseInt(form.getAttribute("data-n-i"), 10);
    if (!Number.isInteger(index) || index < 0) return;
    const input = form.querySelector('[name="text"]');
    const value = input ? input.value.trim() : "";
    if (!value) {
      const ok = await confirmBox("清空这一条并删除？", "空文本保存等于删除。审计里会留下改动记录。", {
        okLabel: "删除", danger: true,
      });
      if (!ok) { focusByKey("edit"); return; }
    }
    ui.editing = -1;
    await runAction("nurse.edit", { index, text: value });
  }

  async function submitSay(form) {
    if (busy) return;
    const input = form.querySelector('[name="text"]');
    const value = input ? input.value.trim() : "";
    if (!value) {
      toast("先说一句再发", "err");
      if (input) input.focus();
      return;
    }
    if (input) input.value = "";
    pendingFocus = "say";
    const ok = await runAction("nurse.say", { text: value });
    if (!ok) {
      const again = root.querySelector('[data-n-focus="say"]');
      if (again && !again.value) again.value = value;
      if (again) again.focus();
    }
  }

  async function submitDraft(form) {
    if (busy) return;
    const input = form.querySelector('[name="text"]');
    const value = input ? input.value.trim() : "";
    if (!value) {
      toast("这句是空的，重说一次或用键盘", "err");
      if (input) input.focus();
      return;
    }
    ui.draft = null;
    pendingFocus = "say";
    const ok = await runAction("nurse.say", { text: value });
    if (!ok) {
      ui.draft = value;
      pendingFocus = "draft";
      render();
    }
  }

  async function submitNote(form) {
    if (busy) return;
    const bedNode = form.querySelector('[name="bed"]');
    const textNode = form.querySelector('[name="text"]');
    const bed = bedNode && bedNode.value ? parseInt(bedNode.value, 10) : null;
    const value = textOf(textNode ? textNode.value : ui.noteDraft).trim();
    if (!bed) {
      toast("先选一位老人", "err");
      focusByKey("note-bed");
      return;
    }
    if (!value) {
      toast("先写一句再记", "err");
      focusByKey("note-text");
      return;
    }
    ui.noteBed = bed;
    ui.noteBedPicked = true;
    ui.noteDraft = value;
    pendingFocus = "note-text";
    const kind = ui.noteKind;
    const ok = await runAction("nurse.note", { bed, text: value, kind });
    if (ok) {
      ui.noteDraft = "";
      ui.lastNote = { bed, text: value, kind, at: (store.view && store.view.clock) || "" };
      pendingFocus = "note-text";
      render();
      toast("已记一条", "ok");
    } else {
      ui.noteDraft = value;
      const again = root.querySelector('[data-n-focus="note-text"]');
      if (again && !again.value) again.value = value;
      focusByKey("note-text");
    }
  }

  async function submitRelief(form) {
    if (busy) return;
    const input = form.querySelector('[name="text"]');
    const value = input ? input.value.trim() : "";
    if (!value) {
      toast("先问一句", "err");
      if (input) input.focus();
      return;
    }
    if (input) input.value = "";
    pendingFocus = "relief";
    const ok = await runAction("relief.ask", { text: value });
    if (!ok) {
      const again = root.querySelector('[data-n-focus="relief"]');
      if (again && !again.value) again.value = value;
      if (again) again.focus();
    }
  }

  async function askChip(text) {
    if (busy) return;
    const value = textOf(text).trim();
    if (!value) return;
    pendingFocus = "relief";
    const ok = await runAction("relief.ask", { text: value });
    if (!ok) {
      const input = root.querySelector('[data-n-focus="relief"]');
      if (input && !input.value) input.value = value;
    }
  }

  async function confirmShift() {
    if (busy) return;
    const view = store.view;
    const confirm = view && view.confirm;
    if (!confirm || !confirm.needed) return;
    const ok = await confirmBox("确认接班？", "会记录谁、几点、看到几张单、几条。确认后不重复签。", {
      okLabel: "确认接班",
    });
    if (!ok) return;
    await runAction("nurse.confirm", {});
  }

  /* ── 语音：按住说话，松手转写；没配置就明说，让键盘兜底 ── */
  function transcribe(blob) {
    return fetch("/api/asr", {
      method: "POST",
      headers: {
        "Content-Type": blob.type || "audio/webm",
        "X-CSRF-Token": store.csrf,
      },
      credentials: "same-origin",
      body: blob,
    }).then((res) => {
      if (res.status === 401) {
        location.replace("/login");
        throw new Error("登录已过期，请重新登录");
      }
      return res.json().catch(() => null).then((data) => {
        if (!data) throw new Error("语音服务没有返回结果");
        if (!data.ok) throw new Error(data.error || "转写失败，请用键盘输入");
        const text = textOf(data.text).trim();
        if (!text) throw new Error("没听清，再说一次或用键盘输入");
        return text;
      });
    });
  }

  function paintMic() {
    const button = root.querySelector("[data-n-mic]");
    if (button) {
      button.classList.toggle("n-rec", ui.micState === "rec");
      button.classList.toggle("n-busy", ui.micState === "starting" || ui.micState === "busy");
      button.classList.toggle("n-off", !!ui.asrOff || !Rec.supported);
      button.setAttribute("aria-pressed", ui.micState === "rec" ? "true" : "false");
      const label = button.querySelector("[data-n-mic-label]");
      if (label) label.textContent = micLabel(ui);
    }
    const note = root.querySelector("[data-n-micnote]");
    if (note) note.textContent = micNote(ui);
    const cmic = root.querySelector("[data-n-cmic]");
    if (cmic) {
      cmic.classList.toggle("n-rec", !!ui.micFor && ui.micState === "rec");
      cmic.classList.toggle("n-busy", ui.micState === "starting" || ui.micState === "busy");
    }
  }

  function attachRelease() {
    if (releaseAttached) return;
    releaseAttached = true;
    window.addEventListener("pointerup", onWindowRelease, true);
    window.addEventListener("pointercancel", onWindowRelease, true);
  }

  function detachRelease() {
    window.removeEventListener("blur", onWindowBlur);
    if (!releaseAttached) return;
    releaseAttached = false;
    window.removeEventListener("pointerup", onWindowRelease, true);
    window.removeEventListener("pointercancel", onWindowRelease, true);
  }

  function onWindowRelease() {
    if (ui.micState === "rec" || ui.micState === "starting") endTalk();
  }

  function onWindowBlur() {
    if (ui.micState === "rec" || ui.micState === "starting") endTalk();
  }

  function clearMicTimer() {
    if (micTimer) {
      window.clearTimeout(micTimer);
      micTimer = 0;
    }
  }

  function armMicTimer() {
    clearMicTimer();
    micTimer = window.setTimeout(() => {
      micTimer = 0;
      if (ui.micState !== "rec") return;
      toast("录音超过 60 秒，已停止", "err");
      endTalk();
    }, 60000);
  }

  async function beginTalk(forKey) {
    const target = forKey || "say";
    if (disposed || ui.holding || busy) return;
    if (!Rec.supported) {
      toast(Rec.why || "这个浏览器不能录音，请用键盘输入", "err");
      focusByKey(target);
      return;
    }
    if (ui.asrOff) {
      toast(ui.asrNote || "语音未配置，请用键盘输入", "err");
      focusByKey(target);
      return;
    }
    if (ui.micState !== "idle") return;
    ui.micFor = target;
    ui.holding = true;
    ui.micState = "starting";
    attachRelease();
    paintMic();
    try {
      await Rec.start();
    } catch (err) {
      if (disposed) return;
      ui.holding = false;
      ui.micState = "idle";
      clearMicTimer();
      detachRelease();
      paintMic();
      toast("麦克风打不开：" + ((err && err.message) || "未知原因"), "err");
      return;
    }
    if (disposed || !ui.holding) {
      ui.micState = "idle";
      clearMicTimer();
      detachRelease();
      try { await Rec.stop(); } catch (exc) { /* 丢掉这段录音 */ }
      if (!disposed) paintMic();
      return;
    }
    ui.micState = "rec";
    window.addEventListener("blur", onWindowBlur);
    armMicTimer();
    paintMic();
  }

  async function endTalk() {
    clearMicTimer();
    ui.holding = false;
    if (ui.micState === "starting") { detachRelease(); return; }
    if (ui.micState !== "rec") return;
    detachRelease();
    ui.micState = "busy";
    paintMic();

    let blob = null;
    try { blob = await Rec.stop(); } catch (exc) { blob = null; }
    if (disposed) return;
    if (!blob) {
      ui.micState = "idle";
      render();
      toast("太短了，按住多说一句", "err");
      return;
    }
    try {
      const text = await transcribe(blob);
      if (disposed) return;
      ui.micState = "idle";
      if (ui.micFor === "person") {
        const box = root.querySelector(".n-person-dock textarea");
        if (box) {
          const prev = textOf(box.value).trim();
          box.value = prev ? prev + "，" + text : text;
          box.focus();
        }
        ui.micFor = "";
        paintMic();
        return;
      }
      if (ui.micFor === "composer") {
        const prev = textOf(ui.recordDraft).trim();
        ui.recordDraft = prev ? prev + "，" + text : text;
        pendingFocus = "record";
      } else {
        ui.draft = text;
        pendingFocus = "draft";
      }
      ui.micFor = "";
      render();
    } catch (err) {
      if (disposed) return;
      const message = (err && err.message) || "转写失败，请用键盘输入";
      ui.micState = "idle";
      if (/未配置|不支持|无权|禁止|403/.test(message)) ui.asrOff = true;
      ui.asrNote = message;
      render();
      toast(message, "err");
      focusByKey("say");
    }
  }

  /* ── 事件委托 ── */
  function onClick(ev) {
    const hit = ev.target.closest && ev.target.closest("[data-n-act]");
    if (!hit || !root.contains(hit)) return;
    const action = hit.getAttribute("data-n-act");
    if (action === "next") { runAction("nurse.next"); }
    else if (action === "skip") { runAction("nurse.skip"); }
    else if (action === "close-open") { closeOpen(hit); }
    else if (action === "edit-item") {
      const index = parseInt(hit.getAttribute("data-n-i"), 10);
      if (Number.isInteger(index) && index >= 0) {
        ui.editing = index;
        render();
      }
    } else if (action === "cancel-edit") {
      ui.editing = -1;
      render();
    } else if (action === "del-item") {
      const index = parseInt(hit.getAttribute("data-n-i"), 10);
      if (Number.isInteger(index) && index >= 0) deleteItem(index);
    } else if (action === "note-kind") {
      ui.noteKind = hit.getAttribute("data-n-kind") || "act";
      const chips = root.querySelectorAll('[data-n-act="note-kind"]');
      chips.forEach((chip) => {
        const on = chip.getAttribute("data-n-kind") === ui.noteKind;
        chip.classList.toggle("n-on", on);
        chip.setAttribute("aria-pressed", on ? "true" : "false");
      });
    } else if (action === "draft-no") {
      ui.draft = null;
      pendingFocus = "say";
      render();
    } else if (action === "confirm") {
      confirmShift();
    } else if (action === "ask-chip") {
      askChip(hit.getAttribute("data-n-text"));
    } else if (action === "ai-refresh") {
      loadAi(true);
    } else if (action === "tab") {
      const next = hit.getAttribute("data-n-tab") || "home";
      if (next !== ui.tab) { ui.tab = next; render(); }
      else render();
    } else if (action === "day") {
      loadDay(hit.getAttribute("data-n-day"));
    } else if (action === "cal-prev") {
      loadCal(monthShift(ui.cal.month || monthOf(todayIso()), -1));
    } else if (action === "cal-next") {
      loadCal(monthShift(ui.cal.month || monthOf(todayIso()), 1));
    } else if (action === "side-fold") {
      // 只改这一个类名，不整页重绘：重绘会换掉节点，收起动画就没了
      ui.sideOff = !ui.sideOff;
      saveSideOff(ui.sideOff);
      applySide(ui.sideOff);
    } else if (action === "cal-toggle") {
      ui.cal.open = !ui.cal.open;
      render();
    } else if (action === "day-today") {
      loadDay(todayIso());
    } else if (action === "person") {
      openPerson(hit.getAttribute("data-n-bed"), hit.getAttribute("data-n-day") || todayIso());
    } else if (action === "person-prev") {
      shiftPersonDay(-1);
    } else if (action === "person-next") {
      shiftPersonDay(1);
    } else if (action === "person-today") {
      if (ui.person.bed) loadPerson(ui.person.bed, todayIso());
    } else if (action === "pick") {
      pickPerson(hit.getAttribute("data-n-bed"));
    } else if (action === "roster-clear") {
      ui.roster.q = "";
      pendingFocus = "roster";
      render();
    } else if (action === "meal-shot") {
      takeMealPhoto();
    } else if (action === "meal-cancel") {
      ui.meal = null;
      render();
    } else if (action === "meal-eaten") {
      const eaten = parseInt(hit.getAttribute("data-n-eaten"), 10);
      if (ui.meal && Number.isInteger(eaten)) { ui.meal.eaten = eaten; render(); }
    } else if (action === "meal-step") {
      const index = parseInt(hit.getAttribute("data-n-i"), 10);
      const delta = parseInt(hit.getAttribute("data-n-d"), 10);
      if (Number.isInteger(index) && Number.isInteger(delta)) stepGrams(index, delta);
    } else if (action === "meal-del") {
      const index = parseInt(hit.getAttribute("data-n-i"), 10);
      if (ui.meal && Number.isInteger(index)) { ui.meal.items.splice(index, 1); render(); }
    } else if (action === "meal-retry") {
      if (ui.meal && ui.meal.blob) startMeal(ui.meal.blob, ui.meal.bed);
      else takeMealPhoto();
    } else if (action === "meal-manual") {
      if (ui.meal) {
        ui.meal = Object.assign({}, ui.meal, {
          stage: "ready", items: [], engine: "manual", error: "",
        });
        render();
      }
    } else if (action === "meal-save") {
      saveMeal();
    } else if (action === "reload") {
      load();
    }
  }

  function onSubmit(ev) {
    const form = ev.target;
    if (!form || !form.getAttribute) return;
    const kind = form.getAttribute("data-n-form");
    if (!kind) return;
    ev.preventDefault();
    if (kind === "say") submitSay(form);
    else if (kind === "record") submitRecord(form);
    else if (kind === "draft") submitDraft(form);
    else if (kind === "edit") submitEdit(form);
    else if (kind === "note") submitNote(form);
    else if (kind === "relief") submitRelief(form);
    else if (kind === "ai") submitAi(form);
    else if (kind === "person") submitPersonNote(form);
  }

  function submitAi(form) {
    const input = form.querySelector('input[name="q"]');
    const question = input ? input.value : "";
    if (!textOf(question).trim()) {
      toast("先写一句要问的", "err");
      return;
    }
    if (input) input.value = "";
    askAi(question);
  }

  function onKeyDown(ev) {
    const target = ev.target;
    if (!target || !target.closest) return;
    const mic = target.closest("[data-n-mic], [data-n-cmic]");
    if (mic && (ev.key === " " || ev.key === "Enter")) {
      ev.preventDefault();
      beginTalk(mic.hasAttribute("data-n-cmic") ? "composer" : "say");
      return;
    }
    if (ev.key === "Escape" && ui.editing >= 0) {
      ui.editing = -1;
      render();
      return;
    }
    if (ev.key === "Enter" && target.tagName === "INPUT" && (ev.isComposing || ev.keyCode === 229)) {
      ev.preventDefault();
      return;
    }
    if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) {
      const noteForm = target.closest('form[data-n-form="note"]');
      if (noteForm) {
        ev.preventDefault();
        submitNote(noteForm);
      }
    }
  }

  function onKeyUp(ev) {
    const target = ev.target;
    if (!target || !target.closest) return;
    const mic = target.closest("[data-n-mic], [data-n-cmic]");
    if (mic && (ev.key === " " || ev.key === "Enter")) {
      ev.preventDefault();
      endTalk();
    }
  }

  function applySideW(w, save) {
    sideW = clampSideW(w);
    const shell = root.querySelector(".n-shell");
    if (shell) shell.style.setProperty("--n-side-w", sideW + "px");
    if (save) {
      try { localStorage.setItem(SIDEW_KEY, String(sideW)); } catch (exc) { /* noop */ }
    }
  }

  function startSideResize(ev) {
    const shell = root.querySelector(".n-shell");
    if (!shell || ui.sideOff) return;
    ev.preventDefault();
    const startX = ev.clientX;
    const startW = sideW;
    shell.classList.add("n-resizing");
    function move(e) {
      applySideW(startW + (e.clientX - startX), false);
    }
    function stop() {
      shell.classList.remove("n-resizing");
      applySideW(sideW, true);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  }

  function onPointerDown(ev) {
    const grip = ev.target.closest && ev.target.closest("[data-n-grip]");
    if (grip && root.contains(grip)) {
      if (ev.pointerType === "mouse" && ev.button !== 0) return;
      startSideResize(ev);
      return;
    }
    const mic = ev.target.closest && ev.target.closest("[data-n-mic], [data-n-cmic]");
    if (!mic || !root.contains(mic)) return;
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    ev.preventDefault();
    beginTalk(mic.hasAttribute("data-n-cmic")
      ? (mic.closest(".n-person-dock") ? "person" : "composer")
      : "say");
  }

  function onChange(ev) {
    const target = ev.target;
    if (!target || !target.getAttribute) return;
    if (target.hasAttribute("data-n-grams") && ui.meal) {
      const index = parseInt(target.getAttribute("data-n-grams"), 10);
      const grams = Math.max(5, Math.min(3000, num(target.value) || 5));
      if (ui.meal.items && ui.meal.items[index]) {
        ui.meal.items[index] = Object.assign({}, ui.meal.items[index], { grams });
        render();
      }
      return;
    }
    if (target.hasAttribute("data-n-meal-note") && ui.meal) {
      ui.meal.note = target.value;
      return;                            // 不重绘：这里正在打字
    }
    if (target.getAttribute("data-n-focus") === "note-bed") {
      ui.noteBed = target.value;
      ui.noteBedPicked = true;
    }
  }

  function onInput(ev) {
    const target = ev.target;
    if (!target || !target.getAttribute) return;
    const key = target.getAttribute("data-n-focus");
    if (key === "note-text") { ui.noteDraft = target.value; return; }
    if (key === "record") { ui.recordDraft = target.value; return; }
    if (key === "roster") {
      // 搜索只重画名单，不动整页：输入框不会因为重绘丢焦点
      ui.roster.q = target.value;
      const list = root.querySelector("[data-n-roster-list]");
      if (list && store.view) list.innerHTML = rosterList(store.view, ui.roster.q);
      const bar = root.querySelector(".n-search");
      const has = !!(bar && bar.querySelector(".n-search-x"));
      if (bar && ui.roster.q && !has) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "n-search-x";
        btn.setAttribute("data-n-act", "roster-clear");
        btn.textContent = "清空";
        bar.appendChild(btn);
      } else if (bar && !ui.roster.q && has) {
        bar.querySelector(".n-search-x").remove();
      }
    }
  }

  root.addEventListener("dblclick", (ev) => {
    const grip = ev.target.closest && ev.target.closest("[data-n-grip]");
    if (grip && root.contains(grip)) {
      applySideW(SIDEW_DEFAULT, true);
      toast("侧栏宽度已恢复");
    }
  });
  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("keydown", onKeyDown);
  root.addEventListener("keyup", onKeyUp);
  root.addEventListener("pointerdown", onPointerDown);
  root.addEventListener("change", onChange);
  root.addEventListener("input", onInput);

  off = store.on(onView);
  root.innerHTML = loadingHtml();

  const roleNow = store.me && store.me.role;
  if (roleNow === "nurse" || roleNow === "relief") ui.meName = store.me.name || "我";
  load();

  return function cleanup() {
    disposed = true;
    if (off) {
      try { off(); } catch (exc) { /* noop */ }
      off = null;
    }
    detachRelease();
    root.removeEventListener("click", onClick);
    root.removeEventListener("submit", onSubmit);
    root.removeEventListener("keydown", onKeyDown);
    root.removeEventListener("keyup", onKeyUp);
    root.removeEventListener("pointerdown", onPointerDown);
    root.removeEventListener("change", onChange);
    root.removeEventListener("input", onInput);
    clearMicTimer();
    if (ui.micState === "rec" || ui.micState === "starting") {
      Promise.resolve().then(() => Rec.stop()).catch(() => { /* noop */ });
    }
    ui.micState = "idle";
  };
}
