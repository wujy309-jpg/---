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
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roles                                    # noqa: E402
from domain import state                        # noqa: E402
from domain import asr                          # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("PORT", "8430"))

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

_LOCK = threading.RLock()

LANDING = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>接班 · 四个入口</title>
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
<h1>接班</h1><p class="s">四个角色，四个入口，一份记忆。每个入口有各自的 token，不能互相打开。</p>
<a class="e" href="/nurse/?t=nurse-li"><b>护理端 · 交班</b><span>李秀莲 · 白班护理员 → 口述交班、生成交接单</span></a>
<a class="e" href="/nurse/?t=relief-zhou"><b>护理端 · 替班</b><span>小周 · 夜班 → 问画像、确认接班、更正</span></a>
<a class="e" href="/elder/?t=elder-wang"><b>老人端</b><span>3 床 王秀兰 · 床边 kiosk</span></a>
<a class="e" href="/family/?t=fam-daughter"><b>家属端</b><span>王老师的女儿 · 微信里点开</span></a>
<a class="e" href="/admin/?t=boss"><b>院长端</b><span>一页看板，只读</span></a>
<div class="f">演示控制台不在产品里：需要显式带 token 访问 <code>/console/?t=&lt;CONSOLE_TOKEN&gt;</code>。</div>
</div></body></html>"""

CONSOLE_GATE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><title>需要控制台 token</title>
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
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # ── 工具 ──
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _token(self):
        q = parse_qs(urlparse(self.path).query)
        return (q.get("t") or [None])[0]

    def _who(self):
        return roles.resolve(self._token())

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
        path = urlparse(self.path).path
        if path == "/":
            # 根路径只给产品入口。控制台不在这个页面上，也不自动带 token。
            return self._send(200, LANDING % {"port": PORT}, "text/html; charset=utf-8")
        if path.rstrip("/") == "/console" and not self._token():
            # 控制台要自己的身份。不再自动发 token——以前那等于把全量真相源挂在门口。
            return self._send(401, CONSOLE_GATE % {"port": PORT}, "text/html; charset=utf-8")
        if path == "/api/session":
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "缺少或无效的 token"})
            return self._json(200, {"ok": True, "session": who})
        if path == "/api/view":
            who = self._who()
            if not who:
                return self._json(401, {"ok": False, "error": "缺少或无效的 token"})
            with _LOCK:
                return self._json(200, {"ok": True, "view": state.view_for(who["role"], who["name"])})
        if path == "/api/inspect":
            who = self._who()
            if not who or who["role"] != "console":
                return self._json(403, {"ok": False, "error": "只有控制台能看真相源"})
            with _LOCK:
                return self._json(200, {"ok": True, "raw": {
                    "clock": state.STATE["clock"],
                    "events": state.STATE["events"],
                    "facts": state.STATE["facts"],
                    "pending": state.STATE["pending"],
                    "audit": state.STATE["audit"],
                    "open": state.STATE["open"],
                }})
        if path == "/api/health":
            from domain import llm as _llm
            return self._json(200, {"ok": True, "llm": _llm.available(), "model": _llm.MODEL,
                                    "asr": asr.describe()})
        if path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        if path.endswith("/") or os.path.splitext(path)[1] == "":
            path = path.rstrip("/") + "/index.html" if path != "/" else path
        return self._static(path)

    # ── POST ──
    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/asr":
            who = self._who()
            if not who or who["role"] not in ("nurse", "relief", "elder"):
                return self._json(403, {"ok": False, "error": "这个端不能用语音接口"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return self._json(400, {"ok": False, "error": "空的音频"})
            if length > 8 * 1024 * 1024:
                return self._json(413, {"ok": False, "error": "音频超过 8MB，说短一点"})
            audio = self.rfile.read(length)
            try:
                got = asr.transcribe(audio, self.headers.get("Content-Type") or "", "a.webm")
                return self._json(200, {"ok": True, "text": got["text"], "provider": got["provider"]})
            except Exception as exc:
                return self._json(200, {"ok": False, "error": str(exc)[:200]})
        if path != "/api/act":
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        who = self._who()
        if not who:
            return self._json(401, {"ok": False, "error": "缺少或无效的 token"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            data = {}
        action = data.get("action", "")
        if not roles.may(who["role"], action):
            # 这一条是「拆开」的证明：老人端调不到交班接口，家属端关不掉别人的事项。
            return self._json(403, {"ok": False,
                                    "error": "角色 %s 无权执行 %s" % (who["role"], action)})
        # 慢的那一步（模型）挪到锁外：一个护理员的口述不再把老人端、家属端、院长端一起卡住。
        pre = None
        if action == "nurse.say":
            try:
                pre = state.prepare((data.get("text") or "").strip())
            except Exception:
                pre = None
        try:
            with _LOCK:
                # 身份整份传下去（含工号）：同名的人靠工号分开，不靠姓名
                state.apply(who["role"], who, action, data, pre=pre)
                view = state.view_for(who["role"], who["name"])
            return self._json(200, {"ok": True, "view": view})
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": traceback.format_exc()[-400:]})


class Server(ThreadingHTTPServer):
    """只为两件事存在：关页面时的连接重置不该刷红字，别的异常照常打。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            # 浏览器关标签页 / 切页面时一定会发生。现场投屏时刷一屏 Traceback 很难看，
            # 而且会让人以为是系统崩了——它不是。
            return
        super().handle_error(request, client_address)


if __name__ == "__main__":
    state.boot()
    srv = Server(("127.0.0.1", PORT), Handler)
    from domain import llm as _llm
    print("接班 v2  →  http://127.0.0.1:%d/console/" % PORT)
    print("智能体：%s" % ("开（%s @ %s）" % (_llm.MODEL, _llm.BASE) if _llm.available() else "关（未设置 DEEPSEEK_API_KEY，走规则引擎）"))
    print()
    for name, info in roles.TOKENS.items():
        if name == "console":
            continue
        print("  %-9s %s%s?t=%s" % (info["role"], "http://127.0.0.1:%d" % PORT, info["app"], name))
    print()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
