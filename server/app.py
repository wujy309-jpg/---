"""
「接班」HTTP 层。唯一知道 HTTP 的地方。

页面：
    /                按身份进对应页面（未登录 → 登录页）
    /login           账号登录（护理员 / 替班 / 院长）
    /setup           首次初始化：建机构 + 院长账号
    /join?code=...   家属邀请链接
    /nurse           护理端
    /elder           床边 kiosk（配对后长期使用）
    /family          家属端
    /admin           院长端（看板 + 名册维护）

接口：全部在 /api 下，身份走 HttpOnly Cookie 或 Bearer；写请求要 CSRF 头。
没有演示控制台，没有 URL 凭证，没有「代演」——这三样是上一版的入口，
不是这个产品的入口。
"""
import json
import os
import re
from datetime import datetime
import secrets
import sys
import threading
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auth                                      # noqa: E402
import config                                    # noqa: E402
import org                                       # noqa: E402
import qr                                        # noqa: E402
import outbox                                    # noqa: E402
import roles                                     # noqa: E402
from obs import log                              # noqa: E402
from domain import memory                        # noqa: E402
from domain import state                         # noqa: E402
from domain import asr                            # noqa: E402
from domain import handover_ai                    # noqa: E402
from domain import agent                          # noqa: E402
from domain import meal                           # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
PORT = config.PORT

_RE_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_MONTH = re.compile(r"^\d{4}-\d{2}$")


def _day_arg(raw):
    """?date= 只认 YYYY-MM-DD；不传就是今天。"""
    raw = (raw or "").strip()[:10]
    if not raw:
        return datetime.now().strftime("%Y-%m-%d")
    if not _RE_DAY.match(raw):
        raise ApiError(400, "日期要写成 2026-12-05")
    return raw

CTYPE = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".webmanifest": "application/manifest+json",
    ".ico": "image/x-icon", ".woff2": "font/woff2",
}

PAGES = {"/", "/login", "/setup", "/join", "/nurse", "/elder", "/family", "/admin"}

# 公开接口：还没有会话时也能调。其余写接口一律要 CSRF。
PUBLIC_POST = {"/api/setup", "/api/auth/login", "/api/auth/join", "/api/auth/pair",
               "/api/auth/logout"}

_LOGIN_FAILS = {}
_LOGIN_LOCK = threading.Lock()
LOGIN_WINDOW, LOGIN_MAX = 300, 10

# 拍照识餐：一把 key 全楼层共用，得防着被一个人点完。
# 10 分钟 20 张，够一个班用；超了让她手填。
_MEAL_HITS = {}
_MEAL_LOCK = threading.Lock()
MEAL_WINDOW, MEAL_MAX = 600, 20


class ApiError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


def _now():
    return time.time()


def _throttle(ip):
    """登录失败限速。只在本进程内存里，够挡住脚本猜密码。"""
    with _LOGIN_LOCK:
        hits = [t for t in _LOGIN_FAILS.get(ip, []) if _now() - t < LOGIN_WINDOW]
        _LOGIN_FAILS[ip] = hits
        return len(hits) >= LOGIN_MAX


def _note_fail(ip):
    with _LOGIN_LOCK:
        _LOGIN_FAILS.setdefault(ip, []).append(_now())
        if len(_LOGIN_FAILS) > 2000:
            _LOGIN_FAILS.clear()


def _clear_fail(ip):
    with _LOGIN_LOCK:
        _LOGIN_FAILS.pop(ip, None)


def _meal_allow(key):
    """滑动窗口限速。返回 False = 这一张别拍了。"""
    with _MEAL_LOCK:
        now = _now()
        hits = [t for t in _MEAL_HITS.get(key, []) if now - t < MEAL_WINDOW]
        if len(hits) >= MEAL_MAX:
            _MEAL_HITS[key] = hits
            return False
        hits.append(now)
        _MEAL_HITS[key] = hits
        if len(_MEAL_HITS) > 500:
            for stale in [k for k, v in _MEAL_HITS.items() if not v or now - v[-1] > MEAL_WINDOW]:
                _MEAL_HITS.pop(stale, None)
        return True


