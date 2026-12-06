"""领域共享底座：全局 STATE、时间、落盘、名册投影、通知与三层记忆的写入原语。

这个模块不含任何「一个动作」的业务流程，只提供被其他模块调用的原语：

    STATE / LOCK          进程内唯一状态；SQLite 只是它的落盘（memory.py）
    clock_dt / stamp ...  时间的唯一来源（真实时钟，没有演示模式）
    boot / reset / fresh  启动、清空、空机构初始化
    add_event / fact / add_audit / ensure_visit_fact   写三层记忆与审计
    notify / notify_for / handover_items               通知与家属回执的取数
    residents / resident_label / bed_num               名册投影（领域层不存人名）
"""
import datetime
import re
import threading
import time

import config
import content
from . import clock

from . import engine
from . import memory
from . import agent



DAY = {"一": "周一", "二": "周二", "三": "周三", "四": "周四", "五": "周五", "六": "周六", "日": "周日", "天": "周日"}
PERIOD = re.compile(r"(上午|下午|晚上)$")

# 时间的唯一入口是 domain/clock.py。这里只保留「当前时刻是多少」。
def clock_dt():
    """当前业务时刻。读持久化的那一个，读不出来才取系统时间。"""
    return clock.parse(STATE.get("clock")) or clock.now()


def tick():
    """当前业务时刻，并把它落库。跨零点、跨班次、重启都不需要额外处理。"""
    dt = clock.now()
    STATE["clock"] = clock.iso(dt)
    return dt


def stamp():
    """显示用的 HH:MM。写日志、写事件时人类要看的就是这个。"""
    return clock.hhmm(tick())


def stamp_iso():
    return clock.iso(tick())


def date_full():
    return clock.date_full(clock_dt())


def shift_info():
    return clock.shift_of(clock_dt())


def next_shift_info():
    return clock.next_shift_of(clock_dt())


# ─────────────────── 日期：一天从哪一刻算起 ───────────────────
WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def day_key():
    """这一天的键：ISO 日期，按班次算。

    凌晨 1 点还属于前一天的夜班，所以「今天」取班次开始那天，不取挂钟日期——
    否则夜班记的账会在零点那一刻被切成两天。
    """
    return clock.shift_of(clock_dt())["startsAt"][:10]


