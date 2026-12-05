/* 登录 / 首次初始化 / 家属邀请 / 设备配对。
   四种入口共用一个视觉，差别只在字段。 */
import { get, post } from "../lib/api.js";
import { esc } from "../lib/dom.js";
import { toast } from "../lib/ui.js";
import { store } from "../lib/store.js";

function card(inner, opts) {
  const opts2 = opts || {};
  return (
    '<div class="auth"><div class="auth-card' + (opts2.wide ? " wide" : "") + '">' +
      '<div class="auth-brand"><b>接班</b><span>养老机构交接班记忆</span></div>' +
      inner +
    "</div></div>"
  );
}

function brandLead(text) {
  return '<p class="auth-lead">' + esc(text) + "</p>";
}

function go(path) {
  location.replace(path);
}

export function mountLogin(root) {
  root.innerHTML = card(
    brandLead("用机构发给你账号登录。护理员、替班、院长都从这里进。") +
    '<form id="loginForm" novalidate>' +
      '<div class="field"><label for="u">账号</label>' +
        '<input id="u" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="例如 lixiulian">' +
      "</div>" +
      '<div class="field"><label for="p">密码</label>' +
        '<input id="p" name="password" type="password" autocomplete="current-password" placeholder="至少 8 位，含字母和数字">' +
      "</div>" +
      '<div id="err" class="errline" hidden></div>' +
      '<button class="btn block lg" type="submit" id="submitBtn">登录</button>' +
    "</form>" +
    '<div class="demo-box" id="demoBox" hidden>' +
      '<div class="demo-head"><b>演示账号</b><span class="pill amber">开发模式</span></div>' +
      '<div class="demo-list" id="demoList"></div>' +
      '<p class="demo-note">点一下直接进入对应的端。正式部署请关闭 DEMO_MODE。</p>' +
    "</div>" +
    '<div class="auth-qr" id="qrBox" hidden>' +
      '<img src="/assets/family-app-qr.svg" alt="家属端安装包二维码" width="104" height="104">' +
      '<div class="auth-qr-copy">' +
        '<b>家属端 · 装到手机上</b>' +
        '<p>安卓手机扫码下载安装包；iPhone 不用装，直接用下面的「家属入口」在浏览器里看。</p>' +
      "</div>" +
    "</div>" +
    '<div class="auth-alt">' +
      '<a href="#" data-open="family">家属入口 · 用邀请码</a>' +
      '<a href="#" data-open="kiosk">床边平板 · 用配对码</a>' +
    "</div>" +
    '<div class="auth-foot">第一次部署？<a href="/setup">先建机构与院长账号</a></div>',
    {}
  );

  const form = root.querySelector("#loginForm");
  const err = root.querySelector("#err");
  const btn = root.querySelector("#submitBtn");

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const username = form.username.value.trim();
    const password = form.password.value;
    if (!username || !password) {
      err.textContent = "账号和密码都要填";
      err.hidden = false;
      return;
    }
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span> 正在登录';
    try {
      const data = await store.login(username, password);
      go(data.home || "/");
    } catch (exc) {
      err.textContent = exc.message || "登录失败";
      err.hidden = false;
      btn.disabled = false;
      btn.textContent = "登录";
    }
  });

  root.querySelectorAll("[data-open]").forEach((a) => {
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      if (a.dataset.open === "family") openFamilyJoin(root);
      else openKioskPair(root);
    });
  });

  loadDemo(root);
  showAppQr(root);
}

/* 家属端安装包二维码：只在真实域名下露出来。
   图里写死的是线上地址（/assets/family-app-qr.svg 是构建时按
   https://jieban.saidao.asia/dl/jieban-family.apk 生成的），
   本机或局域网 IP 打开时把它显示出来只会扫到一个连不上的地址，
   所以这里直接不渲染。换域名部署时重跑 scripts/make_qr.py 重生成。 */