class Handler(BaseHTTPRequestHandler):
    server_version = "JieBan/3.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # 默认实现会把整条 URL 写进日志。我们自己记，只记路径。
        return

    # ── 基础工具 ──
    def _begin(self):
        self._t0 = time.monotonic()
        self._rid = log.request_id()
        self._actor = None
        self._logged = False
        self._body_read = False
        self._body_bytes = b""

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Request-Id", getattr(self, "_rid", "-"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self._log_request(code)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _log_request(self, code):
        if getattr(self, "_logged", True):
            return
        self._logged = True
        path = urlparse(self.path).path
        if not path.startswith("/api/") and code < 400:
            return
        if path in ("/api/wait", "/api/notify") and code < 400:
            return
        elapsed = int((time.monotonic() - getattr(self, "_t0", time.monotonic())) * 1000)
        log.info("http", rid=getattr(self, "_rid", "-"), method=self.command, path=path,
                 status=code, ms=elapsed, actor=getattr(self, "_actor", None))

    def _content_length(self):
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except (TypeError, ValueError):
            return 0

    def _read_body(self, keep):
        """读掉请求体，最多留下 keep 字节。

        HTTP/1.1 的连接会复用。没读走的字节不会消失，会留在 socket 里，
        被当成下一条请求的开头：实测退出登录后紧跟的 `GET /login` 会读成
        `{}GET /login`，接着回一张 501 错误页。所以每个 POST 的请求体
        要么解析它，要么读掉它——`do_POST` 收尾统一兜底。
        """
        if self._body_read:
            return self._body_bytes
        self._body_read = True
        length = self._content_length()
        if length > 16 * 1024 * 1024:
            # 大到不值得陪着读完：关掉连接，别让残留字节污染下一条请求。
            self.close_connection = True
            return b""
        left = length
        buf = bytearray()
        while left > 0:
            chunk = self.rfile.read(min(65536, left))
            if not chunk:
                break
            left -= len(chunk)
            room = keep - len(buf)
            if room > 0:
                buf.extend(chunk[:room])
        self._body_bytes = bytes(buf)
        if left > 0:
            # 客户端没发全声明的长度，这条连接不能再用。
            self.close_connection = True
        return self._body_bytes

    def _drain_body(self):
        try:
            self._read_body(0)
        except (OSError, ValueError):
            self.close_connection = True

    def _body(self):
        length = self._content_length()
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            self._drain_body()
            raise ApiError(413, "请求体太大")
        raw = self._read_body(2 * 1024 * 1024)
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise ApiError(400, "请求不是合法 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是对象")
        return data

    # ── 身份 ──
    def _sid(self):
        raw = self.headers.get("Cookie") or ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return ""
        morsel = cookie.get(config.COOKIE_NAME)
        if morsel and morsel.value:
            return morsel.value
        auth_header = (self.headers.get("Authorization") or "").strip()
        return auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

    def _principal(self):
        row = auth.resolve(self._sid())
        who = auth.principal(row) if row else None
        if who:
            self._actor = "%s/%s" % (who["role"], who["name"])
        return who

    def _require(self, roles_=None):
        who = self._principal()
        if not who:
            raise ApiError(401, "未登录或会话已过期，请重新登录")
        if roles_ and who["role"] not in roles_:
            raise ApiError(403, "当前身份无权访问")
        return who

    def _require_admin(self):
        who = self._require()
        if not roles.can_manage(who["role"]):
            raise ApiError(403, "只有院长能做名册维护")
        return who

    def _check_origin(self):
        """浏览器跨站 POST 的第一道闸。curl / 测试没有 Origin，跳过。"""
        origin = self.headers.get("Origin")
        if not origin:
            return
        host = self.headers.get("Host") or ""
        if urlparse(origin).netloc != host:
            raise ApiError(403, "跨站请求被拒绝")

    def _check_csrf(self, who, path):
        if self.command != "POST" or path in PUBLIC_POST:
            return
        token = (self.headers.get("X-CSRF-Token") or "").strip()
        if not token or not who or token != who.get("csrf"):
            raise ApiError(403, "CSRF 校验失败：请刷新页面")

    def _cookie(self, sid, ttl):
        parts = ["%s=%s" % (config.COOKIE_NAME, sid), "Path=/", "HttpOnly",
                 "SameSite=Lax", "Max-Age=%d" % int(ttl)]
        if config.COOKIE_SECURE:
            parts.append("Secure")
        return "; ".join(parts)

    def _set_session(self, result, ttl):
        self._extra_headers = {"Set-Cookie": self._cookie(result["sid"], ttl)}

    # ── 静态 ──
    def _static(self, path):
        if path == "/favicon.svg":
            full = os.path.join(WEB, "assets", "favicon.svg")
        elif path == "/app.js" or path == "/sw.js" or path.startswith(("/lib/", "/views/")):
            full = os.path.normpath(os.path.join(WEB, path.lstrip("/")))
            if not (full.startswith(os.path.join(WEB, "lib") + os.sep)
                    or full.startswith(os.path.join(WEB, "views") + os.sep)
                    or full == os.path.join(WEB, "app.js")
                    or full == os.path.join(WEB, "sw.js")):
                return self._send(404, "404")
        elif path.startswith("/assets/"):
            rel = path[len("/assets/"):]
            full = os.path.normpath(os.path.join(WEB, "assets", rel))
            if not full.startswith(os.path.join(WEB, "assets")):
                return self._send(404, "404")
        else:
            return self._send(404, "404")
        if not os.path.isfile(full):
            return self._send(404, "404")
        with open(full, "rb") as fh:
            body = fh.read()
        # 没有构建流程、没有内容哈希，就不能让浏览器缓存 5 分钟：
        # 改完前端要用户按强制刷新才生效，是很容易踩的坑。每次都回源验证。
        extra = {"Cache-Control": "no-cache"}
        if path == "/sw.js":
            # 显式放开 scope 到 /：一个 SW 管四个端。
            # 同时 no-cache 是必须的——缓存住的 sw.js 会让前端更新晚一天才生效。
            extra["Service-Worker-Allowed"] = "/"
        self.send_response(200)
        self.send_header("Content-Type", CTYPE.get(os.path.splitext(full)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self._log_request(200)

    def _page(self):
        index = os.path.join(WEB, "index.html")
        if not os.path.isfile(index):
            return self._send(500, "前端资源缺失：web/index.html")
        with open(index, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.end_headers()
        self.wfile.write(body)
        self._log_request(200)

    # ── GET ──
    def do_GET(self):
        self._begin()
        path = urlparse(self.path).path
        if len(path) > 1 and path.endswith("/"):
            # 末尾多一个斜杠不该变成 404：家属端 APK 加载的就是
            # /family/ 后面再挂查询串这种地址，浏览器也常把
            # /join/ 带查询串的写法原样贴出来。
            path = path.rstrip("/")
        try:
            if path.startswith("/api/"):
                return self._api_get(path)
            if path in PAGES or path in ("/index.html",):
                return self._page()
            if (path.startswith(("/assets/", "/lib/", "/views/")) or path == "/favicon.svg"
                    or path == "/app.js" or path == "/sw.js"):
                return self._static(path)
            return self._send(404, "404")
        except ApiError as exc:
            return self._json(exc.status, {"ok": False, "error": exc.message})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": "服务器内部错误"})

    def _api_get(self, path):
        q = parse_qs(urlparse(self.path).query)
        if path == "/api/health":
            from domain import llm as _llm
            return self._json(200, {"ok": True, "llm": _llm.available(), "model": _llm.MODEL,
                                    "asr": asr.describe(), "outbox": outbox.describe(),
                                    "sessions": auth.describe()})
        if path == "/api/demo":
            return self._demo()
        if path == "/api/bootstrap":
            inst = org.current()
            return self._json(200, {"ok": True, "needsSetup": inst is None,
                                    "signedIn": self._principal() is not None,
                                    "org": ({"name": inst["name"], "shortName": inst.get("short_name")}
                                            if inst else None)})
        if path == "/api/me":
            who = self._principal()
            if not who:
                return self._json(401, {"ok": False, "error": "未登录", "code": "unauthorized"})
            inst = org.current()
            return self._json(200, {"ok": True, "csrf": who["csrf"], "home": who["home"],
                                    "session": {"kind": who["kind"], "role": who["role"],
                                                "name": who["name"], "title": who["title"],
                                                "bed": who["bed"], "residentName": who.get("residentName")},
                                    "org": {"name": inst["name"] if inst else "",
                                            "shortName": (inst or {}).get("short_name") or ""}})
        if path == "/api/view":
            who = self._require()
            with state.LOCK:
                view = state.view_for(who["role"], who["name"], bed=who["bed"], key=who["id"])
                count = state.handover_items(who["bed"]) if who["role"] == "family" else None
            # 写库放在 state 锁之外：org 有自己的锁，别把两把锁叠在一起。
            if count is not None and who.get("bed"):
                link = org.family_link(int(who["id"])) or {}
                # 每刷新一次都写库没必要：条数变了，或者隔了 10 分钟，才记一次。
                if int(link.get("viewed_items") or 0) != count \
                        or self._stale(link.get("viewed_at"), 600):
                    org.mark_family_viewed(int(who["id"]), count)
            return self._json(200, {"ok": True, "view": self._decorate(who, self._with_area(who, view))})
        if path == "/api/person":
            who = self._require(("nurse", "relief", "admin"))
            raw_bed = ((q.get("bed") or [""])[0] or "").strip()
            try:
                bed = int(raw_bed)
            except ValueError:
                raise ApiError(400, "哪一位？说个床号")
            day = _day_arg((q.get("date") or [""])[0])
            with state.LOCK:
                recs = state.day_records(day).get(bed) or []
                ai = handover_ai.summary(beds=[bed], day=day)
                person = next((r for r in state.residents() if r.get("bed") == bed), None)
            return self._json(200, {"ok": True, "bed": bed, "day": day,
                                    "person": person, "records": recs, "ai": ai})
        if path == "/api/day":
            who = self._require(("nurse", "relief", "admin"))
            day = _day_arg((q.get("date") or [""])[0])
            with state.LOCK:
                records = state.day_records(day)
                ai = handover_ai.summary(day=day)
            return self._json(200, {"ok": True, "day": day, "records": records, "ai": ai})
        if path == "/api/calendar":
            who = self._require(("nurse", "relief", "admin"))
            month = ((q.get("month") or [""])[0] or "").strip()[:7]
            if not _RE_MONTH.match(month):
                month = datetime.now().strftime("%Y-%m")
            return self._json(200, {"ok": True, "month": month,
                                    "days": state.calendar_counts(month)})
        if path == "/api/ai/summary":
            who = self._require(("nurse", "relief", "admin"))
            beds = None
            raw = ((q.get("beds") or [""])[0] or "").strip()
            if raw:
                try:
                    beds = [int(x) for x in raw.split(",") if x.strip()]
                except ValueError:
                    raise ApiError(400, "床位号用逗号分开，比如 3,5")
            with state.LOCK:
                data = handover_ai.summary(beds=beds, day=_day_arg((q.get("date") or [""])[0]))
            return self._json(200, {"ok": True, "ai": data,
                                    "role": who["role"], "name": who["name"]})
        if path == "/api/wait":
            who = self._require()
            try:
                since = int((q.get("rev") or ["0"])[0])
            except (TypeError, ValueError):
                since = 0
            rev = state.wait_for_change(since, timeout=20)
            return self._json(200, {"ok": True, "rev": rev})
        if path == "/api/notify":
            who = self._require(("family",))
            try:
                after = int((q.get("after") or ["0"])[0])
            except (TypeError, ValueError):
                after = 0
            blocking = (q.get("wait") or ["1"])[0] != "0"
            deadline = time.monotonic() + 25
            while blocking:
                items = state.notify_for(who["bed"], after)
                if items or time.monotonic() >= deadline:
                    break
                state.wait_for_change(state.current_rev(),
                                      timeout=max(0.2, min(5.0, deadline - time.monotonic())))
            items = state.notify_for(who["bed"], after)
            return self._json(200, {"ok": True, "items": items,
                                    "cursor": (items[-1]["id"] if items else after),
                                    "bed": who["bed"]})
        if path == "/api/admin/day":
            # 「查哪一天」：把一句话翻成日期。规则在领域层，这里只做转发。
            # 认不出来就回 dateKey=null——界面直说没听明白，绝不猜成最近一天。
            self._require_admin()
            text = (q.get("q") or [""])[0]
            with state.LOCK:
                key = state.parse_day(text)
                days = [d["dateKey"] for d in state.archive_list()]
            return self._json(200, {"ok": True, "dateKey": key,
                                    "found": bool(key) and key in days, "days": days})
        if path == "/api/admin/families/qr":
            # 邀请链接的二维码：院长端生成邀请后直接显示，家属扫一下就能进。
            # 只有管理员能取；码里只有「链接里那一段」，没有额外信息。
            self._require_admin()
            code = (q.get("code") or [""])[0].strip()
            if not re.match(r"^[A-Za-z0-9_-]{1,40}$", code):
                raise ApiError(400, "邀请码格式不对")
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            scheme = "https" if (proto == "https" or config.COOKIE_SECURE) else "http"
            host = (self.headers.get("Host") or "127.0.0.1").strip()
            body = qr.svg("%s://%s/join?code=%s" % (scheme, host, code))[0]
            return self._send(200, body, "image/svg+xml; charset=utf-8")

        if path == "/api/admin/roster":
            who = self._require_admin()
            inst = org.current()
            data = {
                "org": inst,
                "counts": org.counts(inst["id"]),
                "floors": org.floors(inst["id"]),
                "teams": org.teams(inst["id"]),
                "beds": org.beds(inst["id"]),
                "staff": org.staff(inst["id"]),
                "residents": org.residents(inst["id"]),
                "families": org.family_links(inst["id"]),
                "kiosks": org.kiosks(inst["id"]),
                "audit": org.audit(inst["id"], 80),
                "outbox": list(reversed((state.STATE.get("outbox") or [])[-60:])),
                # 院长端要看到「现在挂的是哪个通道」——console 等于只记录不外出
                "outboxDescribe": outbox.describe(),
            }
            return self._json(200, {"ok": True, "roster": data})
        raise ApiError(404, "没有这个接口")

    # ── POST ──
    def do_POST(self):
        self._begin()
        path = urlparse(self.path).path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        try:
            self._check_origin()
            who = self._principal()
            self._check_csrf(who, path)
            return self._api_post(path, who)
        except ApiError as exc:
            return self._json(exc.status, {"ok": False, "error": exc.message})
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"ok": False, "error": "服务器内部错误"})
        finally:
            # 不管上面走哪条路（包括 401/403/400 提前返回），请求体都要读干净，
            # 否则残留字节会被 keep-alive 当成下一条请求，回一张 501 错误页。
            self._drain_body()

    def _api_post(self, path, who):
        ip = self.client_address[0] if self.client_address else ""

        if path == "/api/setup":
            return self._setup()
        if path == "/api/auth/login":
            if _throttle(ip):
                raise ApiError(429, "尝试次数太多，请 5 分钟后再试")
            data = self._body()
            got = auth.login((data.get("username") or "").strip(), data.get("password") or "",
                             self.headers.get("User-Agent") or "", ip)
            if not got:
                _note_fail(ip)
                log.warn("auth.rejected", reason="bad_credentials", ip=ip)
                raise ApiError(401, "账号或密码不对")
            _clear_fail(ip)
            sid = got["sid"]
            ttl = config.SESSION_TTL
            self._json_with_cookie(200, {"ok": True, "user": got["user"],
                                         "csrf": got["csrf"], "home": roles.home(got["user"]["role"])},
                                   sid, ttl)
            return
        if path == "/api/auth/logout":
            auth.revoke(self._sid())
            self._send(200, json.dumps({"ok": True}),
                       extra={"Set-Cookie": "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
                                            % config.COOKIE_NAME})
            return
        if path == "/api/auth/join":
            data = self._body()
            got = auth.join_family((data.get("code") or "").strip(),
                                   self.headers.get("User-Agent") or "", ip,
                                   name=data.get("name") or "",
                                   relation=data.get("relation") or "",
                                   phone=data.get("phone") or "")
            if not got:
                raise ApiError(401, "邀请码或绑定码无效/已过期，请让机构或护理站重新生成")
            if got.get("needsProfile"):
                # 扫码绑定：先告诉家属「绑到哪位老人」，不建会话、不消耗绑定码。
                return self._json(200, {"ok": True, "needsProfile": True,
                                        "residentName": got.get("residentName") or "",
                                        "bed": got.get("bed")})
            # 新家属加入后，领域层的 contacts 投影要立刻认识她（探视更正/回执会用到）。
            _refresh_roster()
            self._json_with_cookie(200, {"ok": True, "home": "/family", "csrf": got["csrf"]},
                                   got["sid"], config.FAMILY_TTL)
            return
        if path == "/api/auth/pair":
            data = self._body()
            got = auth.start_kiosk((data.get("code") or "").strip(), self.headers.get("User-Agent") or "", ip)
            if not got:
                raise ApiError(401, "配对码无效或已过期，请让院长重新生成")
            self._json_with_cookie(200, {"ok": True, "home": "/elder", "csrf": got["csrf"]},
                                   got["sid"], config.KIOSK_TTL)
            return

        who = who or self._principal()
        if not who:
            raise ApiError(401, "未登录或会话已过期")

        if path == "/api/ai/ask":
            # 追问也是只读：问完不改任何状态，不落交接单，不建未闭合。
            if who["role"] not in ("nurse", "relief", "admin"):
                raise ApiError(403, "这个身份不能问交接记录")
            data = self._body()
            qs = (data.get("q") or "").strip()
            try:
                bed = int(data.get("bed")) if data.get("bed") not in (None, "", 0) else None
            except (TypeError, ValueError):
                bed = None
            if not qs:
                raise ApiError(400, "问一句再说")
            if len(qs) > 120:
                raise ApiError(400, "一句话太长，分开问")
            got = handover_ai.ask(qs, bed)
            log.info("ai.ask", actor="%s/%s" % (who["role"], who["name"]),
                     bed=got.get("bed"), empty=got.get("empty"), engine=got.get("engine"))
            return self._json(200, {"ok": True, "reply": got})
        if path == "/api/act":
            return self._act(who)
        if path.startswith("/api/admin/"):
            return self._admin(path[len("/api/admin/"):], who)
        if path == "/api/asr":
            return self._asr(who)
        if path == "/api/meal/photo":
            return self._meal_photo(who)
        raise ApiError(404, "没有这个接口")

    def _with_area(self, who, view):
        """护理端顶部要显示「哪个楼、几楼、哪几间」，挂在视图上，缺了就空着。"""
        try:
            inst = org.current()
            if not inst:
                return view
            view["area"] = org.staff_area(inst["id"], who["id"])
        except Exception:
            traceback.print_exc()
            view["area"] = None
        return view

    def _json_with_cookie(self, code, obj, sid, ttl):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Request-Id", getattr(self, "_rid", "-"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Set-Cookie", self._cookie(sid, ttl))
        self.end_headers()
        self.wfile.write(body)
        self._log_request(code)

    # ── 演示账号（仅 DEMO_MODE）──
    def _demo(self):
        if not config.DEMO_MODE:
            raise ApiError(404, "没有这个接口")
        path = os.path.join(ROOT, "data", "demo.json")
        if not os.path.isfile(path):
            return self._json(200, {"ok": True, "accounts": []})
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return self._json(200, {"ok": True, "accounts": []})
        accounts = []
        for item in data.get("accounts") or []:
            person = org.staff_by_username(item.get("username") or "")
            if not person or not person.get("active"):
                continue
            accounts.append({
                "label": item.get("label") or person["display_name"],
                "role": person["role"],
                "title": person.get("title") or "",
                "username": person["username"],
                "password": item.get("password") or "",
                "home": roles.home(person["role"]),
            })
        return self._json(200, {"ok": True, "org": (org.current() or {}).get("name"), "accounts": accounts})

    # ── 初始化 ──
    def _setup(self):
        if org.current():
            raise ApiError(409, "这个部署已经初始化过了")
        if config.SETUP_CODE:
            data = self._body()
            if (data.get("setupCode") or "") != config.SETUP_CODE:
                raise ApiError(403, "初始化口令不对")
        else:
            data = self._body()
            ip = self.client_address[0] if self.client_address else ""
            if not config.SETUP_ALLOW_REMOTE and ip not in ("127.0.0.1", "::1", "localhost"):
                raise ApiError(403, "首次初始化只允许从服务器本机进行；请设置 SETUP_CODE 后再远程初始化")
        name = (data.get("orgName") or "").strip()
        admin_name = (data.get("adminName") or "").strip()
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        if not admin_name:
            raise ApiError(400, "请填写院长姓名")
        password_hash = auth.hash_password(password)   # 先校验密码，别建出机构来才发现不合格
        if not username:
            raise ApiError(400, "请填写院长登录账号")
        org_id = org.create_org(name, data.get("shortName") or "", "", "",
                                actor=admin_name)
        staff_id = org.create_staff(org_id, {"display_name": admin_name, "role": "admin",
                                             "username": username, "title": "院长"},
                                    password_hash, actor=admin_name)
        got = auth.login(username, password, self.headers.get("User-Agent") or "")
        if not got:
            raise ApiError(500, "账号建好了但登录失败，请重启服务后重试")
        _refresh_roster()
        self._json_with_cookie(200, {"ok": True, "home": "/admin", "csrf": got["csrf"],
                                     "org": {"name": name}}, got["sid"], config.SESSION_TTL)

    # ── 临床动作 ──
    # ── 家属回执：她看过没有、确认没有 ──
    @staticmethod
    def _stale(stamp, seconds):
        if not stamp:
            return True
        try:
            then = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            return True
        return (datetime.now(then.tzinfo) - then).total_seconds() > seconds

    def _family_receipt(self, who):
        link = org.family_link(int(who["id"])) or {}
        current = state.handover_items(who["bed"])
        confirmed = int(link.get("confirmed_items") or 0)
        return {
            "viewedAt": link.get("viewed_at"),
            "viewedItems": int(link.get("viewed_items") or 0),
            "confirmedAt": link.get("confirmed_at"),
            "confirmedItems": confirmed,
            "currentItems": current,
            # 还没确认过，就是把整张单都算「待她确认」
            "pendingItems": max(0, current - confirmed) if link.get("confirmed_at") else current,
        }

    def _family_receipts(self):
        inst = org.current()
        if not inst:
            return []
        out = []
        for row in org.family_links(inst["id"]):
            if not row.get("active") or not row.get("joined_at"):
                continue
            out.append({
                "bed": row.get("bed_code"), "name": row.get("name"),
                "relation": row.get("relation"), "resident": row.get("resident_name"),
                "viewedAt": row.get("viewed_at"), "confirmedAt": row.get("confirmed_at"),
                "confirmedItems": int(row.get("confirmed_items") or 0),
            })
        return out

    def _decorate(self, who, view):
        """把「画面之外但该让人看见」的信息补进视图，四个端各自只补自己的。"""
        if who["role"] == "family":
            view = dict(view)
            view["receipt"] = self._family_receipt(who)
        elif who["role"] in ("nurse", "relief"):
            view = dict(view)
            view["familyReceipts"] = self._family_receipts()
        return view

    def _act(self, who):
        data = self._body()
        action = (data.get("action") or "").strip()
        if not action:
            raise ApiError(400, "没有指定动作")
        if not roles.may(who["role"], action):
            raise ApiError(403, "角色 %s 无权执行 %s" % (roles.label(who["role"]), action))
        if action == "outbox.retry":
            outbox.retry(int(data.get("id", -1)))
            return self._json(200, {"ok": True, "outbox": outbox.describe()})
        if action == "outbox.test":
            with state.LOCK:
                row = state.notify_test()
                memory.save(state.STATE)
            return self._json(200, {"ok": True, "outbox": outbox.describe(), "row": row})
        if action == "family.confirm":
            count = state.handover_items(who["bed"])
            org.mark_family_confirmed(int(who["id"]), count)
            with state.LOCK:
                state.family_confirm(who["bed"], who["name"], count)
                memory.save(state.STATE)
                state.bump_rev()
                view = state.view_for(who["role"], who["name"], bed=who["bed"], key=who["id"])
            return self._json(200, {"ok": True, "view": self._decorate(who, view)})
        pre = None
        if action == "nurse.say":
            pre = state.prepare((data.get("text") or "").strip())
        with state.LOCK:
            # 身份整份下传（含工号）：同名的人靠工号分开，不靠姓名。
            state.apply(who["role"], who, action, data, pre=pre,
                        bed=who["bed"], key=who["id"])
            view = state.view_for(who["role"], who["name"], bed=who["bed"], key=who["id"])
        return self._json(200, {"ok": True, "view": self._decorate(who, view)})

    # ── 名册维护 ──
    def _admin(self, entity, who):
        if not roles.can_manage(who["role"]):
            raise ApiError(403, "只有院长能做名册维护")
        data = self._body()
        op = (data.get("op") or "").strip()
        inst = org.current()
        if not inst:
            raise ApiError(400, "还没有机构")
        org_id = inst["id"]
        actor = who["name"]
        touch = False

        if entity == "org":
            org.update_org(org_id, data, actor)
        elif entity == "floors":
            if op == "create":
                org.create_floor(org_id, data.get("name"), actor)
            elif op == "delete":
                org.delete_floor(org_id, int(data.get("id", 0)), actor)
                touch = True
            else:
                raise ApiError(400, "未知操作")
        elif entity == "teams":
            if op == "create":
                org.create_team(org_id, data.get("name"), data.get("floor_id"), actor)
            elif op == "delete":
                org.delete_team(org_id, int(data.get("id", 0)), actor)
                touch = True
            else:
                raise ApiError(400, "未知操作")
        elif entity == "beds":
            if op == "create":
                org.create_bed(org_id, data.get("code"), data.get("room"),
                               data.get("floor_id"), data.get("team_id"), actor)
            elif op == "update":
                org.update_bed(org_id, int(data.get("id", 0)), data, actor)
            elif op == "delete":
                org.delete_bed(org_id, int(data.get("id", 0)), actor)
            else:
                raise ApiError(400, "未知操作")
            touch = True
        elif entity == "staff":
            if op == "create":
                org.create_staff(org_id, data, auth.hash_password(data.get("password") or ""), actor)
            elif op == "update":
                password_hash = auth.hash_password(data["password"]) if data.get("password") else None
                org.update_staff(org_id, int(data.get("id", 0)), data, actor, password_hash)
                if data.get("active") is False:
                    auth.revoke_subject("staff", int(data.get("id", 0)))
            elif op == "delete":
                org.delete_staff(org_id, int(data.get("id", 0)), actor)
                auth.revoke_subject("staff", int(data.get("id", 0)))
            else:
                raise ApiError(400, "未知操作")
        elif entity == "residents":
            if op == "create":
                org.create_resident(org_id, data, actor)
            elif op == "update":
                org.update_resident(org_id, int(data.get("id", 0)), data, actor)
            elif op == "discharge":
                rid = int(data.get("id", 0))
                for link in org.family_links(org_id, rid):
                    auth.revoke_subject("family", link["id"])
                kiosk_rows = [k for k in org.kiosks(org_id)
                              if k["bed_id"] == (org.resident(org_id, rid) or {}).get("bed_id")]
                for k in kiosk_rows:
                    auth.revoke_subject("kiosk", k["id"])
                    org.remove_kiosk(org_id, k["id"], actor)
                org.discharge_resident(org_id, rid, actor)
            else:
                raise ApiError(400, "未知操作")
            touch = True
        elif entity == "families":
            if op == "invite":
                code = secrets.token_urlsafe(8)[:10]
                org.invite_family(org_id, int(data.get("resident_id", 0)), data, code,
                                  org.now_plus(int(data.get("days") or 7) * 86400), actor)
                self._after_roster(touch=True)
                inst2 = org.current()
                return self._json(200, {"ok": True, "code": code,
                                        "counts": org.counts(inst2["id"])})
            if op == "elder_code":
                # 按「老人」发一张短时码：院长不用为每位家属填姓名/关系，
                # 家属扫码后自己填；一张码默认 5 分钟、最多 5 位家属。
                rid = int(data.get("resident_id", 0))
                minutes = int(data.get("minutes") or 5)
                uses = int(data.get("uses") or 5)
                if minutes < 1 or minutes > 30:
                    raise ValueError("绑定码有效期要在 1–30 分钟之间")
                if uses < 1 or uses > 50:
                    raise ValueError("绑定码可用次数要在 1–50 之间")
                code = "eb_" + secrets.token_urlsafe(16)
                expires_at = org.now_plus(minutes * 60)
                org.issue_elder_code(org_id, rid, code, expires_at, uses, actor)
                self._after_roster(touch=True)
                inst2 = org.current()
                return self._json(200, {"ok": True, "code": code, "expiresAt": expires_at,
                                        "counts": org.counts(inst2["id"])})
            if op in ("reissue", "revoke"):
                link_id = int(data.get("id", 0))
                auth.revoke_subject("family", link_id)
                if op == "revoke":
                    org.revoke_family(org_id, link_id, actor)
                else:
                    code = secrets.token_urlsafe(8)[:10]
                    org.reissue_invite(org_id, link_id, code,
                                       org.now_plus(int(data.get("days") or 7) * 86400), actor)
                    self._after_roster(touch=True)
                    inst2 = org.current()
                    return self._json(200, {"ok": True, "code": code,
                                            "counts": org.counts(inst2["id"])})
            else:
                raise ApiError(400, "未知操作")
            touch = True
        elif entity == "import":
            # 名册批量导入：一行一位老人，粘贴进来就建床 + 建档案。
            # 幂等：同名同床跳过，别人占着的床报错，不会覆盖。
            if op != "residents":
                raise ApiError(400, "未知操作")
            report = org.import_residents(org_id, data.get("text") or "",
                                          data.get("floor_id") or None,
                                          data.get("team_id") or None, actor)
            self._after_roster(touch=True)
            inst2 = org.current()
            return self._json(200, {"ok": True, "report": report,
                                    "counts": org.counts(inst2["id"])})
        elif entity == "kiosks":
            if op == "pair_code":
                code = "%06d" % (secrets.randbelow(900000) + 100000)
                org.issue_pair_code(org_id, int(data.get("bed_id", 0)), code,
                                    org.now_plus(int(data.get("minutes") or 15) * 60), actor)
                self._after_roster(touch=True)
                inst2 = org.current()
                return self._json(200, {"ok": True, "code": code,
                                        "counts": org.counts(inst2["id"])})
            if op == "remove":
                kid = int(data.get("id", 0))
                auth.revoke_subject("kiosk", kid)
                org.remove_kiosk(org_id, kid, actor)
                touch = True
            else:
                raise ApiError(400, "未知操作")
        else:
            raise ApiError(404, "没有这个管理接口")

        self._after_roster(touch=touch)
        inst2 = org.current()
        return self._json(200, {"ok": True, "org": inst2,
                                "counts": org.counts(inst2["id"]) if inst2 else {}})

    def _after_roster(self, touch=False):
        """名册变了就重新投影一次；回包由调用方发，避免一个请求写两个响应。"""
        if touch:
            _refresh_roster()

    # ── 语音 ──
    def _asr(self, who):
        if who["role"] not in ("nurse", "relief", "elder"):
            raise ApiError(403, "这个端不能用语音接口")
        length = self._content_length()
        if length <= 0:
            raise ApiError(400, "空的音频")
        if length > 8 * 1024 * 1024:
            self._drain_body()
            raise ApiError(413, "音频超过 8MB，说短一点")
        audio = self._read_body(8 * 1024 * 1024)
        if not asr.backend():
            return self._json(200, {"ok": False, "error": "语音未配置，请改用键盘输入"})
        try:
            got = asr.transcribe(audio, self.headers.get("Content-Type") or "", "a.webm")
            return self._json(200, {"ok": True, "text": got["text"], "provider": got["provider"]})
        except Exception as exc:
            log.error("asr.failed", error=str(exc)[:300])
            return self._json(200, {"ok": False, "error": "语音识别没成功，请再用键盘说一遍"})


    # ── 拍照记一餐 ──
    def _meal_photo(self, who):
        """一张餐盘照片 → 一餐的建议。**只回建议，不写状态、不落盘。**

        落账走 /api/act 的 nurse.meal，和手填同一条路；这条接口唯一的产出
        就是「护理员接下来要看一眼的那几行」。图不留、不进库：认完就丢。
        """
        if who["role"] not in ("nurse", "relief"):
            raise ApiError(403, "这个端不能拍照记餐")
        if not _meal_allow("%s:%s" % (who["role"], who["id"])):
            self._drain_body()
            raise ApiError(429, "拍得太勤了，过十分钟再试；也可以直接手填")

        length = self._content_length()
        if length <= 0:
            raise ApiError(400, "空的照片")
        limit = config.MEAL_MAX_BYTES
        if length > limit:
            self._drain_body()
            raise ApiError(413, "照片超过 %dMB，重拍一张" % (limit // (1024 * 1024)))

        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("image/jpeg", "image/png", "image/webp"):
            self._drain_body()
            raise ApiError(415, "只收 JPEG / PNG / WebP")

        raw = self._read_body(limit)
        got = agent.meal_proposal(raw, mime=ctype)
        actor = "%s/%s" % (who["role"], who["name"])
        if not got.get("ok"):
            # 「没配视觉模型」是正常状态，不是错误：记一条 info 就够了，别刷 error。
            log.info("meal.photo.miss", actor=actor, reason=(got.get("error") or "")[:80])
            return self._json(200, {"ok": False, "error": got.get("error"),
                                    "fallback": got.get("fallback") or "manual"})

        items = meal.clean(got.get("dishes") or [])
        if not items:
            log.info("meal.photo.empty", actor=actor)
            return self._json(200, {"ok": False, "fallback": "manual",
                                    "error": "这一张里没认出吃的，换个角度再拍，或者手填"})
        log.info("meal.photo.ok", actor=actor, items=len(items))
        return self._json(200, {"ok": True, "engine": "vision", "model": got.get("model"),
                                "note": got.get("note") or "", "items": items})


def _refresh_roster():
    """机构数据变化后，把名册重新投影进领域状态，并唤醒所有端。"""
    inst = org.current()
    with state.LOCK:
        if inst:
            state.sync_roster(org.roster(inst["id"]), org.ward_beds(inst["id"]),
                              org.contacts(inst["id"]))
        memory.save(state.STATE)
    state.bump_rev()


def main():
    org.init()
    auth.init()
    inst = org.current()
    state.boot(org.roster(inst["id"]) if inst else [],
               org.ward_beds(inst["id"]) if inst else 0,
               org.contacts(inst["id"]) if inst else {})
    outbox.start()
    srv = ThreadingHTTPServer((config.HOST, PORT), Handler)
    log.info("server.start", host=config.HOST, port=PORT, config=config.describe())
    sys.stderr.write("\n接班  →  http://%s:%d/\n" % (config.HOST, PORT))
    if not inst:
        sys.stderr.write("首次启动：打开首页完成机构初始化。\n\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        outbox.stop()
        log.info("server.stop")


if __name__ == "__main__":
    main()
