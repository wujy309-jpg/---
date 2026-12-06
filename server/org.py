"""
机构与名册。所有「谁在这个机构里」的事实都在这里，领域层只读它算出来的视图。

一张部署 = 一个机构（单机构在院系统，符合养老院「一套系统管一个院子」的采购方式）。
表里仍然带 org_id：将来要做集团多院区，加的是数据，不是重写。

    organizations   机构
    floors          楼层
    teams           班组（护理组）
    beds            床位（业务上说的「3 床」就是 beds.code）
    staff           员工账号（admin 院长 / nurse 护理员 / relief 替班）
    residents       在院老人
    family_links    家属绑定（一个老人可以绑多位家属）
    kiosks          床边设备（一台设备绑一张床）
    admin_audit     管理操作审计（谁改了名册、什么时候、改了什么）

所有写操作都在事务里，并且写一条 admin_audit——名册是别人要签字的东西，
不能改了没痕迹。
"""
import re
import sqlite3
import threading
from datetime import datetime, timedelta

from domain import memory

SCHEMA = """
CREATE TABLE IF NOT EXISTS organizations (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  short_name  TEXT,
  address     TEXT,
  phone       TEXT,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS floors (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id  INTEGER NOT NULL,
  name    TEXT NOT NULL,
  sort    INTEGER DEFAULT 0,
  UNIQUE(org_id, name)
);
CREATE TABLE IF NOT EXISTS teams (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id   INTEGER NOT NULL,
  floor_id INTEGER,
  name     TEXT NOT NULL,
  kind     TEXT DEFAULT 'nursing',
  sort     INTEGER DEFAULT 0,
  UNIQUE(org_id, name)
);
CREATE TABLE IF NOT EXISTS beds (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id   INTEGER NOT NULL,
  floor_id INTEGER,
  team_id  INTEGER,
  code     INTEGER NOT NULL,
  room     TEXT,
  label    TEXT,
  active   INTEGER DEFAULT 1,
  UNIQUE(org_id, code)
);
CREATE TABLE IF NOT EXISTS staff (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id        INTEGER NOT NULL,
  team_id       INTEGER,
  role          TEXT NOT NULL,
  display_name  TEXT NOT NULL,
  title         TEXT,
  username      TEXT NOT NULL UNIQUE,
  phone         TEXT,
  staff_no      TEXT,
  password_hash TEXT NOT NULL,
  active        INTEGER DEFAULT 1,
  created_at    TEXT NOT NULL,
  last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS residents (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id         INTEGER NOT NULL,
  bed_id         INTEGER,
  name           TEXT NOT NULL,
  gender         TEXT,
  age            INTEGER,
  tag            TEXT,
  note           TEXT,
  visit_slot     TEXT DEFAULT '周三上午',
  admission_date TEXT,
  status         TEXT DEFAULT 'in',
  created_at     TEXT NOT NULL,
  updated_at     TEXT
);
CREATE TABLE IF NOT EXISTS family_links (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id            INTEGER NOT NULL,
  resident_id       INTEGER NOT NULL,
  name              TEXT NOT NULL,
  phone             TEXT,
  relation          TEXT,
  invite_code       TEXT UNIQUE,
  invite_expires_at TEXT,
  joined_at         TEXT,
  active            INTEGER DEFAULT 1,
  created_at        TEXT NOT NULL,
  viewed_at         TEXT,
  viewed_items      INTEGER DEFAULT 0,
  confirmed_at      TEXT,
  confirmed_items   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS elder_codes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id       INTEGER NOT NULL,
  resident_id  INTEGER NOT NULL,
  code         TEXT NOT NULL UNIQUE,
  expires_at   TEXT NOT NULL,
  max_uses     INTEGER NOT NULL DEFAULT 1,
  uses         INTEGER NOT NULL DEFAULT 0,
  active       INTEGER DEFAULT 1,
  created_at   TEXT NOT NULL,
  created_by   TEXT
);
CREATE TABLE IF NOT EXISTS kiosks (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id          INTEGER NOT NULL,
  bed_id          INTEGER NOT NULL,
  name            TEXT,
  pair_code       TEXT,
  pair_expires_at TEXT,
  paired_at       TEXT,
  active          INTEGER DEFAULT 1,
  created_at      TEXT NOT NULL,
  UNIQUE(org_id, bed_id)
);
CREATE TABLE IF NOT EXISTS admin_audit (
  seq    INTEGER PRIMARY KEY AUTOINCREMENT,
  at     TEXT NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_staff_org      ON staff(org_id, active);
CREATE INDEX IF NOT EXISTS idx_resident_org   ON residents(org_id, status);
CREATE INDEX IF NOT EXISTS idx_family_res     ON family_links(resident_id, active);
CREATE INDEX IF NOT EXISTS idx_elder_code_res ON elder_codes(resident_id, active);
CREATE INDEX IF NOT EXISTS idx_kiosk_org      ON kiosks(org_id, active);
"""

_LOCK = threading.RLock()

ROLE_LABEL = {"admin": "院长", "nurse": "护理员", "relief": "替班"}
ROLE_TITLE = {"admin": "院长", "nurse": "护理员", "relief": "替班护理员"}


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm(text, limit=80):
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


def _int(value, low, high, label):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError("%s必须是数字" % label)
    if not (low <= n <= high):
        raise ValueError("%s要在 %d–%d 之间" % (label, low, high))
    return n


def _row(row):
    return dict(row) if row else None


def _rows(rows):
    return [dict(r) for r in rows]


class _Tx:
    """一个事务。写操作都在里面，失败回滚。"""

    def __enter__(self):
        self.conn = memory.connect()
        self.conn.execute("BEGIN")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            self.conn.rollback()
        else:
            self.conn.commit()
        self.conn.close()
        return False