function showAppQr(root) {
  const host = location.hostname;
  const isIp = /^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.includes(":");
  const looksPublic = host && host !== "localhost" && !isIp && !/\.local$/i.test(host)
    && host.includes(".");
  if (!looksPublic) return;
  const box = root.querySelector("#qrBox");
  if (box) box.hidden = false;
}

/* 演示账号：只有服务端开了 DEMO_MODE 且 seed_demo.py 跑过才会出现。
   正式部署里 /api/demo 直接 404，这个区块永远不显示。 */
async function loadDemo(root) {
  let data;
  try {
    data = await get("/api/demo");
  } catch (exc) {
    return;
  }
  const list = (data && data.accounts) || [];
  if (!list.length) return;
  const box = root.querySelector("#demoBox");
  const wrap = root.querySelector("#demoList");
  if (!box || !wrap) return;

  wrap.innerHTML = list.map((a, i) => (
    '<button type="button" class="demo-btn" data-demo="' + i + '">' +
      '<span><b>' + esc(a.label) + '</b><small>' + esc(a.username) + " · " + esc(a.title) + "</small></span>" +
      '<span class="demo-go">进入 →</span>' +
    "</button>"
  )).join("");
  box.hidden = false;

  wrap.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-demo]");
    if (!btn || btn.disabled) return;
    const account = list[Number(btn.dataset.demo)];
    if (!account) return;
    const original = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span> 登录中';
    try {
      const got = await store.login(account.username, account.password);
      location.replace(got.home || account.home || "/");
    } catch (exc) {
      toast(exc.message || "登录失败", "err");
      btn.disabled = false;
      btn.innerHTML = original;
    }
  });
}

function openFamilyJoin(root) {
  const box = root.querySelector(".auth-card");
  box.innerHTML =
    '<div class="auth-brand"><b>家属</b><span>看自己家那一位</span></div>' +
    brandLead("家属不用账号密码。扫描或输入家属群里的邀请码即可。") +
    '<form id="joinForm" novalidate>' +
      '<div class="field"><label for="c">邀请码</label>' +
        '<input id="c" name="code" placeholder="例如 ab12cd34ef" autocapitalize="none" spellcheck="false">' +
        '<span class="help">邀请码由机构或护理站发给你，一般 7 天内有效。</span>' +
      "</div>" +
      '<div id="err" class="errline" hidden></div>' +
      '<button class="btn block lg" type="submit">进入</button>' +
    "</form>" +
    '<div class="auth-alt"><a href="/login">返回员工登录</a></div>';

  const form = root.querySelector("#joinForm");
  const err = root.querySelector("#err");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const code = form.code.value.trim();
    if (!code) return;
    try {
      await post("/api/auth/join", { code });
      go("/family");
    } catch (exc) {
      err.textContent = exc.message || "邀请码无效";
      err.hidden = false;
    }
  });
}

function openKioskPair(root) {
  const box = root.querySelector(".auth-card");
  box.innerHTML =
    '<div class="auth-brand"><b>床边</b><span>把这台设备绑到一张床</span></div>' +
    brandLead("这一步是设备绑定，只需要做一次。配对码由院长在「名册 · 床边设备」里生成。") +
    '<form id="pairForm" novalidate>' +
      '<div class="field"><label for="k">6 位配对码</label>' +
        '<input id="k" name="code" inputmode="numeric" autocomplete="one-time-code" placeholder="000000" maxlength="6">' +
        '<span class="help">配对码 15 分钟内有效，一台设备只绑一张床。</span>' +
      "</div>" +
      '<div id="err" class="errline" hidden></div>' +
      '<button class="btn block lg" type="submit">绑定这台设备</button>' +
    "</form>" +
    '<div class="auth-alt"><a href="/login">返回员工登录</a></div>';

  const form = root.querySelector("#pairForm");
  const err = root.querySelector("#err");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const code = form.code.value.trim();
    if (code.length !== 6) {
      err.textContent = "配对码是 6 位数字";
      err.hidden = false;
      return;
    }
    try {
      await post("/api/auth/pair", { code });
      go("/elder");
    } catch (exc) {
      err.textContent = exc.message || "配对失败";
      err.hidden = false;
    }
  });
}