def parse_day(raw, today=None):
    """把一句「哪一天」翻成 ISO 日期；认不出来返回 None。

    纯规则，不走模型。它只做一件事：听懂你要哪一天，然后把那天的账打开。
    它不回答问题、不总结、不比较——所以它说不出记录里没有的东西。
    认不出来就说没听明白，绝不猜成「最近一天」。
    """
    text = "".join(chr(ord(c) - 0xFEE0) if "０" <= c <= "９" else c for c in str(raw or "")).strip()
    text = text.replace("／", "/").replace("－", "-").replace("　", " ")
    if not text:
        return None
    base = datetime.date.fromisoformat(today or day_key())

    def move(n):
        return (base + datetime.timedelta(days=n)).isoformat()

    if re.search("今天|当天", text):
        return base.isoformat()
    if re.search("昨天|昨日", text):
        return move(-1)
    if re.search("前天", text):
        return move(-2)

    m = re.search(r"(上上|上)?\s*(?:周|星期|礼拜)([一二三四五六日天])", text)
    if m:
        diff = WEEKDAY[m.group(2)] - base.weekday()
        if diff > 0:
            diff -= 7                      # 只落在已经过去的那个，绝不指向未来
        if m.group(1) == "上":
            diff -= 7
        elif m.group(1) == "上上":
            diff -= 14
        return move(diff)

    m = re.search(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text)
    if m:
        return "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))

    m = re.search(r"(\d{1,2})\s*[月/-]\s*(\d{1,2})", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return "%04d-%02d-%02d" % (base.year, month, day)
    return None


STATE = {}


# ─────────────────── 家属通知：只在「她该知道」的时候发 ───────────────────
# 通知不是事件日志的转发。家属一天看一次，被她收到的东西必须能回答
# 「我妈今天怎么样」「我该做什么」。所以只在这几件事上发：
#   交接单生成、与档案冲突的自述（要她确认）、探视时间被改、护士处理了呼叫/用药。
def notify(kind, bed, title, body):
    """「该通知她」的唯一入口。

    做两件事：给 App 的实时通道留一条（/api/notify），给发件箱留一条
    （短信/服务号等外部通道由 outbox.py 投递）。发送是异步的——一次交班
    不该等短信网关。
    """
    if not bed:
        return
    seq = int(STATE.get("notifySeq") or 0) + 1
    STATE["notifySeq"] = seq
    STATE.setdefault("notify", []).append({
        "id": seq, "bed": bed, "kind": kind, "title": title, "body": body,
        "at": stamp(), "atISO": stamp_iso(),
    })

    contact = (STATE.get("contacts") or {}).get(bed) or {}
    who = ("%s %s" % (contact.get("name", ""), contact.get("phone", ""))).strip() or "家属"
    out_id = int(STATE.get("outboxSeq") or 0) + 1
    STATE["outboxSeq"] = out_id
    STATE.setdefault("outbox", []).append({
        "id": out_id, "bed": bed, "kind": kind, "title": title, "body": body,
        "to": who, "channel": config.OUTBOX_CHANNEL,
        "status": "queued", "attempts": 0, "error": None,
        "at": stamp(), "atISO": stamp_iso(), "sentAt": None, "sentLabel": None,
    })


def notify_test(to="运维", title="测试通知",
                 body="这是一条测试：家属端能看到它，说明发件箱到外部通道是通的。"):
    """发一条测试通知。不走 notify()，因为它按床位过滤，测试没有床位。"""
    out_id = int(STATE.get("outboxSeq") or 0) + 1
    STATE["outboxSeq"] = out_id
    row = {
        "id": out_id, "bed": None, "kind": "test", "title": title, "body": body,
        "to": to, "channel": config.OUTBOX_CHANNEL,
        "status": "queued", "attempts": 0, "error": None,
        "at": stamp(), "atISO": stamp_iso(), "sentAt": None, "sentLabel": None,
    }
    STATE.setdefault("outbox", []).append(row)
    return dict(row)


def handover_items(bed):
    """这位老人当前交接单上有几条（家属回执按这个数记）。"""
    h = handover_for(bed)
    return len(h.get("items3") or []) if h else 0


def family_confirm(bed, who_name, items):
    """家属点了「我看到了」。只记回执，不改任何内容。"""
    add_event("家属回执", "%s 的家属已确认看到交接（%d 条）" % (resident_label(bed), items),
              "回执", bed=bed)
    add_audit(who_name, "%s 交接回执" % resident_label(bed), "",
              "已确认看到 %d 条" % items, "")


def notify_for(bed, after=0):
    """这台设备该收到的通知。游标之后、属于这一位的，才算。"""
    return [n for n in (STATE.get("notify") or [])
            if n.get("bed") == bed and int(n.get("id") or 0) > after]


# ─────────────────── 变更通知：四个端共用的「有变化了」 ───────────────────
# 客户端不发 WebSocket，也不轮询全量状态：它们带着自己看到的版本号来问
# /api/wait?rev=N，服务端把请求挂住，直到真的有变化才回答。一次改动的成本
# 是一个条件变量唤醒，不是每台设备每秒一次全量拉取。
# 状态写锁。HTTP 请求和通知投递线程共用它——两把锁等于两个真相。
LOCK = threading.RLock()

_REV = {"n": 0}
_COND = threading.Condition()


def bump_rev():
    with _COND:
        _REV["n"] += 1
        _COND.notify_all()


def current_rev():
    return _REV["n"]


def wait_for_change(since, timeout=20.0):
    """挂到有变化或超时。返回当前版本号——超时返回原值，客户端据此继续等。"""
    deadline = time.monotonic() + timeout
    with _COND:
        while _REV["n"] == since:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            _COND.wait(min(left, 1.0))
        return _REV["n"]


# ─────────────────── 在交的人：一位一张四格，不是全局一组 ───────────────────
def _bed_key(bed):
    return "unbound" if bed is None else str(bed)


def _blank_session(bed=None):
    return {"bedKey": _bed_key(bed),
            "step": 0, "dialog": [],
            "slots": {"bed": None, "anomaly": [], "done": None, "todo": None},
            "tag": None, "gate": False, "side": [], "skipped": False, "sheet": False,
            "draft": False, "by": None, "byId": None,
            "just_filled": [], "engine": None, "suggestion": None,
            "trace": [], "ask": None, "askWhy": None, "multi": []}


def session_for(bed, create=False):
    """按床取在交的会话。一句话一个人，六个老人就是六张四格。"""
    key = _bed_key(bed)
    got = STATE["sessions"].get(key)
    if got is None and create:
        got = _blank_session(bed)
        STATE["sessions"][key] = got
    return got


def activate(bed):
    """切到某一位。切换的是「当前交谈对象」，不是权限。"""
    s = session_for(bed, create=True)
    if bed is not None and not s["slots"].get("bed"):
        s["slots"]["bed"] = resident_label(bed)
    STATE["activeBed"] = s["bedKey"]
    STATE["nurse"] = s
    h = STATE["handovers"].get(s["bedKey"])
    if s.get("sheet") and not _is_today(h):
        # 这一位手上那张单是昨天的。新的一天从「重新交班」开始——否则今天说的话
        # 会续写进旧单：时间戳停在昨天，院长端又按今天筛，两个端从此对不上。
        fresh = _blank_session(bed)
        fresh["by"], fresh["byId"] = s.get("by"), s.get("byId")
        STATE["sessions"][s["bedKey"]] = fresh
        s = fresh
        STATE["nurse"] = s
    # 旧单不挂到「当前这张」上：不然今天的编辑会写进两天前那张单
    STATE["handover"] = h if _is_today(h) else None
    return s


def cur():
    """当前正在交的那位。UI 的四格、追问、交接单都跟着它走。"""
    return STATE["nurse"]


def active_bed():
    s = cur()
    return bed_num((s.get("slots") or {}).get("bed"))


def _sheet_day(rec):
    """这张单算哪一天：生成时记的班次日优先，老数据退回 atISO 反推。"""
    key = rec.get("dateKey")
    if key:
        return str(key)[:10]
    dt = clock.parse(rec.get("atISO"))
    return clock.shift_of(dt)["startsAt"][:10] if dt else None


def _is_today(rec):
    """这条记录是不是「今天这个班次日」的。看班次，不看钟点。"""
    return bool(rec) and _sheet_day(rec) == day_key()


def today_handovers():
    return {k: h for k, h in STATE["handovers"].items() if _is_today(h)}


def today_confirmed():
    conf = STATE.get("confirmed") or {}
    return conf if _is_today(conf) else {}


def handover_for(bed):
    h = STATE["handovers"].get(_bed_key(bed))
    return h if _is_today(h) else None


# ── 今天这一班的范围 ────────────────────────────────────────────
# handovers 按床位做 key，跨天不会自动换单。以前没人拦：今天说的话会追加到
# 两天前那张单上（atISO 也停在两天前），而院长端只按今天筛，于是院长端说 5 条、
# 护理端说 6 条，一张单两个数。旧单不删，只是不再算进今天——今天第一次开口，
# 床位上的旧单会被新单顶掉，归档留给 archive。
#
# 「今天」一律按班次日算，不按挂钟日：01:30 交出来的单属于前一天夜班（这是
# clock.shift_of 的规矩，也是 day_key() 的口径）。按挂钟日算会出现两种错：
# 夜里 0 点一过，前一晚交的单突然「不是今天的」从看板消失；往期里正在长的那
# 一份反倒被当成旧口径藏起来。所以这里只认 `dateKey`（生成时记下的班次日），
# 老数据没有这个字段时用 atISO 反推。


def pending_beds():
    """本班还没交班的人，按床位排序。draft（别的话里提到过）排前面。"""
    out = []
    active = STATE.get("activeBed")
    for bed in [r["bed"] for r in residents()]:
        key = str(bed)
        if _is_today(STATE["handovers"].get(key)):
            continue
        session = STATE["sessions"].get(key)
        # 正在交的这位不算「待交」——他就在你面前
        if key == active and session and not session.get("draft"):
            continue
        out.append({"bed": bed, "name": resident_name(bed), "draft": bool(session and session.get("draft")),
                    "started": bool(session)})
    out.sort(key=lambda x: (not x["draft"], x["bed"]))
    return out


def _rebind():
    """把两个别名指回真身。memory.save 不存别名，重启后必须重新绑。"""
    if not isinstance(STATE.get("sessions"), dict) or not STATE["sessions"]:
        STATE["sessions"] = {"unbound": _blank_session(None)}
        STATE["activeBed"] = "unbound"
    for key, s in STATE["sessions"].items():
        s.setdefault("bedKey", key)
        s.setdefault("draft", False)
        s.setdefault("multi", [])
        s.setdefault("by", None)
        s.setdefault("byId", None)
    STATE.setdefault("handovers", {})
    # 迁移要看全部单子：旧单也要补 byId，不然它下台（换个日期）时字段缺一半
    for h in STATE["handovers"].values():
        h.setdefault("byId", None)
    if isinstance(STATE.get("confirmed"), dict):
        STATE["confirmed"].setdefault("byId", None)
    key = STATE.get("activeBed")
    if key not in STATE["sessions"]:
        key = "unbound" if "unbound" in STATE["sessions"] else next(iter(STATE["sessions"]))
        STATE["activeBed"] = key
    session = STATE["sessions"][key]
    if str(key).isdigit() and not session["slots"].get("bed"):
        session["slots"]["bed"] = resident_label(int(key))
    STATE["nurse"] = session
    STATE["handover"] = STATE["handovers"].get(key)


def _migrate_shape():
    """老结构（一个 nurse + 一张 handover）原地升级成按床的集合。

    fresh() 会先塞一个空的 unbound 会话，所以判据不能是「sessions 为空」，
    而是「有没有真正开过话头的会话」。
    """
    legacy_nurse = STATE.pop("nurse", None)
    legacy_handover = STATE.pop("handover", None)
    sessions = STATE.get("sessions") or {}
    real = [k for k, s in sessions.items()
            if k != "unbound" or (s.get("slots") or {}).get("bed") or s.get("dialog")]
    if legacy_nurse and not real:
        bed = bed_num((legacy_nurse.get("slots") or {}).get("bed"))
        session = legacy_nurse
        session.setdefault("bedKey", _bed_key(bed))
        session.setdefault("draft", False)
        session.setdefault("by", None)
        session.setdefault("multi", [])
        sessions = {session["bedKey"]: session}
        STATE["activeBed"] = session["bedKey"]
        STATE["handovers"] = {}
        if legacy_handover:
            STATE["handovers"][session["bedKey"]] = legacy_handover
        if session.get("confirmed") and not STATE.get("confirmed"):
            STATE["confirmed"] = {"at": session.get("confirmed"),
                                  "atISO": session.get("confirmedAt"),
                                  "by": session.get("confirmedBy"),
                                  "seenItems": session.get("seenItems"),
                                  "seenBeds": [bed] if bed else []}
    elif not sessions:
        sessions = {"unbound": _blank_session(None)}
    STATE["sessions"] = sessions
    STATE.setdefault("handovers", {})


# ─────────────────── 按床 / 按人的视图状态（不是全局一份） ───────────────────
# 上一版这里是一个 STATE["elder"] / STATE["family"] / STATE["relief"]：
# 一个部署只能有一位老人、一位家属、一位替班在说话。真到两个家属同时
# 看两位老人，就会互相盖掉。现在按床位、按员工分开存。

def _key(x):
    return "unbound" if x is None else str(x)


def elder_state(bed):
    return STATE["elders"].setdefault(_key(bed), {"asks": 0, "say": "", "music": False,
                                                  "ptr": 0, "idle_sec": 0})


def family_state(bed):
    return STATE["families"].setdefault(_key(bed), {"open": False, "readback": "", "prev_visit": None})


def relief_state(key):
    return STATE["reliefs"].setdefault(_key(key), {"chat": [], "opened": False})


def visit_of(bed):
    return (STATE.get("visits") or {}).get(_key(bed)) or "周三上午"


def set_visit(bed, value):
    STATE.setdefault("visits", {})[_key(bed)] = value


def visit_changed(bed):
    return bool((STATE.get("visitChanged") or {}).get(_key(bed)))


def mark_visit_changed(bed):
    STATE.setdefault("visitChanged", {})[_key(bed)] = True


def contact_of(bed):
    return (STATE.get("contacts") or {}).get(bed) or {}


# ─────────────────────────── 初始状态 ───────────────────────────
def fresh(roster=None, ward_beds=None):
    """空机构也能启动：名册为空，页面显示「还没有老人档案」。"""
    roster = [dict(r) for r in (roster or [])]
    return {
        "clock": clock.iso(clock.now()),
        "residents": roster,
        "wardBeds": int(ward_beds if ward_beds is not None else len(roster)),
        "visits": {_key(r["bed"]): (r.get("visit") or "周三上午") for r in roster},
        "visitChanged": {},
        "contacts": {},
        # 在交的会话按床存放；"unbound" 表示「还没听出是哪一位」
        "sessions": {"unbound": _blank_session(None)},
        "handovers": {},
        "confirmed": None,
        "activeBed": "unbound",
        "nurse": None,          # 别名：指向 STATE["sessions"][activeBed]
        "handover": None,       # 别名：指向 STATE["handovers"][activeBed]
        "elders": {},
        "reliefs": {},
        "families": {},
        "facts": [],
        "events": [],
        "pending": [],
        "open": [],
        "audit": [],
        # 按日期存档的账。键是 ISO 日期，值是「那一天原样长什么样」。
        # 当天每次动作都会重写；换天之后旧的那天不再被碰，等于自动冻结。
        "archive": {},
        "notify": [],
        "notifySeq": 0,
        "closeSeq": 0,
        "outbox": [],
        "outboxSeq": 0,
    }


def sync_roster(roster=None, ward_beds=None, contacts=None, remember=False):
    """用机构数据刷新名册。已生成的交接单、事件、审计原样保留。

    名册是机构那边维护的，领域层只读一份投影；这里不替任何人补数据——
    没有档案的床位就是空的，页面自己说「还没有老人档案」。

    remember=True 时记成「基线」，`reset()` 回到这份基线。启动与机构改名册
    走这条路；测试里临时替换名册只影响当前断言，不会污染后面的用例。
    """
    roster = [dict(r) for r in (roster or [])]
    STATE["residents"] = roster
    if ward_beds is not None:
        STATE["wardBeds"] = int(ward_beds)
    if contacts is not None:
        STATE["contacts"] = contacts
    STATE.setdefault("visits", {})
    for r in roster:
        STATE["visits"].setdefault(_key(r["bed"]), r.get("visit") or "周三上午")
        # 档案里的长期注意点进事实层；去重，否则每重启一次就多一条
        note = (r.get("note") or "").strip()
        if note and not any(f["bed"] == r["bed"] and f.get("text") == note for f in STATE["facts"]):
            STATE["facts"].append({"id": "note%d" % r["bed"], "bed": r["bed"], "text": note,
                                   "dyn": False, "src": "档案", "when": "长期",
                                   "badge": "", "changed": False})
    if remember:
        STATE["_base"] = {"residents": [dict(r) for r in roster],
                          "wardBeds": STATE.get("wardBeds"),
                          "contacts": dict(STATE.get("contacts") or {})}
    return STATE["residents"]


def reset():
    """清空本班的运行状态，回到启动时那份名册（它不是运行时产物）。"""
    base = STATE.get("_base") or {}
    roster = list(base.get("residents") or STATE.get("residents") or [])
    ward = base.get("wardBeds", STATE.get("wardBeds"))
    contacts = dict(base.get("contacts") or STATE.get("contacts") or {})
    memory.clear()
    STATE.clear()
    STATE.update(fresh(roster, ward))
    STATE["contacts"] = contacts
    # 基线必须跟着重置留下来，否则下一次 reset 只能拿「当前名册」当基线
    STATE["_base"] = {"residents": [dict(r) for r in roster],
                      "wardBeds": ward, "contacts": dict(contacts)}
    _rebind()
    memory.save(STATE)
    bump_rev()


def boot(roster=None, ward_beds=None, contacts=None):
    memory.init()
    loaded = memory.load()
    STATE.clear()
    STATE.update(fresh(roster, ward_beds))
    if loaded:
        STATE.update(loaded)
        if not clock.parse(STATE.get("clock")):
            STATE["clock"] = clock.iso(clock.now())
        for o in STATE["open"]:
            o.setdefault("kind", "task")
            o.setdefault("resolution", None)
            o.setdefault("closed_at", None)
        _migrate_shape()
        for name in ("notify", "outbox"):
            STATE.setdefault(name, [])
        for name in ("elders", "reliefs", "families", "visits", "visitChanged"):
            STATE.setdefault(name, {})
        STATE.setdefault("archive", {})
        STATE.setdefault("notifySeq", 0)
        STATE.setdefault("outboxSeq", 0)
    _rebind()
    sync_roster(roster, ward_beds, contacts, remember=True)
    STATE["nurse"]["just_filled"] = []
    memory.save(STATE)
    bump_rev()


def add_event(etype, text, tag=None, bed=None):
    dt = tick()
    STATE["events"].append({"t": clock.hhmm(dt), "at": clock.iso(dt),
                            "type": etype, "bed": bed, "text": text, "tag": tag})


# ─────────────────── 身份：名字给人看，工号给机器认 ───────────────────
def person(who):
    """把「谁」统一成 (姓名, 工号)。

    who 可能是身份 dict（登录态：{"id", "role", "name", "staffNo", ...}），也可能只是
    一个姓名（测试、老接口、payload 里显式给的 by）。姓名会重——一层楼两个
    「李秀莲」不稀奇——所以记录里同时落 by 和 by_id：名字给人看，工号给
    机器认。只有名字时工号留空，不拿姓名去猜一个工号出来。

    工号优先取 staffNo；没填工号时，字符串 id 仍照用（测试和老 token 走这条），
    但数据库自增的数字 id 不当工号——它只是本系统的行号，写进账本就成了
    「李秀莲 2」这种没人认得的编号。
    """
    if isinstance(who, dict):
        name = (who.get("name") or "").strip()
        pid = (who.get("staffNo") or "").strip()
        if not pid:
            raw = who.get("id")
            pid = "" if isinstance(raw, int) else str(raw or "").strip()
        return name, pid
    return (who or "").strip(), ""


def same_person(m, rec_name, rec_id):
    """这条记录是不是这个人做的：两边都有工号就比工号，否则才比姓名。

    m 是排班表/名册里的一条（带 id、name），rec_* 是记录里落的署名。
    只有姓名、没有工号的老记录走姓名比较——这是兼容路径，不是主路径。
    """
    m_id = m.get("id") if isinstance(m, dict) else m
    m_name = (m.get("name") if isinstance(m, dict) else "") or ""
    if m_id and rec_id:
        return m_id == rec_id
    return bool(m_name) and m_name == rec_name


def add_audit(who, target, before, after, raw, by_id=""):
    dt = tick()
    STATE["audit"].append({"t": clock.hhmm(dt), "at": clock.iso(dt), "who": who, "by_id": by_id,
                           "target": target, "before": before, "after": after, "raw": raw})


def fact(fid, bed=None):
    for f in STATE["facts"]:
        if f["id"] == fid and (bed is None or f["bed"] == bed):
            return f
    return None


def _visit_fid(bed):
    return "visit-%d" % bed


def ensure_visit_fact(bed):
    # 探视事实是「每位老人一条」，主键必须带床位号。
    # 上一版所有床都用 id="visit"，第二位老人改探视就会撞 facts 主键。
    fid = _visit_fid(bed)
    f = fact(fid, bed)
    if not f:
        legacy = fact("visit", bed)      # 兼容老库
        if legacy:
            legacy["id"] = fid
            f = legacy
    if not f:
        f = {"id": fid, "bed": bed, "text": None, "dyn": True, "src": "家属",
             "when": "长期", "badge": "已确认", "changed": False}
        STATE["facts"].append(f)
    return f


# ───────────────────── 小工具：条目、床号、日期 ─────────────────────
def _it(x):
    """交接单条目统一成对象。兼容老库里直接存字符串的样子。"""
    if isinstance(x, str):
        return {"t": x, "k": "anomaly", "src": "nurse"}
    if not isinstance(x, dict):
        return {"t": str(x), "k": "note", "src": "nurse"}
    return {"t": x.get("t", ""), "k": x.get("k") or ("advice" if x.get("sys") else "anomaly"),
            "src": x.get("src") or ("system" if x.get("sys") else "nurse")}


def item_text(x):
    return _it(x)["t"]


def bed_num(label):
    m = re.search(r"(\d+)\s*床", str(label or ""))
    return int(m.group(1)) if m else None


def residents():
    """本班名册。装在 STATE 里，所以换一家机构只是换一份种子。"""
    return STATE.get("residents") or []


def resident_name(bed):
    for r in residents():
        if r["bed"] == bed:
            return r["name"]
    return None


def resident_label(bed):
    # 没听出床号时不能拿 None 去格式化：那会在「追问的回答」这一步抛 500，
    # 护理员看到的是「服务器内部错误」，而她的原话其实已经被记下了一半。
    if bed is None:
        return "未指定床位"
    nm = resident_name(bed)
    return ("%d 床 · %s" % (bed, nm)) if nm else ("%d 床" % bed)


def _beds_in(text):
    return engine._beds(text or "")


def _session_bed(key, s):
    b = bed_num((s.get("slots") or {}).get("bed"))
    if b is None and str(key).isdigit():
        b = int(key)
    return b


def _discussed_beds():
    """这一班到底提到了哪些人：每一个开过话头的人，不是只有当前这位。"""
    beds = set()
    for key, s in STATE.get("sessions", {}).items():
        b = _session_bed(key, s)
        if b:
            beds.add(b)
        for note in s.get("side") or []:
            bb = bed_num(note)
            if bb:
                beds.add(bb)
    return beds


def changed_beds():
    """真正有变化的人。院长端的「有变化」从这里来，不再等于「交接单生成了没有」。"""
    beds = set()
    for key, s in STATE.get("sessions", {}).items():
        b = _session_bed(key, s)
        if not b:
            continue
        if (s.get("slots") or {}).get("anomaly") or s.get("draft"):
            beds.add(b)
    return beds


def care_events(bed=None):
    """bed 给了就只返回这一位的记录。家属端不带全院的流水。"""
    out = [e for e in STATE["events"] if e.get("type") == "护理记录"]
    if bed is None:
        return out
    return [e for e in out if e.get("bed") in (None, bed)]


def care_kind(e):
    tag = e.get("tag") or ""
    return tag.split(":", 1)[1] if tag.startswith("care:") else "act"


def _sheet_count(h):
    """一张交接单上今天说了几条（只数口述条目，长期事实不算）。"""
    return len(h.get("items3") or [])


# ─────────────────── 按天的记录：日历点进去看什么 ───────────────────
def day_key_of(at):
    """事件时间戳 → 日期。老数据没有 at 时返回空串。"""
    return (at or "")[:10]


def day_records(day):
    """某一天、这一层楼每个人的记录。只读。

    返回 {bed: [记录…]}，记录里带时间、类型、原话、谁说的。
    护理权限 = 本班名册：这里只按名册收，不越层。
    """
    day = (day or "").strip()[:10]
    if not day:
        return {}
    names = {r.get("bed"): r.get("name") or "" for r in residents()}
    out = {}
    who_of = {}
    for a in STATE.get("audit") or []:
        target = a.get("target") or ""
        after = (a.get("after") or "").strip()
        m = re.match(r"护理记录 · (\d+) 床", target)
        if m and after:
            who_of[(int(m.group(1)), after)] = a.get("who") or a.get("actor") or ""
    for e in STATE.get("events") or []:
        if day_key_of(e.get("at")) != day:
            continue
        bed = e.get("bed")
        if bed not in names:
            continue
        text = (e.get("text") or "").strip()
        if not text:
            continue
        kind = e.get("type") or ""
        tag = e.get("tag") or ""
        label = kind
        if kind == "护理记录":
            k = tag.split(":", 1)[1] if ":" in tag else ""
            label = {"meal": "吃饭", "vital": "体征", "rest": "休息",
                     "act": "活动", "talk": "说话", "observe": "观察"}.get(k, "护理记录")
        out.setdefault(bed, []).append({
            "at": e.get("t") or "",
            "type": kind,
            "kind": label,
            "text": text,
            "who": who_of.get((bed, text), ""),
            "tag": tag.split(":", 1)[1] if ":" in tag else "",
        })
    for rows in out.values():
        rows.sort(key=lambda r: r.get("at") or "")
    return out


def calendar_counts(month):
    """一个月里哪几天有记录：{「2026-12-05」: 12}。前端日历上点小圆点用。"""
    month = (month or "").strip()[:7]
    if len(month) != 7:
        return {}
    out = {}
    for e in STATE.get("events") or []:
        if (e.get("at") or "")[:7] != month:
            continue
        if not e.get("bed"):
            continue
        key = (e.get("at") or "")[:10]
        out[key] = out.get(key, 0) + 1
    return out