def _migrate(conn):
    """老库补列。只加不删，跑多少次都安全。

    工号是这一版新加的：账本上「谁做的」要写工号，而自增 id 不是工号，
    把它当工号显示出去，院长看到的是「李秀莲 2」。
    """
    def add(table, columns):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        for name, ddl in columns:
            if name not in cols:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))

    add("staff", (("staff_no", "TEXT"),))
    # 家属回执：她什么时候看过、看到几条、确认过几条。
    # 院长端要能回答「这条通知她到底看了没有」。
    add("family_links", (
        ("viewed_at", "TEXT"),
        ("viewed_items", "INTEGER DEFAULT 0"),
        ("confirmed_at", "TEXT"),
        ("confirmed_items", "INTEGER DEFAULT 0"),
    ))


def init():
    with _LOCK:
        conn = memory.connect()
        conn.executescript(SCHEMA)
        _migrate(conn)
        _ensure_area_columns(conn)
        conn.commit()
        conn.close()


# 工作区：哪栋楼、第几层、房间号从哪到哪。老库没有这些列，启动时补上。
AREA_COLUMNS = (("building", "TEXT"), ("floor_no", "INTEGER"),
                ("room_from", "TEXT"), ("room_to", "TEXT"))


def _ensure_area_columns(conn):
    have = {row[1] for row in conn.execute("PRAGMA table_info(floors)")}
    for name, kind in AREA_COLUMNS:
        if name not in have:
            conn.execute("ALTER TABLE floors ADD COLUMN %s %s" % (name, kind))


def _room_no(text):
    """A12015 → 2015；只看末尾的数字串，认不出来就返回 None。"""
    match = re.search(r"(\d+)\s*$", str(text or ""))
    return int(match.group(1)) if match else None


def floor_area(floor):
    """一层楼的工作区描述。没配过就返回 None，页面不硬编。"""
    if not floor:
        return None
    building = _norm(floor.get("building"), 20)
    room_from = _norm(floor.get("room_from"), 20)
    room_to = _norm(floor.get("room_to"), 20)
    if not (building or room_from or room_to):
        return None
    a, b = _room_no(room_from), _room_no(room_to)
    rooms = (b - a + 1) if (a is not None and b is not None and b >= a) else None
    floor_no = floor.get("floor_no")
    floor_no = int(floor_no) if str(floor_no or "").isdigit() else None
    label = ""
    if building:
        label += building + " 号楼"
    if floor_no:
        label += (" " if label else "") + "%d 楼" % floor_no
    if room_from and room_to:
        label += (" · " if label else "") + "%s–%s" % (room_from, room_to)
    if rooms:
        label += "（一层 %d 间）" % rooms
    return {"building": building, "floorNo": floor_no, "floor": floor_no,
            "roomFrom": room_from, "roomTo": room_to, "rooms": rooms,
            "label": label, "floorName": _norm(floor.get("name"), 20)}


def set_floor_area(org_id, floor_id, building="", floor_no=None, room_from="", room_to="", actor="系统"):
    """给一层楼配工作区。演示和初始化向导都用它。"""
    with _LOCK:
        with _Tx() as conn:
            conn.execute(
                "UPDATE floors SET building=?, floor_no=?, room_from=?, room_to=? WHERE id=? AND org_id=?",
                (_norm(building, 20), floor_no, _norm(room_from, 20), _norm(room_to, 20),
                 floor_id, org_id))
    return floor_area(next((f for f in floors(org_id) if f["id"] == floor_id), None))


def staff_area(org_id, staff_id):
    """这个人今天在哪个工作区：员工 → 班组 → 楼层 → 描述。"""
    conn = memory.connect()
    row = conn.execute(
        "SELECT f.* FROM staff s JOIN teams t ON t.id = s.team_id JOIN floors f ON f.id = t.floor_id "
        "WHERE s.id = ? AND s.org_id = ?", (staff_id, org_id)).fetchone()
    if not row:
        row = conn.execute(
            "SELECT f.* FROM staff s JOIN floors f ON f.org_id = s.org_id "
            "WHERE s.id = ? AND s.org_id = ? ORDER BY f.sort, f.id LIMIT 1",
            (staff_id, org_id)).fetchone()
    conn.close()
    return floor_area(dict(row) if row else None)


# ─────────────────────────── 机构 ───────────────────────────
def current():
    """当前部署的机构。没有就返回 None（前端据此进初始化向导）。"""
    with _LOCK:
        conn = memory.connect()
        row = conn.execute("SELECT * FROM organizations ORDER BY id LIMIT 1").fetchone()
        conn.close()
    return _row(row)


def create_org(name, short_name="", address="", phone="", actor="系统"):
    name = _norm(name, 40)
    if not name:
        raise ValueError("机构名称不能为空")
    with _LOCK:
        if current():
            raise ValueError("这个部署已经有机构了，不能重复初始化")
        with _Tx() as conn:
            cur = conn.execute(
                "INSERT INTO organizations(name, short_name, address, phone, created_at) VALUES(?,?,?,?,?)",
                (name, _norm(short_name, 20), _norm(address, 120), _norm(phone, 30), _now()))
            org_id = cur.lastrowid
            conn.execute(
                "INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                (_now(), actor, "org.create", name, "初始化机构"))
        return org_id


def update_org(org_id, patch, actor):
    fields, values = [], []
    for key, label, limit in (("name", "机构名称", 40), ("short_name", "简称", 20),
                              ("address", "地址", 120), ("phone", "电话", 30)):
        if key in patch:
            value = _norm(patch.get(key), limit)
            if key == "name" and not value:
                raise ValueError("机构名称不能为空")
            fields.append("%s=?" % key)
            values.append(value)
    if not fields:
        return current()
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE organizations SET %s WHERE id=?" % ", ".join(fields), values + [org_id])
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "org.update", "机构资料", "修改机构信息"))
    return current()


