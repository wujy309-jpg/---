#!/usr/bin/env python3
"""
端到端冒烟测试。真的起服务、真的发 HTTP 请求，不用任何第三方库。

    python3 scripts/e2e.py            # 默认随机端口 + 临时库
    PORT=8500 python3 scripts/e2e.py  # 指定端口

它守的是「单元测试覆盖不到的那一半」：会话怎么换、谁被挡在 403、
一次完整交班是否真的落成交接单、确认是不是接班的人签的。

CI 里跑这一条，演示前也跑这一条。
"""
import json
import os
import socket
import subprocess
import threading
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
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        FAILS.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base):
        self.base = base

    def call(self, method, path, body=None, sid=None):
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Authorization"] = "Bearer " + sid
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.load(resp), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            try:
                payload = json.load(exc)
            except Exception:
                payload = {"raw": exc.read()[:200].decode("utf-8", "ignore")}
            return exc.code, payload, dict(exc.headers)

    def text(self, path):
        req = urllib.request.Request(self.base + path)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")

    def login(self, token):
        status, data, _ = self.call("POST", "/api/session", {"token": token})
        return status, data.get("sid"), data


def wait_up(client, seconds=15):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            status, data, _ = client.call("GET", "/api/health")
            if status == 200 and data.get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def main():
    port = int(os.environ.get("PORT") or free_port())
    db = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    env = dict(os.environ)
    env.update({
        "PORT": str(port),
        "HOST": "127.0.0.1",
        "JB_DB": db,
        # 固定演示时刻：16:20 属于早班（16:00–16:30 是交班窗口）
        "JB_CLOCK": "16:20",
        "ASR_PROVIDER": "off",
        "JB_LOG": "off",
        "PYTHONUNBUFFERED": "1",
    })
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server", "app.py")],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    client = Client("http://127.0.0.1:%d" % port)
    try:
        if not wait_up(client):
            print("服务没起来：")
            print(proc.stdout.read().decode("utf-8", "ignore")[:2000] if proc.stdout else "")
            return 1

        print("会话与边界")
        status, page = client.text("/nurse/?t=nurse-li")
        check("页面能打开", status == 200 and "接班" in page)

        status, data, _ = client.call("GET", "/api/view?t=nurse-li")
        check("URL 凭证调接口被拒", status == 401, data)

        status, data, _ = client.call("POST", "/api/session", {"token": "不是我的凭证"})
        check("伪造设备凭证换不到会话", status == 401, data)

        status, sid, data = client.login("nurse-li")
        check("护士换到会话", status == 200 and bool(sid))
        status, view, _ = client.call("GET", "/api/view", sid=sid)
        check("带会话能拉视图", status == 200 and view.get("ok"))
        nurse = view["view"]
        check("班次按真实时刻推导", nurse["shift"]["name"] == "早班", nurse["shift"])
        check("时刻是 ISO", "T" in nurse["clockAt"], nurse["clockAt"])
        check("名册来自种子", len(nurse["residents"]) == 6, len(nurse["residents"]))

        fam_sid = client.login("fam-daughter")[1]
        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.say", "text": "x"}, sid=fam_sid)
        check("家属端交不了班（403）", status == 403, data)

        elder_sid = client.login("elder-wang")[1]
        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.say", "text": "x"}, sid=elder_sid)
        check("老人端交不了班（403）", status == 403, data)
        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.next"}, sid=elder_sid)
        check("老人端没有「播下一句」这个动作了", status == 403, data)

        console_sid = client.login("console")[1]
        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.say", "text": "三床咳"},
                                      sid=console_sid)
        check("控制台不代演就没有产品权限", status == 403, data)

        print("一次完整交班")
        turns = ["三床咳得厉害，四床今天不想吃饭，已经让她坐起来半小时了",
                 "夜里每两小时看一次痰",
                 "都正常"]
        for text in turns:
            status, data, _ = client.call("POST", "/api/act", {"action": "nurse.say", "text": text}, sid=sid)
            check("口述第 %d 轮成功" % (turns.index(text) + 1), status == 200, data)
        nurse = data["view"]
        check("生成了一张交接单", len(nurse["handovers"]) == 1, nurse["handovers"])
        sheet = nurse["handovers"][0]
        check("交接单记的是 3 床", sheet["bed"] == 3)
        check("交接单记住生成时的班次", sheet["shift"]["name"] == "早班", sheet["shift"])
        check("整轮交班没有跨过班次边界", data["view"]["shift"]["name"] == "早班",
              data["view"]["shift"]["name"])
        check("作者是真实操作者", sheet["by"] == "李秀莲", sheet["by"])
        check("四个异常都没丢", len(sheet["items"]) >= 4, sheet["items"])
        check("四床被排进队列", 4 in [q["bed"] for q in nurse["queue"]])
        check("剩余人数正确", nurse["summary"]["remaining"] >= 5, nurse["summary"])

        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.next"}, sid=sid)
        check("能交下一位", status == 200 and data["view"]["nurse"]["bedLabel"].startswith("4 床"),
              data.get("view", {}).get("nurse", {}).get("bedLabel"))

        status, data, _ = client.call("POST", "/api/act",
                                      {"action": "nurse.say", "text": "三床说头疼，睡不着"}, sid=sid)
        check("已交班的人再补充不报错", status == 200, data)

        print("确认与视图")
        relief_sid = client.login("relief-zhou")[1]
        status, view, _ = client.call("GET", "/api/view", sid=relief_sid)
        check("替班端能看到交接单", bool(view["view"]["handovers"]))
        status, data, _ = client.call("POST", "/api/act", {"action": "nurse.confirm"}, sid=relief_sid)
        check("接班由接班的人确认", status == 200, data)
        check("确认人记的是小周", data["view"]["confirm"]["by"] == "小周", data["view"]["confirm"])

        admin_sid = client.login("boss")[1]
        status, view, _ = client.call("GET", "/api/view", sid=admin_sid)
        check("院长端看到已确认", view["view"]["stats"]["confirmed"] is True)
        check("院长端拿到交接单列表", len(view["view"]["handovers"]) == 1)

        print("跨端联动（四个端是同一份状态，不是四份假数据）")
        fam2 = client.login("fam-daughter")[1]
        elder2 = client.login("elder-wang")[1]
        status, data, _ = client.call("POST", "/api/act",
                                      {"action": "family.change", "raw": "改成周五下午"}, sid=fam2)
        check("家属能改探视时间", status == 200, data)
        client.call("POST", "/api/act", {"action": "elder.say", "text": "我妈什么时候来接我"}, sid=elder2)
        status, ev, _ = client.call("GET", "/api/view", sid=elder2)
        check("老人端立刻按新时间来答", "周五下午" in (ev["view"]["say"] or ""), ev["view"]["say"])

        # 长轮询：一端改，另一端的等待要在两秒内回来（这是「不是死程序」的判据）
        status, base, _ = client.call("GET", "/api/wait?rev=0", sid=sid)
        box = {}

        def waiter():
            t0 = time.time()
            got = client.call("GET", "/api/wait?rev=%d" % base["rev"], sid=elder2)
            box["dt"] = time.time() - t0
            box["rev"] = got[1].get("rev")

        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.5)
        client.call("POST", "/api/act", {"action": "elder.call"}, sid=elder2)
        th.join(5)
        check("长轮询在有改动时 2 秒内返回", box.get("dt", 99) < 2 and box.get("rev", 0) > base["rev"], box)

        status, admin_view, _ = client.call("GET", "/api/view", sid=admin_sid)
        check("院长端看到新增的呼叫事项",
              any("呼叫护士" in o["text"] for o in admin_view["view"]["open"]))

        print("家属通知（App 关掉也要收到）")
        status, empty, _ = client.call("GET", "/api/notify?after=0&wait=0", sid=fam2)
        check("家属能订阅通知", status == 200, empty)
        cursor = empty["cursor"]
        # 上面已经交过 3 床的班，通知应当已经在队列里
        status, batch, _ = client.call("GET", "/api/notify?after=0&wait=0", sid=fam2)
        kinds = [n["kind"] for n in batch["items"]]
        check("交接单生成了通知", "handover" in kinds, kinds)
        check("通知只发给 3 床", all(n["bed"] == 3 for n in batch["items"]), batch["items"])
        status, other, _ = client.call("GET", "/api/notify?after=0&wait=0", sid=sid)
        check("护理端不能订阅家属通知", status == 403, other)
        status, more, _ = client.call("GET", "/api/notify?after=%d&wait=0" % batch["cursor"], sid=fam2)
        check("游标之后没有重复", more["items"] == [], more)

        print("通知发件箱（短信/服务号在这里接）")
        deadline = time.time() + 6
        delivered = None
        while time.time() < deadline:
            status, raw, _ = client.call("GET", "/api/inspect", sid=console_sid)
            rows = [o for o in raw["raw"].get("outbox", []) if o.get("kind") == "handover"]
            if rows and rows[0].get("status") == "sent":
                delivered = rows[0]
                break
            time.sleep(0.2)
        check("交接通知进了发件箱并投递", delivered is not None, delivered)
        check("发件箱记了通道与收件人",
              delivered and delivered["channel"] == "console" and "138" in delivered["to"], delivered)
        status, data, _ = client.call("POST", "/api/act",
                                      {"action": "outbox.retry", "id": 1}, sid=console_sid)
        check("控制台能重发", status == 200, data)
        status, data, _ = client.call("POST", "/api/act",
                                      {"action": "outbox.retry", "id": 1}, sid=sid)
        check("护理端不能重发（403）", status == 403, data)

        print("运维面")
        status, health, headers = client.call("GET", "/api/health")
        check("健康检查不需要身份", status == 200)
        check("健康检查报告发件箱状态", "outbox" in health, health.get("outbox"))
        check("每个响应带 request id", bool(headers.get("X-Request-Id")), headers.get("X-Request-Id"))
        status, data, _ = client.call("GET", "/api/view", sid="bogus")
        check("坏会话 401", status == 401)
        status, data, _ = client.call("GET", "/api/nothing")
        check("不存在的接口 404", status == 404)
        status, raw, _ = client.call("GET", "/api/inspect", sid=console_sid)
        check("控制台能看到真相源", status == 200 and "events" in raw["raw"])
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

    print()
    if FAILS:
        print("FAILED %d / %d：%s" % (len(FAILS), CHECKS, "、".join(FAILS)))
        return 1
    print("OK %d 项检查全过" % CHECKS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
