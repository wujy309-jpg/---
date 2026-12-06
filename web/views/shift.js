/* 交班打卡：点顶栏「交班」→ 正中间弹窗 → 扫脸下班 → 换人扫脸上班。

   摄像头只是「确认是这个人」的一步，认的还是登录态；没有摄像头时不假装
   扫脸，直接说明「摄像头没开」，让人按一下打卡——演示环境经常没有镜头。
   打卡只记一笔事件，不改交接单：交接单归接班的人确认。 */
import { get } from "../lib/api.js";
import { store } from "../lib/store.js";
import { esc } from "../lib/dom.js";

const COUNT = 3;
let overlay = null;
let accountsCache = null;
let stream = null;
let timers = [];

function clearTimers() {
  timers.forEach((t) => clearTimeout(t));
  timers = [];
}

function stopCam() {
  if (stream) {
    stream.getTracks().forEach((t) => { try { t.stop(); } catch (exc) { /* noop */ } });
    stream = null;
  }
}

export function closeShift() {
  clearTimers();
  stopCam();
  if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
  overlay = null;
}

function shell(html) {
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = "shift-ov";
    overlay.setAttribute("data-shift", "1");
    overlay.addEventListener("click", (ev) => {
      // 点卡片外面**不关**：打卡是「人还在岗」的确认，误触一下不该把流程丢掉。
      // 只有右上角的 × 能退（closeShift）。
      // 名单是后填进去的，用事件代理：换一批人也不用重新绑。
      const pick = ev.target.closest ? ev.target.closest("[data-u]") : null;
      if (pick && overlay.contains(pick)) {
        const acc = (accountsCache || []).find((a) => a.username === pick.getAttribute("data-u"));
        if (acc) clockIn(acc);
      }
    });
    document.body.appendChild(overlay);
  }
  overlay.innerHTML = '<div class="shift-card" role="dialog" aria-modal="true">' + html + "</div>";
  return overlay;
}

function head(title) {
  return (
    '<div class="shift-h"><b>' + esc(title) + "</b>" +
      '<button class="shift-x" type="button" aria-label="关闭">×</button></div>'
  );
}

function camBlock(note) {
  return (
    '<div class="shift-cam">' +
      '<video autoplay muted playsinline></video>' +
      '<img class="shift-shot" alt="" hidden>' +
      '<div class="shift-ring"></div>' +
      '<div class="shift-cam-note"' + (note ? "" : " hidden") + ">" + esc(note || "") + "</div>" +
      '<div class="shift-count" hidden></div>' +
    "</div>"
  );
}

async function startCam() {
  const video = overlay && overlay.querySelector("video");
  const note = overlay && overlay.querySelector(".shift-cam-note");
  if (!video || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    if (note) { note.hidden = false; note.textContent = "这个浏览器没有摄像头权限接口"; }
    return false;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
      audio: false,
    });
    video.srcObject = stream;
    await video.play().catch(() => {});
    if (note) note.hidden = true;
    return true;
  } catch (exc) {
    if (note) {
      note.hidden = false;
      note.textContent = "摄像头没开（" + (exc && exc.name ? exc.name : "被拒绝") + "），可以直接打卡";
    }
    return false;
  }
}

/* 三秒倒计时：镜头里有一只手在晃也认得出，心里也有底。 */
function countdown(btn, done) {
  const box = overlay.querySelector(".shift-count");
  const video = overlay.querySelector("video");
  let left = COUNT;
  btn.disabled = true;
  btn.textContent = "正在识别…";
  if (box) {
    box.hidden = false;
    box.textContent = String(left);
  }
  if (video && video.classList) video.classList.add("is-scanning");
  const step = () => {
    left -= 1;
    if (left > 0) {
      if (box) box.textContent = String(left);
      timers.push(setTimeout(step, 800));
      return;
    }
    if (box) box.hidden = true;
    if (video && video.classList) video.classList.remove("is-scanning");
    done();
  };
  timers.push(setTimeout(step, 800));
}

function grab() {
  const video = overlay.querySelector("video");
  const shot = overlay.querySelector(".shift-shot");
  if (!video || !shot || !video.videoWidth) return;
  const cv = document.createElement("canvas");
  cv.width = 480;
  cv.height = 360;
  const ctx = cv.getContext("2d");
  ctx.translate(cv.width, 0);
  ctx.scale(-1, 1);
  const ratio = Math.max(cv.width / video.videoWidth, cv.height / video.videoHeight);
  const w = video.videoWidth * ratio;
  const h = video.videoHeight * ratio;
  ctx.drawImage(video, (cv.width - w) / 2, (cv.height - h) / 2, w, h);
  shot.src = cv.toDataURL("image/jpeg", 0.82);
  shot.hidden = false;
  stopCam();
}