# ─────────────────────────── 楼层与班组 ───────────────────────────
def floors(org_id):
    conn = memory.connect()
    rows = _rows(conn.execute("SELECT * FROM floors WHERE org_id=? ORDER BY sort, id", (org_id,)))
    conn.close()
    return rows


def teams(org_id):
    conn = memory.connect()
    rows = _rows(conn.execute("SELECT * FROM teams WHERE org_id=? ORDER BY sort, id", (org_id,)))
    conn.close()
    return rows


def create_floor(org_id, name, actor):
    name = _norm(name, 20)
    if not name:
        raise ValueError("楼层名称不能为空")
    with _LOCK:
        with _Tx() as conn:
            try:
                cur = conn.execute("INSERT INTO floors(org_id, name, sort) VALUES(?,?,?)",
                                   (org_id, name, _count(conn, "floors", org_id)))
            except sqlite3.IntegrityError:
                raise ValueError("这个楼层已经有了")
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "floor.create", name, "新增楼层"))
            return cur.lastrowid


def rename_floor(org_id, floor_id, name, actor):
    name = _norm(name, 20)
    if not name:
        raise ValueError("楼层名称不能为空")
    with _LOCK:
        with _Tx() as conn:
            try:
                conn.execute("UPDATE floors SET name=? WHERE org_id=? AND id=?", (name, org_id, floor_id))
            except sqlite3.IntegrityError:
                raise ValueError("这个楼层已经有了")
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "floor.rename", name, "改名"))


def delete_floor(org_id, floor_id, actor):
    with _LOCK:
        with _Tx() as conn:
            used = conn.execute("SELECT COUNT(*) AS n FROM beds WHERE org_id=? AND floor_id=? AND active=1",
                                (org_id, floor_id)).fetchone()["n"]
            if used:
                raise ValueError("这个楼层还有 %d 张在用床位，先把床位挪走" % used)
            row = conn.execute("SELECT name FROM floors WHERE org_id=? AND id=?", (org_id, floor_id)).fetchone()
            if not row:
                raise ValueError("没有这个楼层")
            conn.execute("UPDATE beds SET floor_id=NULL WHERE org_id=? AND floor_id=?", (org_id, floor_id))
            conn.execute("UPDATE teams SET floor_id=NULL WHERE org_id=? AND floor_id=?", (org_id, floor_id))
            conn.execute("DELETE FROM floors WHERE org_id=? AND id=?", (org_id, floor_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "floor.delete", row["name"], "删除楼层"))


def create_team(org_id, name, floor_id, actor):
    name = _norm(name, 20)
    if not name:
        raise ValueError("班组名称不能为空")
    with _LOCK:
        with _Tx() as conn:
            try:
                cur = conn.execute("INSERT INTO teams(org_id, floor_id, name, sort) VALUES(?,?,?,?)",
                                   (org_id, floor_id or None, name, _count(conn, "teams", org_id)))
            except sqlite3.IntegrityError:
                raise ValueError("这个班组已经有了")
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "team.create", name, "新增班组"))
            return cur.lastrowid


def delete_team(org_id, team_id, actor):
    with _LOCK:
        with _Tx() as conn:
            row = conn.execute("SELECT name FROM teams WHERE org_id=? AND id=?", (org_id, team_id)).fetchone()
            if not row:
                raise ValueError("没有这个班组")
            conn.execute("UPDATE beds SET team_id=NULL WHERE org_id=? AND team_id=?", (org_id, team_id))
            conn.execute("UPDATE staff SET team_id=NULL WHERE org_id=? AND team_id=?", (org_id, team_id))
            conn.execute("DELETE FROM teams WHERE org_id=? AND id=?", (org_id, team_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "team.delete", row["name"], "删除班组"))


# ─────────────────────────── 床位 ───────────────────────────
def beds(org_id, active_only=True):
    sql = ("SELECT b.*, f.name AS floor_name, t.name AS team_name, "
           "r.id AS resident_id, r.name AS resident_name, r.status AS resident_status "
           "FROM beds b LEFT JOIN floors f ON f.id=b.floor_id "
           "LEFT JOIN teams t ON t.id=b.team_id "
           "LEFT JOIN residents r ON r.bed_id=b.id AND r.status='in' "
           "WHERE b.org_id=?" + (" AND b.active=1" if active_only else "") +
           " ORDER BY b.code")
    conn = memory.connect()
    rows = _rows(conn.execute(sql, (org_id,)))
    conn.close()
    return rows


def create_bed(org_id, code, room, floor_id, team_id, actor):
    code = _int(code, 1, 999, "床位号")
    with _LOCK:
        with _Tx() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO beds(org_id, floor_id, team_id, code, room) VALUES(?,?,?,?,?)",
                    (org_id, floor_id or None, team_id or None, code, _norm(room, 20)))
            except sqlite3.IntegrityError:
                raise ValueError("%d 床已经存在" % code)
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "bed.create", "%d 床" % code, "新增床位"))
            return cur.lastrowid


def update_bed(org_id, bed_id, patch, actor):
    row = _bed(org_id, bed_id)
    code = _int(patch.get("code", row["code"]), 1, 999, "床位号")
    with _LOCK:
        with _Tx() as conn:
            try:
                conn.execute("UPDATE beds SET code=?, room=?, floor_id=?, team_id=? WHERE org_id=? AND id=?",
                             (code, _norm(patch.get("room", row["room"]), 20),
                              patch.get("floor_id", row["floor_id"]) or None,
                              patch.get("team_id", row["team_id"]) or None, org_id, bed_id))
            except sqlite3.IntegrityError:
                raise ValueError("%d 床已经存在" % code)
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "bed.update", "%d 床" % row["code"], "改为 %d 床" % code))
    return _bed(org_id, bed_id)


