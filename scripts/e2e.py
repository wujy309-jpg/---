#!/usr/bin/env python3
"""
端到端冒烟测试。真的起服务、真的发 HTTP 请求，只用标准库。

    python3 scripts/e2e.py            # 随机端口 + 临时库
    PORT=8500 python3 scripts/e2e.py  # 指定端口

它守的是单元测试覆盖不到的那一半：
    初始化 → 建名册 → 三个账号登录 → 一次完整交班 → 家属只看到自己那位
    → 床边设备配对 → 家属更正探视 → 替班确认 → 越权/CSRF/跨站全部挡住

CI 和发版前都跑这一条。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []
CHECKS = 0


def check(name, ok, detail=""):
    global CHECKS
    CHECKS += 1
    if ok:
        print("  ok  %s" % name)
    else:
        print("  FAIL %s %s" % (name, detail))
        FAILS.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = ""
        self.csrf = ""

    def call(self, method, path, body=None, csrf=None, headers=None, raw=False):
        head = {"Content-Type": "application/json"}
        if self.cookie:
            head["Cookie"] = self.cookie
        if csrf is not None:
            head["X-CSRF-Token"] = csrf
        for key, value in (headers or {}).items():
            head[key] = value
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=head, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                status = resp.status
                payload = resp.read()
                setcookie = resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            status = exc.code
            payload = exc.read()
            setcookie = exc.headers.get("Set-Cookie")
        if setcookie:
            self.cookie = setcookie.split(";")[0]
        if raw:
            return status, payload.decode("utf-8", "ignore"), setcookie
        try:
            parsed = json.loads(payload or b"{}")
        except ValueError:
            parsed = {"raw": payload[:200].decode("utf-8", "ignore")}
        if isinstance(parsed, dict) and parsed.get("csrf"):
            self.csrf = parsed["csrf"]
        return status, parsed, setcookie

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, csrf=None, **kw):
        return self.call("POST", path, body=body or {}, csrf=csrf, **kw)

    def login(self, username, password):
        status, data, _ = self.post("/api/auth/login", {"username": username, "password": password})
        if status == 200:
            self.csrf = data.get("csrf", "")
        return status, data

    def me(self):
        status, data, _ = self.get("/api/me")
        if status == 200:
            self.csrf = data.get("csrf", "")
        return status, data

    def view(self):
        return self.get("/api/view")

    def act(self, action, **payload):
        body = {"action": action}
        body.update(payload)
        return self.post("/api/act", body, csrf=self.csrf)


def wait_up(client, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            status, data, _ = client.get("/api/health")
            if status == 200 and data.get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def _read_response(sock):
    """读一条 HTTP 响应，返回（状态码，正文）。只为冒烟测试服务，够用就行。"""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    parts = lines[0].split() if lines else []
    status = int(parts[1]) if len(parts) > 1 else 0
    length = 0
    for line in lines[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
    while len(body) < length:
        chunk = sock.recv(65536)
        if not chunk:
            break
        body += chunk
    return status, body[:length]


def keepalive_logout_then_login(port):
    """同一条 keep-alive 连接上先退出登录，再打开登录页。

    请求体没读干净时，第二条请求会被读成 `{}GET /login`，
    服务端回 501「不支持的方法」——这就是「点退出就报错」的成因。
    """
    host = "127.0.0.1"
    body = b"{}"
    first = (
        "POST /api/auth/logout HTTP/1.1\r\nHost: %s:%d\r\n"
        "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (host, port, len(body))
    ).encode("ascii") + body
    second = ("GET /login HTTP/1.1\r\nHost: %s:%d\r\nConnection: close\r\n\r\n"
              % (host, port)).encode("ascii")
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(first)
        status1, _ = _read_response(sock)
        sock.sendall(second)
        status2, _ = _read_response(sock)
    return status1, status2


def main():
    port = int(os.environ.get("PORT") or free_port())
    db = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    env = dict(os.environ)
    env.update({
        "PORT": str(port),
        "HOST": "127.0.0.1",
        "JB_DB": db,
        "ASR_PROVIDER": "off",
        "JB_LOG": "off",
        "PYTHONUNBUFFERED": "1",
    })
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)
    env.pop("SETUP_CODE", None)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server", "app.py")],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    admin = Client(base)
    try:
        if not wait_up(admin):
            print("服务没起来：")
            print((proc.stdout.read(4000) if proc.stdout else b"").decode("utf-8", "ignore"))
            return 1

        print("初始化")
        status, data, _ = admin.get("/api/bootstrap")
        check("全新部署需要初始化", status == 200 and data.get("needsSetup") is True)
        status, data, _ = admin.get("/", raw=True)
        check("首页返回应用壳", status == 200 and 'id="app"' in data)
        status, css, _ = admin.get("/assets/styles/app.css", raw=True)
        check("静态样式可取", status == 200 and "topbar" in css)
        status, js, _ = admin.get("/app.js", raw=True)
        check("应用入口可取", status == 200 and "/api/bootstrap" in js)

        status, data, cookie = admin.post("/api/setup", {
            "orgName": "金水阳光护理院", "shortName": "阳光",
            "adminName": "张院长", "username": "zhang", "password": "jieban2026"})
        check("初始化成功", status == 200 and data.get("ok") and admin.cookie, (status, data))
        check("会话 Cookie 是 HttpOnly", cookie and "HttpOnly" in cookie, cookie)
        status, data = admin.me()
        check("管理员身份正确", data.get("session", {}).get("role") == "admin")
        status, data, _ = admin.post("/api/setup", {
            "orgName": "第二家", "adminName": "李", "username": "li2", "password": "jieban2026"})
        check("不能重复初始化", status == 409, status)

        print("建名册")
        status, data, _ = admin.post("/api/admin/floors", {"op": "create", "name": "一楼"}, csrf=admin.csrf)
        check("新增楼层", status == 200, data)
        status, data, _ = admin.post("/api/admin/teams", {"op": "create", "name": "甲班"}, csrf=admin.csrf)
        check("新增班组", status == 200, data)
        bed_ids = {}
        for code in (3, 4, 5):
            status, data, _ = admin.post("/api/admin/beds",
                                         {"op": "create", "code": code, "room": "10%d" % code},
                                         csrf=admin.csrf)
            check("新增 %d 床" % code, status == 200, data)
        status, data, _ = admin.post("/api/admin/beds", {"op": "create", "code": 3}, csrf=admin.csrf)
        check("床位号重复被拒", status == 400, (status, data))

        status, data, _ = admin.get("/api/admin/roster")
        roster = data.get("roster") or {}
        check("名册读得出来", status == 200 and len(roster.get("beds", [])) == 3)
        bed_ids = {b["code"]: b["id"] for b in roster["beds"]}

        for name, code in (("王秀兰", 3), ("陈桂兰", 4)):
            status, data, _ = admin.post("/api/admin/residents", {
                "op": "create", "name": name, "bed_id": bed_ids[code], "age": 80,
                "tag": "高血压", "note": "她叫王老师，别叫奶奶", "visit_slot": "周三上午"}, csrf=admin.csrf)
            check("建老人档案：%s" % name, status == 200, data)
        status, data, _ = admin.post("/api/admin/residents", {
            "op": "create", "name": "重复的人", "bed_id": bed_ids[3]}, csrf=admin.csrf)
        check("一张床只能住一个人", status == 400, (status, data))

        for username, name, role, staff_no in (("lixiulian", "李秀莲", "nurse", "HL-0731"),
                                               ("xiaozhou", "小周", "relief", "HL-0812")):
            status, data, _ = admin.post("/api/admin/staff", {
                "op": "create", "display_name": name, "username": username,
                "password": "jieban2026", "role": role, "staff_no": staff_no}, csrf=admin.csrf)
            check("建账号：%s" % name, status == 200, data)

        status, data, _ = admin.get("/api/admin/roster")
        check("员工带工号", any(s.get("staff_no") == "HL-0731" for s in data["roster"]["staff"]),
              data["roster"].get("staff"))

        status, data, _ = admin.get("/api/admin/roster")
        check("名册人数正确", data["roster"]["counts"]["residents"] == 2
              and data["roster"]["counts"]["beds"] == 3)

        print("护理端交班")
        nurse = Client(base)
        status, data = nurse.login("lixiulian", "jieban2026")
        check("护理员登录", status == 200 and data.get("home") == "/nurse", data)
        status, data = nurse.me()
        check("护理员身份", data.get("session", {}).get("role") == "nurse")
        status, data, _ = nurse.view()
        view = data.get("view") or {}
        check("护理端看到两位老人", len(view.get("residents", [])) == 2)
        status, data, _ = nurse.act("nurse.say", text="3 床今天咳嗽，痰偏黄，晚上每两小时看一下痰")
        check("口述被接住", status == 200 and data["view"]["nurse"]["slots"]["todo"])
        status, data, _ = nurse.act("nurse.say", text="其他几位都正常")
        view = data.get("view") or {}
        sheet = view.get("handover") or {}
        check("交接单生成", status == 200 and sheet.get("bed") == 3, sheet)
        check("交接单保留口述要点", any("痰" in i["t"] for i in sheet.get("items3", [])))
        check("交接单带床号与作者", "3 床" in (sheet.get("bedLabel") or "") and sheet.get("by") == "李秀莲")
        status, data, _ = nurse.act("nurse.note", bed=3, text="早饭吃了一碗粥、半个馒头", kind="meal")
        check("护理记录能落库", status == 200)
        status, data, _ = nurse.act("nurse.confirm")
        check("交班的人不能替接班的人签字", status == 403, status)
        status, data, _ = nurse.post("/api/admin/roster", {"op": "create"}, csrf=nurse.csrf)
        check("护理员不能改名册", status == 403, status)

        print("家属端")
        status, data, _ = admin.post("/api/admin/families", {
            "op": "invite", "resident_id": resident_id(admin),
            "name": "王芳", "relation": "女儿", "phone": "13800006721", "days": 7}, csrf=admin.csrf)
        invite = data.get("code")
        check("生成家属邀请码", status == 200 and bool(invite), data)
        family = Client(base)
        status, data, _ = family.post("/api/auth/join", {"code": invite})
        check("家属用邀请码加入", status == 200 and family.cookie, data)
        status, data = family.me()
        check("家属身份绑定到老人", data.get("session", {}).get("bed") == 3
              and data.get("session", {}).get("residentName") == "王秀兰", data)
        status, data, _ = family.view()
        fview = data.get("view") or {}
        check("家属只看到自己那一位", fview.get("resident", {}).get("name") == "王秀兰")
        check("家属看得到今晚安排", "痰" in (fview.get("watch") or ""), fview.get("watch"))
        check("家属看得到今天护理记录", "粥" in (fview.get("today") or ""), fview.get("today"))
        timeline = " ".join(x["text"] for x in fview.get("timeline", []))
        check("家属时间线不含别人", "陈桂兰" not in timeline and "4 床" not in timeline)
        status, data, _ = family.act("nurse.say", text="我不该能交班")
        check("家属不能交班", status == 403, status)
        status, data, _ = family.act("family.change", raw="改成周五下午")
        check("家属能改探视时间", status == 200 and data["view"]["visit"] == "周五下午", data.get("view", {}).get("visit"))
        status, data, _ = family.act("family.undo")
        check("家属能撤销", status == 200 and data["view"]["visit"] == "周三上午")

        print("家属扫码绑定")
        status, data, _ = admin.post("/api/admin/families", {
            "op": "elder_code", "resident_id": resident_id(admin)}, csrf=admin.csrf)
        scan_code = data.get("code")
        check("按老人生成短时绑定码", status == 200 and bool(scan_code) and scan_code.startswith("eb_"),
              data)
        scan = Client(base)
        status, data, _ = scan.post("/api/auth/join", {"code": scan_code})
        check("扫码先确认绑到哪位老人、要家属填身份",
              status == 200 and data.get("needsProfile") is True and data.get("bed") == 3, data)
        check("没填身份之前不发会话", not scan.cookie)
        status, data, _ = scan.post("/api/auth/join", {
            "code": scan_code, "name": "王强", "relation": "儿子"})
        check("填完身份才绑定成功", status == 200 and bool(scan.cookie), data)
        status, data = scan.me()
        check("扫码家属绑定到同一位老人",
              data.get("session", {}).get("bed") == 3
              and data.get("session", {}).get("residentName") == "王秀兰", data)
        status, data, _ = admin.get(
            "/api/admin/families/qr?code=" + scan_code, raw=True)
        check("绑定码能出二维码", status == 200 and "<svg" in data, status)

        print("床边设备")
        status, data, _ = admin.post("/api/admin/kiosks",
                                     {"op": "pair_code", "bed_id": bed_ids[3], "minutes": 15},
                                     csrf=admin.csrf)
        pair = data.get("code")
        check("生成 6 位配对码", status == 200 and len(pair or "") == 6, data)
        kiosk = Client(base)
        status, data, _ = kiosk.post("/api/auth/pair", {"code": pair})
        check("设备配对成功", status == 200 and kiosk.cookie, data)
        status, data, _ = kiosk.view()
        eview = data.get("view") or {}
        check("设备绑定到 3 床", eview.get("bed") == 3 and eview.get("resident") == "王秀兰", eview)
        status, data, _ = kiosk.act("elder.say", text="我女儿今天来接我吗")
        check("老人说话有回应", status == 200 and data["view"].get("say"), data.get("view", {}).get("say"))
        status, data, _ = kiosk.act("elder.call")
        check("老人能叫护士", status == 200)
        status, data, _ = family.get("/api/notify?after=0&wait=0")
        kinds = [i["kind"] for i in (data.get("items") or [])]
        check("家属收到通知", "handover" in kinds and "pending" in kinds, kinds)
        status, data, _ = family.view()
        pending = data["view"].get("pending") or []
        check("家属有待确认条目", len(pending) >= 1, pending)
        if pending:
            index = pending[0]["i"]
            status, data, _ = family.act("family.resolve", index=index, accept=True)
            check("家属能确认或更正", status == 200)

        print("替班与院长")
        relief = Client(base)
        status, data = relief.login("xiaozhou", "jieban2026")
        check("替班登录", status == 200 and data.get("home") == "/nurse")
        status, data, _ = relief.view()
        rview = data.get("view") or {}
        check("替班看到交接单", rview.get("brief", {}).get("hasHandover") is True)
        check("替班需要确认", rview.get("confirm", {}).get("needed") is True)
        status, data, _ = relief.act("nurse.confirm")
        check("替班确认接班", status == 200 and data["view"]["confirm"]["by"] == "小周")
        status, data, _ = admin.view()
        check("院长看到已确认", data["view"]["stats"]["confirmed"] is True)
        sheet = (data["view"].get("handovers") or [{}])[0]
        check("账本上写的是工号，不是数据库 id", sheet.get("byId") == "HL-0731",
              sheet.get("byId"))

        print("往期与查账")
        view = data["view"]
        days = view.get("archive") or []
        today = view.get("todayKey")
        check("院长往期里有今天这一份",
              bool(days) and days[0].get("dateKey") == today, days[:1])
        check("今天这一份还在长，不标定稿", days and days[0].get("frozen") is False)
        check("往期快照带着那天的确认回执与工号",
              bool(days) and days[0]["stats"].get("confirmedById"), days[0]["stats"])
        status, data, _ = admin.get("/api/admin/day?q=" + urllib.request.quote("今天"))
        check("查账：说「今天」就查得到", status == 200 and data.get("found") is True, data)
        status, data, _ = admin.get("/api/admin/day?q=" + urllib.request.quote("上次那事"))
        check("查账：听不懂就说听不懂，不猜最近一天",
              status == 200 and data.get("dateKey") is None, data)
        status, data, _ = admin.get("/api/admin/day?q=" + urllib.request.quote("12/31"))
        check("查账：那天没存档就直说没有",
              status == 200 and data.get("dateKey") and data.get("found") is False, data)

        print("连接复用")
        first, second = keepalive_logout_then_login(port)
        check("退出之后用同一条连接打开登录页", first == 200 and second == 200,
              "退出 %s，登录页 %s" % (first, second))

        print("安全边界")
        anon = Client(base)
        status, data, _ = anon.view()
        check("没有会话读不到视图", status == 401)
        status, data, _ = anon.get("/api/view?t=nurse-li")
        check("URL 凭证不再被接受", status == 401, status)
        status, data, _ = nurse.act("nurse.next")
        check("正常动作可用", status in (200, 400), status)
        status, data, _ = nurse.post("/api/act", {"action": "nurse.next"}, csrf="wrong")
        check("CSRF 不对被拒", status == 403, status)
        status, data, _ = nurse.post("/api/act", {"action": "nurse.next"},
                                     csrf=nurse.csrf, headers={"Origin": "http://evil.example"})
        check("跨站请求被拒", status == 403, status)
        status, data, _ = admin.get("/api/nope")
        check("未知接口 404", status == 404, status)
        status, data, _ = admin.get("/console/")
        check("演示控制台不存在", status == 404, status)
        status, data, _ = admin.get("/api/demo")
        check("演示账号接口默认关闭", status == 404, status)
        status, data, _ = admin.get("/nurse", raw=True)
        check("护士页由同一个前端壳接管", status == 200 and 'id="app"' in data)
        status, data, _ = anon.get("/join?code=abcdef1234", raw=True)
        check("家属邀请链接能直接打开（App 深链与浏览器共用这一个地址）",
              status == 200 and 'id="app"' in data, status)
        status, data, _ = admin.get("/api/admin/roster")
        check("管理员能改名册", status == 200)
        audit = [row["action"] for row in data["roster"].get("audit", [])]
        check("管理操作有审计", "bed.create" in audit and "resident.create" in audit, audit[:5])

        print("批量导入")
        roster_text = "11 周玉梅 女 76 轻度认知障碍\n12 孙尽忠 男 84 髋关节术后\n"
        status, data, _ = admin.post("/api/admin/import",
                                     {"op": "residents", "text": roster_text}, csrf=admin.csrf)
        report = (data or {}).get("report") or {}
        check("粘贴导入建好床和档案",
              status == 200 and report.get("bedsCreated") == 2 and report.get("residentsCreated") == 2,
              (status, report))
        status, data, _ = admin.get("/api/admin/roster")
        imported = {b["code"]: b.get("resident_name") for b in data["roster"]["beds"]}
        check("导入的两位挂在自己的床上",
              imported.get(11) == "周玉梅" and imported.get(12) == "孙尽忠", imported)

        status, data, _ = admin.post("/api/admin/import",
                                     {"op": "residents", "text": roster_text}, csrf=admin.csrf)
        report = (data or {}).get("report") or {}
        check("同一份名单导两遍不会重复建",
              status == 200 and report.get("residentsCreated") == 0 and len(report.get("skipped") or []) == 2,
              report)

        status, data, _ = admin.post("/api/admin/import",
                                     {"op": "residents", "text": "11 陈桂兰 女 81\n"},
                                     csrf=admin.csrf)
        report = (data or {}).get("report") or {}
        check("别人住着的床不会被覆盖",
              report.get("residentsCreated") == 0 and len(report.get("errors") or []) == 1, report)

        status, data, _ = admin.post("/api/admin/import",
                                     {"op": "residents", "text": "张三 男 86\n13\n13 赵秀芝 女 88\n" + roster_text},
                                     csrf=admin.csrf)
        report = (data or {}).get("report") or {}
        check("坏行只报错、不影响其他行",
              len(report.get("errors") or []) == 2 and report.get("read") >= 2, report)

        status, data, _ = admin.get("/api/admin/roster")
        audit = [row["action"] for row in data["roster"].get("audit", [])]
        check("批量导入留审计", "roster.import" in audit, audit[:6])
        status, data, _ = admin.post("/api/admin/import", {"op": "residents", "text": ""},
                                     csrf=admin.csrf)
        check("空名单不报错也不建东西",
              status == 200 and ((data or {}).get("report") or {}).get("read") == 0, data)

        print()
        if FAILS:
            print("%d/%d 项失败：%s" % (len(FAILS), CHECKS, "、".join(FAILS)))
            return 1
        print("%d 项全部通过" % CHECKS)
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        try:
            os.unlink(db)
        except OSError:
            pass


def resident_id(client):
    """取 3 床那位老人的数据库 id。"""
    status, data, _ = client.get("/api/admin/roster")
    for row in (data.get("roster") or {}).get("residents", []):
        if row.get("bed_code") == 3:
            return row["id"]
    return 0


if __name__ == "__main__":
    sys.exit(main())
