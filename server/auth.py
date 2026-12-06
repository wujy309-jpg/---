"""
账号与会话。

三条边界：

1. **密码只存 scrypt 哈希**，带独立盐。比较用 constant-time。
2. **会话是不透明随机串**，落库、可注销、可过期；浏览器拿的是 HttpOnly Cookie，
   JS 拿不到，XSS 偷不走。
3. **CSRF 单独一层**：Cookie 会被浏览器自动带上，所以所有写请求都要带
   `X-CSRF-Token`。这个值不在 Cookie 里，只通过 `/api/me` 发给同源页面。

身份有三种主体，对应三种真实的接入方式：

    staff   员工账号密码登录（院长 / 护理员 / 替班）
    kiosk   床边设备配对码绑定（一台平板绑一张床，一次配好长期用）
    family  家属邀请码加入（微信里点开，绑定到自己的老人）

会话表里存的是「主体类型 + 主体 id」，不是角色。角色永远是查出来的——
把角色写进会话，改一次权限就要等所有人重新登录。
"""
import base64
import hashlib
import hmac
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

import config
import org
from domain import memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  sid           TEXT PRIMARY KEY,
  subject_type  TEXT NOT NULL,
  subject_id    INTEGER NOT NULL,
  csrf          TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  expires_at    TEXT NOT NULL,
  last_seen_at  TEXT,
  revoked_at    TEXT,
  user_agent    TEXT,
  ip            TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_subject ON sessions(subject_type, subject_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry  ON sessions(expires_at);
"""

_LOCK = threading.RLock()

# scrypt 参数：约 16MB 内存 / 每次登录几十毫秒。给人用的密码，这个量级合适。
_N, _R, _P = 16384, 8, 1
_MAXMEM = 64 * 1024 * 1024
MIN_PASSWORD = 8
PBKDF2_ITERATIONS = 210000


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def init():
    with _LOCK:
        conn = memory.connect()
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()


# ─────────────────────────── 密码 ───────────────────────────
def check_password_policy(password):
    password = password or ""
    if len(password) < MIN_PASSWORD:
        raise ValueError("密码至少 %d 位" % MIN_PASSWORD)
    if len(password) > 128:
        raise ValueError("密码太长")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("密码里要同时有字母和数字")
    return password


def hash_password(password):
    password = check_password_policy(password)
    salt = secrets.token_bytes(16)
    algo, digest, meta = _kdf(password, salt)
    return "%s$%s$%s$%s" % (algo, meta, _b64(salt), _b64(digest))


def verify_password(stored, password):
    try:
        parts = (stored or "").split("$")
        algo = parts[0]
        if algo == "scrypt":
            _, n, r, p, salt, digest = parts
            got = hashlib.scrypt((password or "").encode("utf-8"), salt=_unb64(salt),
                                 n=int(n), r=int(r), p=int(p), dklen=len(_unb64(digest)),
                                 maxmem=_MAXMEM)
            return hmac.compare_digest(got, _unb64(digest))
        if algo == "pbkdf2":
            _, iters, salt, digest = parts
            got = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                      _unb64(salt), int(iters), dklen=len(_unb64(digest)))
            return hmac.compare_digest(got, _unb64(digest))
        return False
    except (ValueError, TypeError):
        return False


def _kdf(password, salt):
    """优先 scrypt；这个 Python 构建没带 OpenSSL scrypt 时退回 PBKDF2。

    两个都是标准库、都是有迭代成本的 KDF。退回时把算法写进哈希串，
    以后换机器、换 Python 也验得出来，不需要迁移密码。
    """
    raw = password.encode("utf-8")
    if hasattr(hashlib, "scrypt"):
        try:
            digest = hashlib.scrypt(raw, salt=salt, n=_N, r=_R, p=_P, dklen=32, maxmem=_MAXMEM)
            return "scrypt", digest, "%d$%d$%d" % (_N, _R, _P)
        except (AttributeError, ValueError):
            pass
    iterations = PBKDF2_ITERATIONS
    return "pbkdf2", hashlib.pbkdf2_hmac("sha256", raw, salt, iterations, dklen=32), str(iterations)


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _unb64(text):
    return base64.b64decode(text.encode("ascii"))


# ─────────────────────────── 会话 ───────────────────────────
def _ttl(subject_type):
    if subject_type == "kiosk":
        return config.KIOSK_TTL
    if subject_type == "family":
        return config.FAMILY_TTL
    return config.SESSION_TTL


def issue(subject_type, subject_id, user_agent="", ip=""):
    """建一个会话。返回 (sid, csrf, expires_at)。"""
    ttl = _ttl(subject_type)
    now = _now()
    sid = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    exp = now + timedelta(seconds=ttl)
    with _LOCK:
        conn = memory.connect()
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_iso(now),))
        conn.execute(
            "INSERT INTO sessions(sid, subject_type, subject_id, csrf, created_at, expires_at,"
            " last_seen_at, user_agent, ip) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, subject_type, int(subject_id), csrf, _iso(now), _iso(exp), _iso(now),
             (user_agent or "")[:200], (ip or "")[:60]))
        conn.commit()
        conn.close()
    return sid, csrf, _iso(exp)


def _session_row(sid):
    if not sid:
        return None
    with _LOCK:
        conn = memory.connect()
        row = conn.execute("SELECT * FROM sessions WHERE sid=?", (sid,)).fetchone()
        conn.close()
    return dict(row) if row else None


def resolve(sid):
    """sid → 会话行。过期或已注销返回 None。"""
    row = _session_row(sid)
    if not row or row.get("revoked_at"):
        return None
    try:
        exp = datetime.fromisoformat(row["expires_at"])
    except (ValueError, TypeError):
        return None
    if exp <= _now():
        return None
    return row


def touch(sid):
    with _LOCK:
        conn = memory.connect()
        conn.execute("UPDATE sessions SET last_seen_at=? WHERE sid=?", (_iso(_now()), sid))
        conn.commit()
        conn.close()


def revoke(sid):
    if not sid:
        return
    with _LOCK:
        conn = memory.connect()
        conn.execute("DELETE FROM sessions WHERE sid=?", (sid,))
        conn.commit()
        conn.close()


def revoke_subject(subject_type, subject_id):
    with _LOCK:
        conn = memory.connect()
        conn.execute("DELETE FROM sessions WHERE subject_type=? AND subject_id=?",
                     (subject_type, int(subject_id)))
        conn.commit()
        conn.close()


def principal(row):
    """会话行 → 调用方身份。角色是查出来的，不是存出来的。"""
    if not row:
        return None
    kind = row["subject_type"]
    if kind == "staff":
        person = org.staff_any(row["subject_id"])
        if not person or not person.get("active"):
            return None
        return {
            "sid": row["sid"], "csrf": row["csrf"], "kind": "staff",
            "id": person["id"], "orgId": person["org_id"],
            "role": person["role"], "name": person["display_name"],
            # 工号是给账本用的身份；自增 id 只在本系统内部用，不当工号发出去。
            "staffNo": (person.get("staff_no") or "").strip(),
            "title": person.get("title") or org.ROLE_TITLE.get(person["role"], ""),
            "bed": None, "residentId": None, "residentName": None,
            "home": "/admin" if person["role"] == "admin" else "/nurse",
        }
    if kind == "kiosk":
        dev = org.kiosk(row["subject_id"])
        if not dev or not dev.get("active"):
            return None
        beds = {b["id"]: b for b in org.beds(dev["org_id"])}
        bed = beds.get(dev["bed_id"])
        if not bed:
            return None
        res = next((r for r in org.residents(dev["org_id"]) if r.get("bed_id") == dev["bed_id"]), None)
        return {
            "sid": row["sid"], "csrf": row["csrf"], "kind": "kiosk",
            "id": dev["id"], "orgId": dev["org_id"], "role": "elder",
            "name": (res or {}).get("name") or "%d 床" % bed["code"],
            "title": "%d 床" % bed["code"], "bed": int(bed["code"]),
            "residentId": (res or {}).get("id"), "residentName": (res or {}).get("name"),
            "home": "/elder",
        }
    if kind == "family":
        link = org.family_link(row["subject_id"])
        if not link or not link.get("active"):
            return None
        res = org.resident(link["org_id"], link["resident_id"])
        if not res or res.get("status") != "in" or not res.get("bed_code"):
            return None
        return {
            "sid": row["sid"], "csrf": row["csrf"], "kind": "family",
            "id": link["id"], "orgId": link["org_id"], "role": "family",
            "name": link["name"], "title": link.get("relation") or "家属",
            "bed": int(res["bed_code"]), "residentId": res["id"], "residentName": res["name"],
            "home": "/family",
        }
    return None


def login(username, password, user_agent="", ip=""):
    """账号密码登录。失败只有一种回答，不告诉对方是账号还是密码错了。"""
    person = org.staff_by_username(username)
    if not person or not verify_password(person.get("password_hash"), password):
        return None
    if not person.get("active"):
        return None
    org.touch_login(person["org_id"], person["id"])
    sid, csrf, exp = issue("staff", person["id"], user_agent, ip)
    return {"sid": sid, "csrf": csrf, "expiresAt": exp,
            "user": {"id": person["id"], "username": person["username"],
                     "name": person["display_name"], "role": person["role"],
                     "title": person.get("title") or org.ROLE_TITLE.get(person["role"], "")}}


def start_kiosk(code, user_agent="", ip=""):
    dev = org.kiosk_by_pair_code(code)
    if not dev:
        return None
    try:
        exp = datetime.fromisoformat(dev["pair_expires_at"])
        if exp <= _now():
            return None
    except (ValueError, TypeError):
        return None
    org.mark_kiosk_paired(dev["id"])
    sid, csrf, expires = issue("kiosk", dev["id"], user_agent, ip)
    return {"sid": sid, "csrf": csrf, "expiresAt": expires}


def join_family(code, user_agent="", ip="", name="", relation="", phone=""):
    """家属加入。两种入口：

    - 家属邀请码：一次性，直接建立会话；
    - 老人扫码绑定码：先回 needsProfile（不建会话），家属填完姓名/关系后
      再调一次，才消耗码并建 family_links。
    """
    code = str(code or "").strip()
    link = org.family_by_invite(code)
    if link:
        if link.get("resident_status") != "in" or not link.get("bed_code"):
            return None
        try:
            exp = datetime.fromisoformat(link["invite_expires_at"])
            if exp <= _now():
                return None
        except (ValueError, TypeError):
            return None
        org.mark_family_joined(link["id"])
        sid, csrf, expires = issue("family", link["id"], user_agent, ip)
        return {"sid": sid, "csrf": csrf, "expiresAt": expires}

    elder = org.elder_code(code)
    if not elder or not org.elder_code_usable(elder):
        return None
    name = str(name or "").strip()
    if not name:
        # 扫码后先确认「绑到谁」，再让家属填自己的身份；这一步不发会话。
        return {"needsProfile": True, "residentName": elder["resident_name"],
                "bed": int(elder["bed_code"])}
    link_id = org.claim_elder_code(code, {"name": name,
                                          "relation": str(relation or "").strip(),
                                          "phone": str(phone or "").strip()},
                                   actor="家属/%s" % name)
    if not link_id:
        return None
    sid, csrf, expires = issue("family", link_id, user_agent, ip)
    return {"sid": sid, "csrf": csrf, "expiresAt": expires}


def describe():
    with _LOCK:
        conn = memory.connect()
        rows = conn.execute("SELECT subject_type, COUNT(*) AS n FROM sessions "
                            "WHERE expires_at > ? GROUP BY subject_type", (_iso(_now()),)).fetchall()
        conn.close()
    return {r["subject_type"]: r["n"] for r in rows}