def delete_bed(org_id, bed_id, actor):
    row = _bed(org_id, bed_id)
    with _LOCK:
        with _Tx() as conn:
            living = conn.execute("SELECT COUNT(*) AS n FROM residents WHERE bed_id=? AND status='in'",
                                  (bed_id,)).fetchone()["n"]
            if living:
                raise ValueError("%d 床还有在院老人，先把老人转出" % row["code"])
            conn.execute("UPDATE kiosks SET active=0 WHERE org_id=? AND bed_id=?", (org_id, bed_id))
            conn.execute("UPDATE beds SET active=0 WHERE org_id=? AND id=?", (org_id, bed_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "bed.delete", "%d 床" % row["code"], "停用床位"))


def _bed(org_id, bed_id):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM beds WHERE org_id=? AND id=?", (org_id, bed_id)).fetchone()
    conn.close()
    if not row:
        raise ValueError("没有这张床位")
    return dict(row)


# ─────────────────────────── 员工 ───────────────────────────
def staff(org_id, include_inactive=False):
    sql = ("SELECT s.*, t.name AS team_name FROM staff s LEFT JOIN teams t ON t.id=s.team_id "
           "WHERE s.org_id=?" + ("" if include_inactive else " AND s.active=1") + " ORDER BY s.id")
    conn = memory.connect()
    rows = _rows(conn.execute(sql, (org_id,)))
    conn.close()
    for r in rows:
        r.pop("password_hash", None)
    return rows


def staff_by_username(username):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM staff WHERE lower(username)=lower(?) AND active=1",
                       (_norm(username, 40),)).fetchone()
    conn.close()
    return _row(row)


def staff_by_id(org_id, staff_id):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM staff WHERE org_id=? AND id=?", (org_id, staff_id)).fetchone()
    conn.close()
    return _row(row)


def staff_any(staff_id):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM staff WHERE id=?", (staff_id,)).fetchone()
    conn.close()
    return _row(row)


def create_staff(org_id, data, password_hash, actor):
    username = _norm(data.get("username"), 40).lower()
    name = _norm(data.get("display_name"), 30)
    role = data.get("role")
    if not username or not re.match(r"^[a-z0-9][a-z0-9._-]{2,39}$", username):
        raise ValueError("账号要 3–40 位，只能用小写字母、数字、点、下划线")
    if not name:
        raise ValueError("姓名不能为空")
    if role not in ROLE_LABEL:
        raise ValueError("角色只能是院长 / 护理员 / 替班")
    with _LOCK:
        with _Tx() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO staff(org_id, team_id, role, display_name, title, username, phone,"
                    " staff_no, password_hash, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (org_id, data.get("team_id") or None, role, name,
                     _norm(data.get("title"), 30) or ROLE_TITLE[role], username,
                     _norm(data.get("phone"), 30), _norm(data.get("staff_no"), 20),
                     password_hash, _now()))
            except sqlite3.IntegrityError:
                raise ValueError("账号 %s 已经被用了" % username)
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "staff.create", name, "新增%s账号 %s" % (ROLE_LABEL[role], username)))
            return cur.lastrowid


def update_staff(org_id, staff_id, patch, actor, password_hash=None):
    row = staff_by_id(org_id, staff_id)
    if not row:
        raise ValueError("没有这个员工")
    role = patch.get("role", row["role"])
    if role not in ROLE_LABEL:
        raise ValueError("角色只能是院长 / 护理员 / 替班")
    with _LOCK:
        # 不能把最后一个院长降级或停用，否则这家机构没人能改配置了
        if row["role"] == "admin" and (role != "admin" or patch.get("active") is False):
            with _Tx() as conn:
                others = conn.execute(
                    "SELECT COUNT(*) AS n FROM staff WHERE org_id=? AND role='admin' AND active=1 AND id<>?",
                    (org_id, staff_id)).fetchone()["n"]
            if not others:
                raise ValueError("这是最后一个院长账号，不能降级或停用")
        with _Tx() as conn:
            conn.execute(
                "UPDATE staff SET display_name=?, title=?, role=?, team_id=?, phone=?, staff_no=?,"
                " active=? WHERE org_id=? AND id=?",
                (_norm(patch.get("display_name", row["display_name"]), 30),
                 _norm(patch.get("title", row["title"]), 30) or ROLE_TITLE[role], role,
                 patch.get("team_id", row["team_id"]) or None, _norm(patch.get("phone", row["phone"]), 30),
                 _norm(patch.get("staff_no", row.get("staff_no")), 20),
                 0 if patch.get("active") is False else 1, org_id, staff_id))
            if password_hash:
                conn.execute("UPDATE staff SET password_hash=? WHERE org_id=? AND id=?",
                             (password_hash, org_id, staff_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "staff.update", row["display_name"],
                          "重置密码" if password_hash else "修改资料"))
    return staff_by_id(org_id, staff_id)


def delete_staff(org_id, staff_id, actor):
    row = staff_by_id(org_id, staff_id)
    if not row:
        raise ValueError("没有这个员工")
    update_staff(org_id, staff_id, {"active": False}, actor)


def touch_login(org_id, staff_id):
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE staff SET last_login_at=? WHERE org_id=? AND id=?",
                         (_now(), org_id, staff_id))


# ─────────────────────────── 老人 ───────────────────────────
def residents(org_id, include_out=False):
    sql = ("SELECT r.*, b.code AS bed_code, b.room, f.name AS floor_name "
           "FROM residents r LEFT JOIN beds b ON b.id=r.bed_id "
           "LEFT JOIN floors f ON f.id=b.floor_id "
           "WHERE r.org_id=?" + ("" if include_out else " AND r.status='in'") + " ORDER BY b.code, r.id")
    conn = memory.connect()
    rows = _rows(conn.execute(sql, (org_id,)))
    conn.close()
    return rows


def resident(org_id, resident_id):
    conn = memory.connect()
    row = conn.execute(
        "SELECT r.*, b.code AS bed_code FROM residents r LEFT JOIN beds b ON b.id=r.bed_id "
        "WHERE r.org_id=? AND r.id=?", (org_id, resident_id)).fetchone()
    conn.close()
    return _row(row)