export function mountSetup(root) {
  root.innerHTML = card(
    brandLead("第一次启动，先建机构和院长账号。建好之后，院长再添加楼层、床位、员工和老人档案。") +
    '<form id="setupForm" novalidate>' +
      '<div class="field"><label for="orgName">机构名称</label>' +
        '<input id="orgName" name="orgName" placeholder="例如 金水阳光护理院" autocomplete="organization">' +
      "</div>" +
      '<div class="form-row">' +
        '<div class="field"><label for="shortName">简称（可不填）</label>' +
          '<input id="shortName" name="shortName" placeholder="阳光护理院"></div>' +
        '<div class="field"><label for="setupCode">初始化口令（如已设置）</label>' +
          '<input id="setupCode" name="setupCode" placeholder="没有就留空"></div>' +
      "</div>" +
      '<div class="field"><label for="adminName">院长姓名</label>' +
        '<input id="adminName" name="adminName" placeholder="例如 张院长">' +
      "</div>" +
      '<div class="form-row">' +
        '<div class="field"><label for="username">登录账号</label>' +
          '<input id="username" name="username" autocapitalize="none" spellcheck="false" placeholder="小写字母、数字，3 位以上"></div>' +
        '<div class="field"><label for="password">密码</label>' +
          '<input id="password" name="password" type="password" autocomplete="new-password" placeholder="至少 8 位，含字母和数字"></div>' +
      "</div>" +
      '<div id="err" class="errline" hidden></div>' +
      '<button class="btn block lg" type="submit">建好，进入院长端</button>' +
    "</form>" +
    '<div class="auth-foot">已经有机构了？<a href="/login">直接登录</a></div>',
    { wide: true }
  );

  const form = root.querySelector("#setupForm");
  const err = root.querySelector("#err");
  const btn = form.querySelector("button[type=submit]");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const payload = {
      orgName: form.orgName.value.trim(),
      shortName: form.shortName.value.trim(),
      adminName: form.adminName.value.trim(),
      username: form.username.value.trim(),
      password: form.password.value,
      setupCode: form.setupCode.value.trim(),
    };
    if (!payload.orgName || !payload.adminName || !payload.username || !payload.password) {
      err.textContent = "机构名称、院长姓名、账号、密码都要填";
      err.hidden = false;
      return;
    }
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span> 正在初始化';
    try {
      await post("/api/setup", payload);
      toast("机构已建好", "ok");
      go("/admin");
    } catch (exc) {
      err.textContent = exc.message || "初始化失败";
      err.hidden = false;
      btn.disabled = false;
      btn.textContent = "建好，进入院长端";
    }
  });
}

export async function mountJoin(root, code) {
  root.innerHTML = card(
    brandLead("正在用邀请码进入家属端…") +
    '<div id="status" class="note">请稍候</div>'
  );
  const status = root.querySelector("#status");
  if (!code) {
    root.innerHTML = card(
      brandLead("这个链接缺邀请码。让机构重新发你一条，或者手动输入。") +
      '<div class="field"><label for="c">邀请码</label><input id="c" name="code"></div>' +
      '<button class="btn block" id="go">进入</button>'
    );
    root.querySelector("#go").addEventListener("click", () => {
      const value = root.querySelector("#c").value.trim();
      if (value) location.replace("/join?code=" + encodeURIComponent(value));
    });
    return;
  }
  try {
    await post("/api/auth/join", { code });
    status.textContent = "已加入，正在打开…";
    go("/family");
  } catch (exc) {
    root.innerHTML = card(
      brandLead(exc.message || "邀请码无效或已过期") +
      '<div class="auth-alt"><a href="/login">返回登录</a></div>'
    );
  }
}

/* 未初始化时由 app.js 直接调用；这里留一个探测，避免两处逻辑漂移。 */
export async function needsSetup() {
  try {
    const data = await get("/api/bootstrap");
    return !!data.needsSetup;
  } catch (exc) {
    return false;
  }
}
