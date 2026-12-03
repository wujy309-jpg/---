"""
「接班」v2 —— 四个角色，四个入口，一份记忆。

    /nurse/    护理端（交班 / 交接单）        token: nurse-li
    /nurse/    护理端（替班问询，同一应用）    token: relief-zhou
    /elder/    老人端（kiosk，一屏）          token: elder-wang
    /family/   家属端（微信里点开的单页）      token: fam-daughter
    /admin/    院长端（一页看板）             token: boss
    /console/  演示控制台（不是产品的一部分）  token: console

拆开的不是 tab，是：入口、身份、权限、数据。
"""
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config                                   # noqa: E402
import roles                                    # noqa: E402
import outbox                                   # noqa: E402
import session as session_store                 # noqa: E402
from obs import log                             # noqa: E402
from domain import state                        # noqa: E402
from domain import asr                          # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = config.PORT

# 路径前缀 → 磁盘目录。每个应用是独立的一份静态资源，互不引用。
APPS = {
    "/nurse": os.path.join(ROOT, "apps", "nurse"),
    "/elder": os.path.join(ROOT, "apps", "elder"),
    "/family": os.path.join(ROOT, "apps", "family"),
    "/admin": os.path.join(ROOT, "apps", "admin"),
    "/console": os.path.join(ROOT, "console"),
    "/shared": os.path.join(ROOT, "shared"),
}
CTYPE = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "application/javascript; charset=utf-8", ".json": "application/json",
         ".svg": "image/svg+xml", ".png": "image/png"}

_LOCK = state.LOCK