def create_resident(org_id, data, actor):
    name = _norm(data.get("name"), 30)
    if not name:
        raise ValueError("老人姓名不能为空")
    bed_id = data.get("bed_id") or None
    age = data.get("age")
    if age not in (None, ""):
        age = _int(age, 40, 120, "年龄")
    else:
        age = None
    with _LOCK:
        with _Tx() as conn:
            if bed_id:
                taken = conn.execute("SELECT COUNT(*) AS n FROM residents WHERE bed_id=? AND status='in'",
                                     (bed_id,)).fetchone()["n"]
                if taken:
                    raise ValueError("这张床已经有人住了")
            cur = conn.execute(
                "INSERT INTO residents(org_id, bed_id, name, gender, age, tag, note, visit_slot,"
                " admission_date, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?, 'in',?,?)",
                (org_id, bed_id, name, _norm(data.get("gender"), 10), age, _norm(data.get("tag"), 30),
                 _norm(data.get("note"), 300), _norm(data.get("visit_slot"), 20) or "周三上午",
                 _norm(data.get("admission_date"), 20), _now(), _now()))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "resident.create", name, "新增老人档案"))
            return cur.lastrowid


def update_resident(org_id, resident_id, patch, actor):
    row = resident(org_id, resident_id)
    if not row:
        raise ValueError("没有这位老人的档案")
    bed_id = patch.get("bed_id", row["bed_id"]) or None
    age = patch.get("age", row["age"])
    if age not in (None, ""):
        age = _int(age, 40, 120, "年龄")
    else:
        age = None
    with _LOCK:
        with _Tx() as conn:
            if bed_id and bed_id != row["bed_id"]:
                taken = conn.execute("SELECT COUNT(*) AS n FROM residents WHERE bed_id=? AND status='in'",
                                     (bed_id,)).fetchone()["n"]
                if taken:
                    raise ValueError("目标床位已经有人住了")
            conn.execute(
                "UPDATE residents SET bed_id=?, name=?, gender=?, age=?, tag=?, note=?,"
                " visit_slot=?, admission_date=?, updated_at=? WHERE org_id=? AND id=?",
                (bed_id, _norm(patch.get("name", row["name"]), 30), _norm(patch.get("gender", row["gender"]), 10),
                 age, _norm(patch.get("tag", row["tag"]), 30), _norm(patch.get("note", row["note"]), 300),
                 _norm(patch.get("visit_slot", row["visit_slot"]), 20) or "周三上午",
                 _norm(patch.get("admission_date", row["admission_date"]), 20), _now(), org_id, resident_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "resident.update", row["name"], "修改老人档案"))
    return resident(org_id, resident_id)


def discharge_resident(org_id, resident_id, actor):
    """转出。不删档案：历史交接单、审计还要能对上人。"""
    row = resident(org_id, resident_id)
    if not row:
        raise ValueError("没有这位老人的档案")
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE residents SET status='out', bed_id=NULL, updated_at=? "
                         "WHERE org_id=? AND id=?", (_now(), org_id, resident_id))
            conn.execute("UPDATE family_links SET active=0 WHERE resident_id=?", (resident_id,))
            conn.execute("UPDATE elder_codes SET active=0 WHERE resident_id=?", (resident_id,))
            conn.execute("UPDATE kiosks SET active=0 WHERE bed_id=? AND bed_id IS NOT NULL",
                         (row["bed_id"],))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "resident.discharge", row["name"], "办理转出"))
    return resident(org_id, resident_id)


# ─────────────────────────── 批量导入 ───────────────────────────
# 一家 30 床的院，如果只能一次录一位，院长要开 60 次弹窗才能开始交班。
# 这条路让他把 Excel 里已经有的名单直接粘进来：一行一位老人。
_SPLIT = re.compile(r"[\s,，、;；\t]+")
_SEX = {"男": "男", "女": "女", "男性": "男", "女性": "女", "m": "男", "f": "女"}
_BED_PREFIX = re.compile(r"^#?(\d{1,3})\s*(?:床|号床|号)?$")


def parse_import(text):
    """把粘贴的文本拆成老人行。

        3 王秀兰 女 86 高血压
        3床 王秀兰
        7, 孙尽忠, 男, 84, 髋关节术后

    第一列是床位号，第二列是姓名，后面依次认：性别、年龄、剩下都算标签。
    空行与 `#` / `//` 开头的行跳过；坏行不中断，进 errors 原样报回。

    返回 (rows, errors)：rows 是 dict 列表，errors 是 {line, text, reason}。
    """
    rows, errors, seen = [], [], {}
    for number, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        parts = [p for p in _SPLIT.split(line) if p]
        got = _BED_PREFIX.match(parts[0]) if parts else None
        if not got:
            errors.append({"line": number, "text": line, "reason": "第一列要是床位号，比如「3 王秀兰」"})
            continue
        code = int(got.group(1))
        if not 1 <= code <= 999:
            errors.append({"line": number, "text": line, "reason": "床位号要在 1–999 之间"})
            continue
        if code in seen:
            errors.append({"line": number, "text": line,
                           "reason": "和第 %d 行是同一张床" % seen[code]})
            continue
        if len(parts) < 2:
            errors.append({"line": number, "text": line, "reason": "缺老人姓名"})
            continue
        name = parts[1][:30]
        gender, age, tag_parts = "", None, []
        for token in parts[2:]:
            if not gender and token.lower() in _SEX:
                gender = _SEX[token.lower()]
            elif age is None and token.isdigit():
                age = int(token)
            else:
                tag_parts.append(token)
        if age is not None and not 40 <= age <= 120:
            errors.append({"line": number, "text": line, "reason": "年龄要在 40–120 之间"})
            continue
        seen[code] = number
        rows.append({"line": number, "code": code, "name": name, "gender": gender,
                     "age": age, "tag": " ".join(tag_parts)[:30]})
    return rows, errors


