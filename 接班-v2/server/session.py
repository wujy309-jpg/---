"""
设备会话。

以前 token 放在每一个 API 的 URL 里（`/api/view?t=nurse-li`）：日志里有、
Referer 里有、截图里有，而且 URL 一贴出去就等于把身份给出去了。

现在的流程：

    1. 页面带着 `?t=<设备凭证>` 打开（用一次，来自入口页/控制台）
    2. 前端 POST /api/session 换取一个**会话 id**（服务端落库，12 小时过期）
    3. 前端立刻把 URL 上的 t 抹掉（history.replaceState），
       会话 id 存 sessionStorage —— 按标签页隔离，所以同一个浏览器
       能同时是护理端、老人端、家属端，不会互相串身份
    4. 之后所有请求用 `Authorization: Bearer <会话 id>`

为什么不用 cookie：cookie 是同源共享的，开五个标签页演示四个端时，
最后打开的那个会覆盖其余所有标签页的身份。演示形态要求按标签页隔离。
而且 Bearer 不会被浏览器自动带上，天然没有 CSRF 问题。

设备凭证（第 1 步那个）在生产里应该来自机构管理员签发；这里由
`config.DEVICE_TOKENS` 提供，默认是无密钥的演示凭证，可用环境变量覆盖。
"""
import secrets
import threading
from datetime import datetime, timedelta, timezone

import config
import roles
from domain import memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS device_sessions (
  sid        TEXT PRIMARY KEY,
  token      TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
"""

_LOCK = threading.RLock()


def _utc():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def init():
    with _LOCK:
        conn = memory.connect()
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()


def issue(token, ttl_seconds=None):
    """把一个有效的设备凭证换成一个会话。返回 (sid, expires_at)。"""
    if not roles.resolve(token):
        raise ValueError("无效的设备凭证")
    ttl = int(ttl_seconds or config.SESSION_TTL)
    now = _utc()
    exp = now + timedelta(seconds=ttl)
    sid = secrets.token_urlsafe(24)
    with _LOCK:
        conn = memory.connect()
        conn.execute("DELETE FROM device_sessions WHERE expires_at < ?", (_iso(now),))
        conn.execute("INSERT INTO device_sessions(sid, token, created_at, expires_at)"
                     " VALUES(?,?,?,?)", (sid, token, _iso(now), _iso(exp)))
        conn.commit()
        conn.close()
    return sid, _iso(exp)


def resolve(sid):
    """会话 id → 设备凭证。过期、缺失、坏值一律返回 None。"""
    if not sid:
        return None
    with _LOCK:
        conn = memory.connect()
        row = conn.execute("SELECT token, expires_at FROM device_sessions WHERE sid=?",
                           (sid,)).fetchone()
        conn.close()
    if not row:
        return None
    try:
        exp = datetime.fromisoformat(row["expires_at"])
    except (ValueError, TypeError):
        return None
    if exp <= _utc():
        return None
    return row["token"]


def revoke(sid):
    if not sid:
        return
    with _LOCK:
        conn = memory.connect()
        conn.execute("DELETE FROM device_sessions WHERE sid=?", (sid,))
        conn.commit()
        conn.close()


def describe():
    with _LOCK:
        conn = memory.connect()
        n = conn.execute("SELECT COUNT(*) AS n FROM device_sessions").fetchone()["n"]
        conn.close()
    return {"active": n, "ttl": config.SESSION_TTL}