function errorLine(message) {
  const el = overlay.querySelector(".shift-err");
  if (el) el.textContent = message || "";
  return el;
}

function bindClose() {
  const btn = overlay.querySelector(".shift-x");
  if (btn) btn.addEventListener("click", closeShift);
}

/* 名单只读一次：打开弹窗时先预取，打完卡这一步就不用等接口。 */
async function loadAccounts() {
  if (accountsCache) return accountsCache;
  try {
    const data = await get("/api/demo");
    accountsCache = (data && data.accounts) || [];
  } catch (exc) {
    accountsCache = [];
  }
  return accountsCache;
}

/* 页面一进来就把名单读好，别等人打完卡再等接口。 */
loadAccounts();

/* ── 第一幕：下班 ───────────────────────────────────────────── */
export function openShiftOut() {
  clearTimers();
  stopCam();
  const me = store.me || { name: "", title: "" };
  loadAccounts();
  shell(
    head("交班打卡") +
      camBlock("正在开摄像头…") +
      '<div class="shift-who">' + esc(me.name || "") +
        '<span>' + esc(me.title || "") + "</span></div>" +
      '<div class="shift-tip">请正对镜头，保持两秒；打完卡把岗位交给下一位。</div>' +
      '<div class="shift-err"></div>' +
      '<button class="btn block shift-go" type="button">扫脸打卡下班</button>'
  );
  bindClose();
  startCam();

  overlay.querySelector(".shift-go").addEventListener("click", (ev) => {
    const btn = ev.currentTarget;
    errorLine("");
    countdown(btn, async () => {
      grab();
      try {
        await store.act("shift.out", {});
        kiosk();
      } catch (exc) {
        btn.disabled = false;
        btn.textContent = "扫脸打卡下班";
        errorLine(exc && exc.message ? exc.message : "打卡没成功，再试一次");
      }
    });
  });
}

/* ── 第二幕：等下一个 —— 谁扫脸谁上班 ───────────────────────────── */
async function kiosk() {
  const me = store.me || { name: "" };
  const at = store.view && store.view.clock ? store.view.clock : "";
  shell(
    head("已下班") +
      '<div class="shift-done">' +
        '<div class="shift-check">✓</div>' +
        "<b>" + esc(me.name || "") + " 已下班</b>" +
        "<span>" + esc(at) + " · 本班记录已保存</span>" +
      "</div>" +
      '<div class="shift-tip shift-tip-strong">请下一位护理员扫脸打卡上班</div>' +
      '<div class="shift-list"><div class="shift-empty">正在读取本班人员…</div></div>' +
      '<div class="shift-err"></div>' +
      '<button class="btn block shift-back" type="button">还没交接完，返回</button>'
  );
  bindClose();

  overlay.querySelector(".shift-back").addEventListener("click", closeShift);

  const accounts = await loadAccounts();

  const list = overlay.querySelector(".shift-list");
  if (!accounts.length) {
    list.innerHTML =
      '<div class="shift-empty">这里只认账号密码登录。换人上班请点「退出」回到登录页。</div>';
    return;
  }

  list.innerHTML = accounts
    .filter((a) => (a.role === "nurse" || a.role === "relief") && String(a.label || "").indexOf(me.name || "") < 0)
    .map((a) =>
      '<button class="shift-person" type="button" data-u="' + esc(a.username) + '">' +
        '<b>' + esc(a.label || a.username) + "</b>" +
        "<span>" + esc(a.title || "") + "</span>" +
      "</button>")
    .join("");


}

/* ── 第三幕：上班 ───────────────────────────────────────────── */
function clockIn(acc) {
  clearTimers();
  stopCam();
  shell(
    head("上班打卡") +
      camBlock("正在开摄像头…") +
      '<div class="shift-who">' + esc(acc.label || acc.username) +
        "<span>" + esc(acc.title || "护理员") + "</span></div>" +
      '<div class="shift-tip">请本人正对镜头，确认后开始这一班。</div>' +
      '<div class="shift-err"></div>' +
      '<button class="btn block shift-go" type="button">扫脸打卡上班</button>'
  );
  bindClose();
  startCam();

  overlay.querySelector(".shift-go").addEventListener("click", (ev) => {
    const btn = ev.currentTarget;
    errorLine("");
    countdown(btn, async () => {
      grab();
      try {
        const got = await store.login(acc.username, acc.password);
        location.replace((got && got.home) || "/nurse");
      } catch (exc) {
        btn.disabled = false;
        btn.textContent = "扫脸打卡上班";
        errorLine(exc && exc.message ? exc.message : "登录没成功，再试一次");
      }
    });
  });
}