def import_residents(org_id, text, floor_id=None, team_id=None, actor="系统"):
    """批量建床 + 建档案。重复导入是安全的：同名同床跳过，别人占着的那张床报错不动。

    新床没有指定楼层/班组就先留空（院长事后可以在名册里改）。
    """
    rows, errors = parse_import(text)
    floor_ids = {f["id"] for f in floors(org_id)}
    team_ids = {t["id"] for t in teams(org_id)}
    floor_id = floor_id if floor_id in floor_ids else None
    team_id = team_id if team_id in team_ids else None

    existing = {b["code"]: b for b in beds(org_id, active_only=False)}
    occupied = {b["code"]: (b["resident_id"], b["resident_name"])
                for b in beds(org_id) if b.get("resident_id")}
    beds_created, residents_created, skipped = 0, 0, []

    for row in rows:
        code = row["code"]
        try:
            if code in occupied:
                resident_id, resident_name = occupied[code]
                if resident_name == row["name"]:
                    skipped.append({"line": row["line"], "text": row["name"],
                                    "reason": "%d 床已经是 %s，跳过" % (code, resident_name)})
                else:
                    errors.append({"line": row["line"], "text": row["name"],
                                   "reason": "%d 床住的是 %s，这一行没有导入" % (code, resident_name)})
                continue
            bed = existing.get(code)
            if bed is not None and not bed.get("active", 1):
                errors.append({"line": row["line"], "text": row["name"],
                               "reason": "%d 床已经停用，先在名册里换一个床位号" % code})
                continue
            if bed is None:
                bed_id = create_bed(org_id, code, "", floor_id, team_id, actor)
                bed = _bed(org_id, bed_id)
                existing[code] = bed
                beds_created += 1
            create_resident(org_id, {"name": row["name"], "gender": row["gender"],
                                     "age": row["age"], "tag": row["tag"],
                                     "bed_id": bed["id"]}, actor)
            residents_created += 1
        except ValueError as exc:
            errors.append({"line": row["line"], "text": row["name"], "reason": str(exc)})

    if beds_created or residents_created:
        record(actor, "roster.import", "批量导入",
               "新增 %d 张床、%d 位老人" % (beds_created, residents_created))
    return {"read": len(rows), "bedsCreated": beds_created, "residentsCreated": residents_created,
            "skipped": skipped, "errors": errors}


# ─────────────────────────── 家属绑定 ───────────────────────────
def family_links(org_id, resident_id=None):
    sql = ("SELECT fl.*, r.name AS resident_name, b.code AS bed_code FROM family_links fl "
           "JOIN residents r ON r.id=fl.resident_id LEFT JOIN beds b ON b.id=r.bed_id "
           "WHERE fl.org_id=?" + (" AND fl.resident_id=?" if resident_id else "") +
           " ORDER BY fl.id")
    params = (org_id, resident_id) if resident_id else (org_id,)
    conn = memory.connect()
    rows = _rows(conn.execute(sql, params))
    conn.close()
    return rows


def invite_family(org_id, resident_id, data, code, expires_at, actor):
    name = _norm(data.get("name"), 30)
    if not name:
        raise ValueError("家属姓名不能为空")
    relation = _norm(data.get("relation"), 20) or "家属"
    with _LOCK:
        with _Tx() as conn:
            row = conn.execute(
                "SELECT bed_id FROM residents WHERE org_id=? AND id=? AND status='in'",
                (org_id, resident_id)).fetchone()
            if not row:
                raise ValueError("没有这位在院老人")
            if not row["bed_id"]:
                raise ValueError("这位老人还没有分床，先分床再邀请家属——家属端要按床位看内容")
            cur = conn.execute(
                "INSERT INTO family_links(org_id, resident_id, name, phone, relation, invite_code,"
                " invite_expires_at, active, created_at) VALUES(?,?,?,?,?,?,?,1,?)",
                (org_id, resident_id, name, _norm(data.get("phone"), 30), relation, code, expires_at, _now()))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "family.invite", name, "为 %s 生成家属邀请" % relation))
            return cur.lastrowid


def family_link(link_id):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM family_links WHERE id=?", (link_id,)).fetchone()
    conn.close()
    return _row(row)


def family_by_invite(code):
    conn = memory.connect()
    row = conn.execute(
        "SELECT fl.*, r.name AS resident_name, r.bed_id, b.code AS bed_code, r.status AS resident_status "
        "FROM family_links fl JOIN residents r ON r.id=fl.resident_id "
        "LEFT JOIN beds b ON b.id=r.bed_id "
        "WHERE fl.invite_code=? AND fl.active=1", (_norm(code, 40),)).fetchone()
    conn.close()
    return _row(row)


def mark_family_joined(link_id):
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE family_links SET joined_at=?, invite_code=NULL WHERE id=?",
                         (_now(), link_id))


def mark_family_viewed(link_id, items, at=None):
    """家属打开了页面：记下时间与她这次看到的条数（不覆盖「已确认」）。"""
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE family_links SET viewed_at=?, viewed_items=? WHERE id=?",
                         (at or _now(), int(items or 0), link_id))


def mark_family_confirmed(link_id, items, at=None):
    """家属点「我看到了」：记确认时间与条数。查看也顺带算一次。"""
    stamp = at or _now()
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE family_links SET confirmed_at=?, confirmed_items=?, "
                         "viewed_at=COALESCE(viewed_at, ?), viewed_items=MAX(COALESCE(viewed_items,0), ?) "
                         "WHERE id=?", (stamp, int(items or 0), stamp, int(items or 0), link_id))