LANDING = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>接班 · 四个入口</title>
<link rel="icon" href="/shared/favicon.svg" type="image/svg+xml">
<style>body{margin:0;background:#F4EEE0;color:#2A231D;
font:16px/1.7 -apple-system,"PingFang SC",sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh}
.box{max-width:680px;padding:40px}
h1{font-size:30px;letter-spacing:2px;margin:0 0 6px}
p.s{color:#6F6558;margin:0 0 26px}
a.e{display:block;padding:16px 20px;margin:10px 0;background:#FFFDF8;border:1px solid #E1D9C8;
border-radius:12px;text-decoration:none;color:#2A231D}
a.e b{display:block;font-size:18px;margin-bottom:2px}
a.e span{color:#6F6558;font-size:14px}
.f{margin-top:26px;color:#998E7D;font-size:13px}
.f code{background:#EFE8DA;padding:2px 6px;border-radius:4px}
</style></head><body><div class="box">
<h1>接班</h1><p class="s">四个角色，四个入口，一份记忆。每个入口有自己的设备凭证；打开之后，地址栏里不会留着它。</p>
<a class="e" href="/nurse/?t=nurse-li"><b>护理端 · 交班</b><span>李秀莲 · 早班护理员 → 口述交班、生成交接单</span></a>
<a class="e" href="/nurse/?t=relief-zhou"><b>护理端 · 替班</b><span>小周 · 夜班 → 问画像、确认接班、更正</span></a>
<a class="e" href="/elder/?t=elder-wang"><b>老人端</b><span>3 床 王秀兰 · 床边 kiosk</span></a>
<a class="e" href="/family/?t=fam-daughter"><b>家属端</b><span>王老师的女儿 · 微信里点开</span></a>
<a class="e" href="/admin/?t=boss"><b>院长端</b><span>一页看板，只读</span></a>
<div class="f">演示控制台不在产品里：需要显式带 token 访问 <code>/console/?t=&lt;CONSOLE_TOKEN&gt;</code>。</div>
</div></body></html>"""

CONSOLE_GATE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>需要控制台 token</title>
<link rel="icon" href="/shared/favicon.svg" type="image/svg+xml">
<style>body{background:#F4EEE0;color:#2A231D;font:16px/1.8 -apple-system,"PingFang SC",sans-serif;
display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.b{max-width:560px;padding:36px}h2{margin:0 0 10px}pre{background:#FFFDF8;border:1px solid #E1D9C8;
padding:14px;border-radius:10px;overflow:auto}code{color:#7F4528}</style></head><body><div class="b">
<h2>这是演示控制台，需要 token</h2>
<p>它能看到全部真相源，也能一键重置当天数据，所以不再自动发 token。</p>
<pre>http://127.0.0.1:%(port)d/console/?t=&lt;CONSOLE_TOKEN&gt;</pre>
<p>默认 token 是 <code>console</code>，可用环境变量 <code>CONSOLE_TOKEN</code> 改。</p>
</div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "JieBan/2.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # 默认实现会把整条 URL（含 ?t=）写进日志。我们自己记，记的是去掉 query 的路径。
        return

    # ── 工具 ──
    def _begin(self):
        self._t0 = time.monotonic()
        self._rid = log.request_id()
        self._actor = None
        self._logged = False

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Request-Id", getattr(self, "_rid", "-"))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self._log_request(code)

    def _log_request(self, code):
        if getattr(self, "_logged", True):
            return
        self._logged = True
        path = urlparse(self.path).path
        # 静态资源成功不记，否则一条交接流程会刷出几十行噪音；接口和错误一律记。
        if not path.startswith("/api/") and code < 400:
            return
        # 长轮询每 20 秒一次，全记下来会淹掉真正有用的行。
        if path in ("/api/wait", "/api/notify") and code < 400:
            return
        elapsed = int((time.monotonic() - getattr(self, "_t0", time.monotonic())) * 1000)
        log.info("http", rid=getattr(self, "_rid", "-"),
                 method=self.command, path=path,
                 status=code, ms=elapsed, actor=getattr(self, "_actor", None))

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _query_token(self):
        """URL 上的设备凭证。只在「打开页面」和「换取会话」时接受。"""
        q = parse_qs(urlparse(self.path).query)
        return (q.get("t") or [None])[0]

    def _bearer(self):
        auth = (self.headers.get("Authorization") or "").strip()
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def _who(self):
        token = session_store.resolve(self._bearer())
        ident = roles.resolve(token) if token else None
        if ident:
            self._actor = "%s/%s" % (ident["role"], ident["name"])
        return ident

    # ── 静态 ──
    def _static(self, path):
        prefix = next((p for p in sorted(APPS, key=len, reverse=True)
                       if path == p or path.startswith(p + "/")), None)
        if not prefix:
            return self._send(404, "404")
        base = APPS[prefix]
        rel = path[len(prefix):].lstrip("/") or "index.html"
        full = os.path.normpath(os.path.join(base, rel))
        if not full.startswith(base) or not os.path.isfile(full):
            return self._send(404, "404 %s" % rel)
        with open(full, "rb") as fh:
            self._send(200, fh.read(), CTYPE.get(os.path.splitext(full)[1], "application/octet-stream"))

    # ── GET ──
    def do_GET(self):
        self._begin()
        path = urlparse(self.path).path
        if path == "/":
            # 根路径只给产品入口。控制台不在这个页面上，也不自动带 token。
            return self._send(200, LANDING % {"port": PORT}, "text/html; charset=utf-8")
        if path.rstrip("/") == "/console" and not self._who() and not self._query_token():
            # 控制台要自己的身份。不再自动发 token——以前那等于把全量真相源挂在门口。
            return self._send(401, CONSOLE_GATE % {"port": PORT}, "text/html; charset=utf-8")
        if path.startswith("/api/") and path != "/api/health" and self._query_token():
            # 凭证不再走 URL：日志、Referer、截图都不该拿到身份。
            return self._json(401, {"ok": False,
                                    "error": "接口不接受 URL 上的 t。请先 POST /api/session 换取会话，"
                                             "再用 Authorization: Bearer <会话 id> 调用"})
        if path == "/api/session":
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "设备未授权：没有有效会话"})
            return self._json(200, {"ok": True, "session": who})
        if path == "/api/wait":
            # 客户端带着自己看到的版本号来挂住。有变化立刻答，没变化 20 秒后答原值。
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "设备未授权：会话无效或已过期"})
            from urllib.parse import parse_qs as _parse
            try:
                since = int((_parse(urlparse(self.path).query).get("rev") or ["0"])[0])
            except (TypeError, ValueError):
                since = 0
            rev = state.wait_for_change(since, timeout=20)
            return self._json(200, {"ok": True, "rev": rev})

        if path == "/api/notify":
            # 家属端订阅。按她自己那一床投递，游标之后的新通知才回。
            # wait=0 用于首次对齐游标（不要挂 25 秒）。
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "设备未授权：会话无效或已过期"})
            if who["role"] != "family":
                return self._json(403, {"ok": False, "error": "只有家属端订阅家属通知"})
            bed = who.get("bed") or 3
            from urllib.parse import parse_qs as _parse
            q = _parse(urlparse(self.path).query)
            try:
                after = int((q.get("after") or ["0"])[0])
            except (TypeError, ValueError):
                after = 0
            blocking = (q.get("wait") or ["1"])[0] != "0"
            deadline = time.monotonic() + 25
            while blocking:
                items = state.notify_for(bed, after)
                if items or time.monotonic() >= deadline:
                    break
                state.wait_for_change(state.current_rev(),
                                      timeout=max(0.2, min(5.0, deadline - time.monotonic())))
            items = state.notify_for(bed, after)
            return self._json(200, {"ok": True, "items": items,
                                    "cursor": (items[-1]["id"] if items else after),
                                    "bed": bed})

        if path == "/api/view":
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "设备未授权：会话无效或已过期"})
            with _LOCK:
                return self._json(200, {"ok": True,
                                        "view": state.view_for(who["role"], who["name"], bed=who.get("bed"))})
        if path == "/api/inspect":
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "设备未授权：会话无效或已过期"})
            if who["role"] != "console":
                return self._json(403, {"ok": False, "error": "只有控制台能看真相源"})
            with _LOCK:
                return self._json(200, {"ok": True, "raw": {
                    "clock": state.stamp(),
                    "clockAt": state.stamp_iso(),
                    "shift": state.shift_info(),
                    "events": state.STATE["events"],
                    "facts": state.STATE["facts"],
                    "pending": state.STATE["pending"],
                    "audit": state.STATE["audit"],
                    "open": state.STATE["open"],
                    "sessions": state.STATE["sessions"],
                    "handovers": state.STATE["handovers"],
                    "confirmed": state.STATE["confirmed"],
                    "outbox": state.STATE["outbox"],
                    "activeBed": state.STATE["activeBed"],
                }})
        if path == "/api/health":
            from domain import llm as _llm
            return self._json(200, {"ok": True, "llm": _llm.available(), "model": _llm.MODEL,
                                    "asr": asr.describe(), "outbox": outbox.describe()})
        if path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        if path.endswith("/") or os.path.splitext(path)[1] == "":
            path = path.rstrip("/") + "/index.html" if path != "/" else path
        return self._static(path)

    # ── POST ──
    def do_POST(self):
        self._begin()
        path = urlparse(self.path).path

        if path == "/api/session":
            length = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                data = {}
            token = (data.get("token") or "").strip()
            ident = roles.resolve(token)
            if not ident:
                log.warn("auth.rejected", reason="bad_device_token")
                return self._json(401, {"ok": False, "error": "设备凭证无效，请联系管理员重新配对"})
            sid, expires_at = session_store.issue(token)
            log.info("auth.session", role=ident["role"], name=ident["name"])
            return self._json(200, {"ok": True, "sid": sid, "expiresAt": expires_at,
                                    "session": ident})

        if path == "/api/logout":
            sid = self._bearer()
            if sid:
                session_store.revoke(sid)
            return self._json(200, {"ok": True})

        if path == "/api/asr":
            who = self._who()
            if not who or who["role"] not in ("nurse", "relief", "elder"):
                return self._json(403, {"ok": False, "error": "这个端不能用语音接口"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return self._json(400, {"ok": False, "error": "空的音频"})
            if length > 8 * 1024 * 1024:
                # 先把 body 读掉再回 413：不读就走，浏览器只会看到 broken pipe，
                # 用户界面上是「上传失败」，而不是「太长了」。
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                return self._json(413, {"ok": False, "error": "音频超过 8MB，说短一点"})
            audio = self.rfile.read(length)
            if not asr.backend():
                return self._json(200, {"ok": False, "error": "语音未配置，请改用键盘输入"})
            try:
                got = asr.transcribe(audio, self.headers.get("Content-Type") or "", "a.webm")
                return self._json(200, {"ok": True, "text": got["text"], "provider": got["provider"]})
            except Exception as exc:
                # ffmpeg / whisper 的命令行、绝对路径这些不往客户端吐；写日志里。
                log.error("asr.failed", error=str(exc)[:300])
                return self._json(200, {"ok": False, "error": "语音识别没成功，请再用键盘说一遍"})
        if path != "/api/act":
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        who = self._who()
        if not who:
            return self._json(401, {"ok": False, "error": "设备未授权：会话无效或已过期"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            data = {}
        action = data.get("action", "")

        # 演示控制台可以代演产品动作（as=token 或人名）。权限按被代演的角色算，
        # 所以它拿不到任何产品角色没有的权力；审计里记的也是被代演的那个人。
        actor = who
        if who["role"] == "console" and data.get("as"):
            _token, ident = roles.resolve_actor(data["as"])
            actor = ident or who
        if not roles.may(actor["role"], action):
            # 这一条是「拆开」的证明：老人端调不到交班接口，家属端关不掉别人的事项。
            return self._json(403, {"ok": False,
                                    "error": "角色 %s 无权执行 %s" % (actor["role"], action)})
        # 慢的那一步（模型）挪到锁外：一个护理员的口述不再把老人端、家属端、院长端一起卡住。
        pre = None
        if action == "nurse.say":
            try:
                pre = state.prepare((data.get("text") or "").strip())
            except Exception:
                pre = None
        # 发件箱重发：这是控制台的动作，不落在 state 里（投递不是领域状态）
        if action == "outbox.retry":
            try:
                with _LOCK:
                    outbox.retry(int(data.get("id", -1)))
                return self._json(200, {"ok": True, "outbox": outbox.describe()})
            except ValueError as exc:
                return self._json(400, {"ok": False, "error": str(exc)})

        try:
            with _LOCK:
                state.apply(actor["role"], actor["name"], action, data, pre=pre,
                            bed=actor.get("bed"))
                view = (state.view_for(who["role"], who["name"], bed=who.get("bed"))
                        if who["role"] != "console" else None)
            return self._json(200, {"ok": True, "view": view})
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": traceback.format_exc()[-400:]})


if __name__ == "__main__":
    state.boot()
    session_store.init()
    outbox.start()
    srv = ThreadingHTTPServer((config.HOST, PORT), Handler)
    log.info("server.start", host=config.HOST, port=PORT, config=config.describe())
    sys.stderr.write("\n接班 v2  →  http://127.0.0.1:%d/   （入口页，四个端都在上面）\n" % PORT)
    sys.stderr.write("演示控制台 →  http://127.0.0.1:%d/console/  （凭证见 CONSOLE_TOKEN 环境变量）\n\n" % PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        outbox.stop()
        log.info("server.stop")
