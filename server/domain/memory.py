"""
三层记忆的落库层。全标准库，SQLite 单文件。

设计意图（也是演示时的一句话）：
    事实 facts / 事件 events / 待确认 pending 是三层不同的东西，
    审计 audit 是不可改写的旁证。
    四个端不各自存数据，全部从这里读——「一个真相源，多种渲染」。
"""
import json
import os
import sqlite3
import threading

import config

DB_PATH = config.JB_DB or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "memory.db")
_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
  id      TEXT PRIMARY KEY,
  bed     INTEGER NOT NULL,
  text    TEXT,
  dyn     INTEGER DEFAULT 0,
  src     TEXT,
  when_at TEXT,
  badge   TEXT,
  changed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  seq   INTEGER PRIMARY KEY AUTOINCREMENT,
  t     TEXT,
  at    TEXT,
  type  TEXT,
  text  TEXT,
  tag   TEXT,
  bed   INTEGER
);
CREATE TABLE IF NOT EXISTS pending (
  seq    INTEGER PRIMARY KEY AUTOINCREMENT,
  t      TEXT,
  at     TEXT,
  text   TEXT,
  who    TEXT,
  conflict TEXT,
  status TEXT,
  bed    INTEGER
);
CREATE TABLE IF NOT EXISTS audit (
  seq    INTEGER PRIMARY KEY AUTOINCREMENT,
  t      TEXT,
  at     TEXT,
  who    TEXT,
  target TEXT,
  before_v TEXT,
  after_v  TEXT,
  raw    TEXT
);
CREATE TABLE IF NOT EXISTS open_items (
  id        TEXT PRIMARY KEY,
  text      TEXT,
  reason    TEXT,
  shift     TEXT,
  last_t    TEXT,
  last_at   TEXT,
  pin       INTEGER DEFAULT 0,
  closed    INTEGER DEFAULT 0,
  by        TEXT,
  by_id     TEXT,
  kind      TEXT,
  resolution TEXT,
  closed_at TEXT,
  closed_label TEXT
);
CREATE TABLE IF NOT EXISTS meals (
  seq     INTEGER PRIMARY KEY AUTOINCREMENT,
  bed     INTEGER NOT NULL,
  day     TEXT,
  slot    INTEGER,
  at      TEXT,
  at_iso  TEXT,
  by_name TEXT,
  by_id   TEXT,
  eaten   INTEGER,
  ratio   REAL,
  kcal    INTEGER,
  protein INTEGER,
  carb    INTEGER,
  fat     INTEGER,
  items   TEXT,
  tags    TEXT,
  textures TEXT,
  summary TEXT,
  note    TEXT,
  engine  TEXT
);
CREATE INDEX IF NOT EXISTS idx_meals_day ON meals(day, bed);
CREATE TABLE IF NOT EXISTS session (
  id   INTEGER PRIMARY KEY CHECK (id = 1),
  blob TEXT NOT NULL
);
"""


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _json_list(raw):
    """库里存的 JSON 数组读回来。坏数据不该让整个启动失败。"""
    try:
        got = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return got if isinstance(got, list) else []


def _migrate(conn):
    """老库补列。只加不删，跑多少次都安全。"""
    def add(table, columns):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        for name, ddl in columns:
            if name not in cols:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))

    # 只加不删，跑多少次都安全。老库的 at 为空 = 当时还没记完整时刻。
    # by_id 是工号：同名的人在账本上要分得开，重启之后也得还分得开。
    add("open_items", (("kind", "TEXT"), ("resolution", "TEXT"), ("closed_at", "TEXT"),
                       ("last_at", "TEXT"), ("closed_label", "TEXT"), ("by_id", "TEXT")))
    add("audit", (("at", "TEXT"), ("by_id", "TEXT")))
    # bed 这两列以前没存：重启后事件与待核实条目分不清是哪一位。
    # 家属端的时间线靠它裁剪（bed 为空会被当成「全院的」发给每一位家属），
    # 院长端的待核实明细也靠它写床号。
    add("events", (("at", "TEXT"), ("bed", "INTEGER")))
    add("pending", (("at", "TEXT"), ("bed", "INTEGER")))


def init():
    with _LOCK:
        conn = connect()
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
        conn.close()


def clear():
    with _LOCK:
        conn = connect()
        for t in ("facts", "events", "pending", "audit", "open_items", "meals", "session"):
            conn.execute("DELETE FROM " + t)
        conn.commit()
        conn.close()


def save(state):
    """把整个状态写进去。四个记忆层单独成表，其余进 session。"""
    with _LOCK:
        conn = connect()
        conn.execute("DELETE FROM facts")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM pending")
        conn.execute("DELETE FROM audit")
        conn.execute("DELETE FROM open_items")
        conn.execute("DELETE FROM meals")
        conn.executemany(
            "INSERT INTO facts(id,bed,text,dyn,src,when_at,badge,changed) VALUES(?,?,?,?,?,?,?,?)",
            [(f["id"], f["bed"], f.get("text"), 1 if f.get("dyn") else 0,
              f.get("src"), f.get("when"), f.get("badge"), 1 if f.get("changed") else 0)
             for f in state["facts"]],
        )
        conn.executemany(
            "INSERT INTO events(t,at,type,text,tag,bed) VALUES(?,?,?,?,?,?)",
            [(e.get("t"), e.get("at"), e.get("type"), e.get("text"), e.get("tag"), e.get("bed"))
             for e in state["events"]],
        )
        conn.executemany(
            "INSERT INTO pending(t,at,text,who,conflict,status,bed) VALUES(?,?,?,?,?,?,?)",
            [(p.get("t"), p.get("at"), p.get("text"), p.get("who"), p.get("conflict"),
              p.get("status"), p.get("bed"))
             for p in state["pending"]],
        )
        conn.executemany(
            "INSERT INTO audit(t,at,who,by_id,target,before_v,after_v,raw) VALUES(?,?,?,?,?,?,?,?)",
            [(a.get("t"), a.get("at"), a.get("who"), a.get("by_id"), a.get("target"),
              a.get("before"), a.get("after"), a.get("raw")) for a in state["audit"]],
        )
        conn.executemany(
            "INSERT INTO open_items(id,text,reason,shift,last_t,last_at,pin,closed,by,by_id,kind,"
            "resolution,closed_at,closed_label) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(o["id"], o.get("text"), o.get("reason"), o.get("shift"), o.get("last"), o.get("lastAt"),
              1 if o.get("pin") else 0, 1 if o.get("closed") else 0, o.get("by"),
              o.get("by_id"), o.get("kind"), o.get("resolution"), o.get("closed_at"), o.get("closedLabel"))
             for o in state["open"]],
        )
        # 进食记录单独成表：要按天、按人求和，塞进 events 的文本里就再也查不出来了。
        conn.executemany(
            "INSERT INTO meals(bed,day,slot,at,at_iso,by_name,by_id,eaten,ratio,kcal,protein,"
            "carb,fat,items,tags,textures,summary,note,engine) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(m.get("bed"), m.get("day"), m.get("slot"), m.get("at"), m.get("atISO"),
              m.get("by"), m.get("byId"), m.get("eaten"), m.get("ratio"), m.get("kcal"),
              m.get("protein"), m.get("carb"), m.get("fat"),
              json.dumps(m.get("items") or [], ensure_ascii=False),
              json.dumps(m.get("tags") or [], ensure_ascii=False),
              json.dumps(m.get("textures") or [], ensure_ascii=False),
              m.get("summary"), m.get("note"), m.get("engine"))
             for m in (state.get("meals") or [])],
        )
        # nurse / handover 是「当前在交的那位」「当前这张交接单」的别名，
        # 真身分别在 sessions / handovers 里。存两遍就会漂移，所以只存真身。
        blob = json.dumps({k: v for k, v in state.items()
                           if k not in ("facts", "events", "pending", "audit", "open",
                                        "meals", "nurse", "handover")},
                          ensure_ascii=False)
        conn.execute("INSERT OR REPLACE INTO session(id, blob) VALUES(1, ?)", (blob,))
        conn.commit()
        conn.close()


def load():
    """启动时把状态读回来。没有就返回 None。"""
    with _LOCK:
        conn = connect()
        row = conn.execute("SELECT blob FROM session WHERE id=1").fetchone()
        if not row:
            conn.close()
            return None
        state = json.loads(row["blob"])
        state["facts"] = [
            {"id": r["id"], "bed": r["bed"], "text": r["text"], "dyn": bool(r["dyn"]),
             "src": r["src"], "when": r["when_at"], "badge": r["badge"], "changed": bool(r["changed"])}
            for r in conn.execute("SELECT * FROM facts ORDER BY rowid")]
        state["events"] = [
            {"t": r["t"], "at": r["at"], "type": r["type"], "text": r["text"], "tag": r["tag"],
             "bed": r["bed"]}
            for r in conn.execute("SELECT * FROM events ORDER BY seq")]
        state["pending"] = [
            {"t": r["t"], "at": r["at"], "text": r["text"], "who": r["who"],
             "conflict": r["conflict"], "status": r["status"], "bed": r["bed"]}
            for r in conn.execute("SELECT * FROM pending ORDER BY seq")]
        state["audit"] = [
            {"t": r["t"], "at": r["at"], "who": r["who"], "by_id": r["by_id"], "target": r["target"],
             "before": r["before_v"], "after": r["after_v"], "raw": r["raw"]}
            for r in conn.execute("SELECT * FROM audit ORDER BY seq")]
        state["open"] = [
            {"id": r["id"], "text": r["text"], "reason": r["reason"], "shift": r["shift"],
             "last": r["last_t"], "lastAt": r["last_at"], "pin": bool(r["pin"]),
             "closed": bool(r["closed"]), "by": r["by"], "by_id": r["by_id"], "kind": r["kind"],
             "resolution": r["resolution"], "closed_at": r["closed_at"],
             "closedLabel": r["closed_label"]}
            for r in conn.execute("SELECT * FROM open_items ORDER BY rowid")]
        state["meals"] = [
            {"bed": r["bed"], "day": r["day"], "slot": r["slot"], "at": r["at"],
             "atISO": r["at_iso"], "by": r["by_name"], "byId": r["by_id"],
             "eaten": r["eaten"], "eatenLabel": ("全部", "大半", "少量", "没吃")[r["eaten"]]
             if r["eaten"] is not None and 0 <= r["eaten"] < 4 else "",
             "ratio": r["ratio"], "kcal": r["kcal"], "protein": r["protein"],
             "carb": r["carb"], "fat": r["fat"],
             "items": _json_list(r["items"]), "tags": _json_list(r["tags"]),
             "textures": _json_list(r["textures"]),
             "summary": r["summary"], "note": r["note"], "engine": r["engine"]}
            for r in conn.execute("SELECT * FROM meals ORDER BY seq")]
        conn.close()
        return state