def revoke_family(org_id, link_id, actor):
    row = family_link(link_id)
    if not row or row["org_id"] != org_id:
        raise ValueError("没有这条家属绑定")
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE family_links SET active=0 WHERE id=?", (link_id,))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "family.revoke", row["name"], "解除家属绑定"))


def reissue_invite(org_id, link_id, code, expires_at, actor):
    row = family_link(link_id)
    if not row or row["org_id"] != org_id:
        raise ValueError("没有这条家属绑定")
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE family_links SET invite_code=?, invite_expires_at=?, joined_at=NULL "
                         "WHERE id=?", (code, expires_at, link_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "family.reissue", row["name"], "重新生成邀请码"))


# ─────────────────────── 家属扫码绑定（按老人发码） ───────────────────────
# 与「按家属发邀请」不同：一张码对应一位老人，短时有效、可被几位家属各用一次。
# 绑定仍然落到 family_links 的一行，后续裁剪/回执/解绑完全复用。
def issue_elder_code(org_id, resident_id, code, expires_at, max_uses=1, actor="系统"):
    code = _norm(code, 40)
    if not re.match(r"^[A-Za-z0-9_-]{1,40}$", code):
        raise ValueError("绑定码格式不对")
    max_uses = _int(max_uses, 1, 50, "可用次数")
    with _LOCK:
        with _Tx() as conn:
            row = conn.execute(
                "SELECT bed_id, name FROM residents WHERE org_id=? AND id=? AND status='in'",
                (org_id, resident_id)).fetchone()
            if not row:
                raise ValueError("没有这位在院老人")
            if not row["bed_id"]:
                raise ValueError("这位老人还没有分床，先分床再生成家属绑定码——家属端要按床位看内容")
            # 同一位老人同时只留一张有效码：重新生成时旧码立刻作废。
            conn.execute("UPDATE elder_codes SET active=0 WHERE org_id=? AND resident_id=? AND active=1",
                         (org_id, resident_id))
            cur = conn.execute(
                "INSERT INTO elder_codes(org_id, resident_id, code, expires_at, max_uses, uses,"
                " active, created_at, created_by) VALUES(?,?,?,?,?,0,1,?,?)",
                (org_id, resident_id, code, expires_at, max_uses, _now(), actor))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "family.elder_code", row["name"],
                          "生成家属扫码绑定码（%d 次 / 至 %s）" % (max_uses, expires_at)))
            return cur.lastrowid


def elder_code(code):
    conn = memory.connect()
    row = conn.execute(
        "SELECT ec.*, r.name AS resident_name, r.bed_id, b.code AS bed_code, r.status AS resident_status "
        "FROM elder_codes ec JOIN residents r ON r.id=ec.resident_id "
        "LEFT JOIN beds b ON b.id=r.bed_id "
        "WHERE ec.code=? AND ec.active=1", (_norm(code, 40),)).fetchone()
    conn.close()
    return _row(row)


def elder_code_usable(row):
    """码还能不能用：没过期、没用完、老人仍在院且有床位。"""
    if not row or not row["active"]:
        return False
    if row["resident_status"] != "in" or not row["bed_code"]:
        return False
    try:
        expires = datetime.fromisoformat(row["expires_at"])
        if expires <= datetime.now().astimezone():
            return False
    except (ValueError, TypeError):
        return False
    return int(row["uses"] or 0) < int(row["max_uses"] or 1)


def claim_elder_code(code, data, actor="家属"):
    """家属扫码后填完身份：原子地消耗一次绑定码，并建一条 family_links。

    返回新的 family_links.id；码无效/过期/用完返回 None，姓名为空抛 ValueError。
    事务里重新查一次码，避免「先查到能用、真正写入时已被别人用完」。
    """
    name = _norm(data.get("name"), 30)
    if not name:
        raise ValueError("请填写家属姓名")
    relation = _norm(data.get("relation"), 20) or "家属"
    phone = _norm(data.get("phone"), 30)
    code = _norm(code, 40)
    with _LOCK:
        with _Tx() as conn:
            row = conn.execute(
                "SELECT ec.*, r.name AS resident_name, r.bed_id, b.code AS bed_code, r.status AS resident_status "
                "FROM elder_codes ec JOIN residents r ON r.id=ec.resident_id "
                "LEFT JOIN beds b ON b.id=r.bed_id "
                "WHERE ec.code=? AND ec.active=1", (code,)).fetchone()
            if not elder_code_usable(row):
                return None
            cur = conn.execute(
                "UPDATE elder_codes SET uses=uses+1, "
                "active=CASE WHEN uses+1 >= max_uses THEN 0 ELSE active END "
                "WHERE id=? AND active=1 AND uses < max_uses", (row["id"],))
            if cur.rowcount != 1:
                return None
            now = _now()
            cur = conn.execute(
                "INSERT INTO family_links(org_id, resident_id, name, phone, relation, invite_code,"
                " invite_expires_at, joined_at, active, created_at)"
                " VALUES(?,?,?,?,?,NULL,NULL,?,1,?)",
                (row["org_id"], row["resident_id"], name, phone, relation, now, now))
            link_id = cur.lastrowid
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (now, "家属/%s" % name, "family.claim", row["resident_name"],
                          "扫码绑定：%s（%s）" % (name, relation)))
            return link_id


# ─────────────────────────── 床边设备 ───────────────────────────
def kiosks(org_id):
    sql = ("SELECT k.*, b.code AS bed_code, r.name AS resident_name FROM kiosks k "
           "LEFT JOIN beds b ON b.id=k.bed_id LEFT JOIN residents r ON r.bed_id=k.bed_id AND r.status='in' "
           "WHERE k.org_id=? AND k.active=1 ORDER BY b.code")
    conn = memory.connect()
    rows = _rows(conn.execute(sql, (org_id,)))
    conn.close()
    return rows


def issue_pair_code(org_id, bed_id, code, expires_at, actor):
    _bed(org_id, bed_id)
    with _LOCK:
        with _Tx() as conn:
            existing = conn.execute("SELECT id FROM kiosks WHERE org_id=? AND bed_id=?",
                                    (org_id, bed_id)).fetchone()
            if existing:
                conn.execute("UPDATE kiosks SET pair_code=?, pair_expires_at=?, active=1 WHERE id=?",
                             (code, expires_at, existing["id"]))
                kid = existing["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO kiosks(org_id, bed_id, name, pair_code, pair_expires_at, created_at)"
                    " VALUES(?,?,?,?,?,?)", (org_id, bed_id, "床边设备", code, expires_at, _now()))
                kid = cur.lastrowid
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "kiosk.paircode", "%d 床" % _bed(org_id, bed_id)["code"], "生成配对码"))
            return kid


def kiosk_by_pair_code(code):
    conn = memory.connect()
    row = conn.execute(
        "SELECT k.*, b.code AS bed_code, r.name AS resident_name, r.status AS resident_status "
        "FROM kiosks k JOIN beds b ON b.id=k.bed_id LEFT JOIN residents r ON r.bed_id=k.bed_id AND r.status='in' "
        "WHERE k.pair_code=? AND k.active=1", (_norm(code, 12),)).fetchone()
    conn.close()
    return _row(row)


def mark_kiosk_paired(kiosk_id):
    with _LOCK:
        with _Tx() as conn:
            conn.execute("UPDATE kiosks SET paired_at=?, pair_code=NULL, pair_expires_at=NULL WHERE id=?",
                         (_now(), kiosk_id))


def kiosk(kiosk_id):
    conn = memory.connect()
    row = conn.execute("SELECT * FROM kiosks WHERE id=?", (kiosk_id,)).fetchone()
    conn.close()
    return _row(row)


def remove_kiosk(org_id, kiosk_id, actor):
    with _LOCK:
        with _Tx() as conn:
            if not conn.execute("SELECT 1 FROM kiosks WHERE org_id=? AND id=?",
                                (org_id, kiosk_id)).fetchone():
                raise ValueError("没有这台设备")
            conn.execute("UPDATE kiosks SET active=0 WHERE org_id=? AND id=?", (org_id, kiosk_id))
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, "kiosk.remove", "床边设备", "解除设备绑定"))


# ─────────────────────────── 给领域层的投影 ───────────────────────────
def roster(org_id):
    """领域层要的那份名册：以床位号为业务主键，附上这位老人的档案。"""
    out = []
    for r in residents(org_id):
        if not r.get("bed_code"):
            continue
        out.append({
            "bed": int(r["bed_code"]),
            "residentId": r["id"],
            "name": r["name"],
            "age": r["age"] or "",
            "gender": r.get("gender") or "",
            "tag": r.get("tag") or "",
            "note": r.get("note") or "",
            "visit": r.get("visit_slot") or "周三上午",
            "room": r.get("room") or "",
        })
    return out


def ward_beds(org_id):
    conn = memory.connect()
    n = conn.execute("SELECT COUNT(*) AS n FROM beds WHERE org_id=? AND active=1", (org_id,)).fetchone()["n"]
    conn.close()
    return n


def contacts(org_id):
    """按床位号给出「该通知谁」。一个老人绑多位家属时，通知第一位已加入的。"""
    out = {}
    conn = memory.connect()
    rows = conn.execute(
        "SELECT fl.name, fl.phone, fl.relation, b.code AS bed_code FROM family_links fl "
        "JOIN residents r ON r.id=fl.resident_id JOIN beds b ON b.id=r.bed_id "
        "WHERE fl.org_id=? AND fl.active=1 AND r.status='in' ORDER BY fl.joined_at IS NULL, fl.id",
        (org_id,)).fetchall()
    conn.close()
    for row in rows:
        code = int(row["bed_code"])
        if code not in out:
            out[code] = {"name": row["name"], "phone": row["phone"] or "", "relation": row["relation"] or ""}
    return out


def counts(org_id):
    conn = memory.connect()
    data = {
        "floors": conn.execute("SELECT COUNT(*) AS n FROM floors WHERE org_id=?", (org_id,)).fetchone()["n"],
        "teams": conn.execute("SELECT COUNT(*) AS n FROM teams WHERE org_id=?", (org_id,)).fetchone()["n"],
        "beds": conn.execute("SELECT COUNT(*) AS n FROM beds WHERE org_id=? AND active=1", (org_id,)).fetchone()["n"],
        "staff": conn.execute("SELECT COUNT(*) AS n FROM staff WHERE org_id=? AND active=1", (org_id,)).fetchone()["n"],
        "residents": conn.execute("SELECT COUNT(*) AS n FROM residents WHERE org_id=? AND status='in'",
                                  (org_id,)).fetchone()["n"],
        "families": conn.execute("SELECT COUNT(*) AS n FROM family_links WHERE org_id=? AND active=1",
                                 (org_id,)).fetchone()["n"],
        "kiosks": conn.execute("SELECT COUNT(*) AS n FROM kiosks WHERE org_id=? AND active=1",
                               (org_id,)).fetchone()["n"],
    }
    conn.close()
    return data


def audit(org_id, limit=100):
    conn = memory.connect()
    rows = _rows(conn.execute("SELECT * FROM admin_audit ORDER BY seq DESC LIMIT ?", (int(limit),)))
    conn.close()
    return rows


def record(actor, action, target, detail=""):
    with _LOCK:
        with _Tx() as conn:
            conn.execute("INSERT INTO admin_audit(at, actor, action, target, detail) VALUES(?,?,?,?,?)",
                         (_now(), actor, action, target, detail))


def _count(conn, table, org_id):
    return conn.execute("SELECT COUNT(*) AS n FROM %s WHERE org_id=?" % table, (org_id,)).fetchone()["n"]


def now_plus(seconds):
    return (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat(timespec="seconds")
