"""
领域状态机。跟 HTTP 无关，只回答两件事：
    这个角色现在应该看到什么（view_for）
    他做了这件事之后世界变成什么样（apply）

设计原则（本次修订）：
1. 视图层不许替用户说话。四端看到的一切，要么来自 STATE，要么明确写「还没有记录」。
2. 九防命中必须落成未闭合事项，否则「识别风险」等于没发生。
3. 交接确认由接班的人做，记录「谁、几点、看到几条」。
4. 一次口述只处理一个主体，但**不丢**其他主体：进侧栏，并显式告诉护理员。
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
from . import handover_ai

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


# ───────────────────── 某一天的账：日历点进去看的那一页 ─────────────────────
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
    if not len(month) == 7:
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


def family_today(bed=3):
    """家属端「今天怎么样」：从今天的护理记录里拼，不写字板文案。"""
    ev = care_events(bed)
    if not ev:
        return None
    groups = {}
    for e in ev:
        groups.setdefault(care_kind(e), []).append(e["text"])
    labels = [("meal", "吃饭"), ("vital", "体征"), ("rest", "休息"), ("act", "活动"), ("talk", "说话")]
    parts = []
    for k, lab in labels:
        if groups.get(k):
            parts.append("%s：%s" % (lab, "；".join(groups[k])))
    return "。".join(parts) + "。" if parts else None


# ───────────────────── 探视时间：唯一入口，防降级 ─────────────────────
def parse_visit(text):
    d = re.search(r"(?:周|星期|礼拜)([一二三四五六日天])", text)
    if not d:
        return None
    p = re.search(r"上午|下午|晚上", text)
    return DAY[d.group(1)] + (p.group(0) if p else "")


def change_visit(text, who, badge, event_type, bed):
    """改一位老人的探视时间。唯一入口——家属、护理员都走这里。"""
    before = visit_of(bed)
    nv = parse_visit(text)
    if not nv:
        return {"kind": "unparsed"}
    note = ""
    if not PERIOD.search(nv):
        old = PERIOD.search(before)
        if old:
            if nv + old.group(0) != before:
                note = "你没说上午还是下午，我先按原来的%s记" % old.group(0)
            nv = nv + old.group(0)
    if nv == before:
        return {"kind": "same", "value": nv}
    set_visit(bed, nv)
    mark_visit_changed(bed)
    relation = contact_of(bed).get("relation") or "家属"
    # 待确认条目里的「档案」说法跟着更新，别让家属看到过期口径
    for p in STATE["pending"]:
        if p.get("status") == "待家属确认" and p.get("bed") in (None, bed):
            p["conflict"] = "档案：%s%s来" % (relation, nv)
    f = ensure_visit_fact(bed)
    f.update({"src": who, "when": stamp(), "badge": badge, "changed": True})
    add_audit(who, "%s探视时间" % relation, before, nv, text)
    notify("visit", bed, "探视时间被改了",
           "%s 改成了「%s」，不对可以一键改回来。" % (who, nv))
    add_event(event_type, "%s 探视时间：%s → %s（事实层更新）%s"
              % (resident_label(bed), before, nv, (" · " + note) if note else ""), "审计", bed=bed)
    return {"kind": "changed", "before": before, "after": nv, "note": note}


# ─────────────────────────── 1 交班 ───────────────────────────
def _agent_snapshot():
    """给智能体的只读快照。必须在锁外算，见 app.py 的 prepare。"""
    guess = bed_num(STATE["nurse"]["slots"].get("bed"))
    return {"clock": stamp(), "facts": list(STATE["facts"]), "events": list(STATE["events"]),
            "pending": list(STATE["pending"]), "slots": dict(STATE["nurse"]["slots"]),
            "visit": visit_of(guess) if guess else "",
            "guess_bed": guess, "step": STATE["nurse"]["step"] + 1}


def prepare(text):
    """锁外运行智能体，避免一次模型调用把四个端一起卡住。没有 key 返回 None。"""
    try:
        return agent.run(text, _agent_snapshot())
    except Exception:
        return None


def _understand(text, ag=None):
    """一句话交给两层：智能体负责「懂」，规则层负责「判风险」。

    ag 由 app.py 在锁外预先算好；为 None 时在这里同步跑（没有 key 时也走这条路）。
    """
    base = engine.rule_extract(text)   # 只跑规则；模型由 agent 负责，避免同一句话调用两次
    if ag is None:
        ag = prepare(text)

    if ag is None:
        base["engine"] = "rule"
        base["trace"] = [{"tool": "rule_extract", "args": {"text": text[:40]},
                          "result": "未配置模型，纯规则抽取"}]
        return base

    if "error" in ag:
        base["engine"] = "rule"
        base["llmError"] = ag["error"]
        base["trace"] = [{"tool": "agent", "args": {}, "result": "模型调用失败：" + ag["error"]}]
        add_event("降级", "智能体不可用，本轮退回规则抽取（%s）" % ag["error"][:60], "兜底")
        return base

    got = ag.get("slots") or {}
    out = dict(base)
    out["done"] = got.get("done") or base.get("done")
    out["todo"] = got.get("todo") or base.get("todo")

    # ── 主体（床号）以原话为准，不采信模型编出来的 ──
    said = _beds_in(text)
    if said:
        if got.get("bed") and int(got["bed"]) not in said:
            add_event("主体校正", "模型判 %d 床，原话里没有这个床号，已忽略" % int(got["bed"]), "防编造")
        out["bed"] = said[0]
    elif got.get("bed"):
        out["bed"] = None
        add_event("主体校正", "原话没提床号，模型给的 %s 床不予采用" % got.get("bed"), "防编造")
    else:
        out["bed"] = base.get("bed")

    out["anomalies"] = got.get("anomaly") or base.get("anomalies")
    # 九防以规则层为准；规则没命中才采信模型。比较前先归一化，避免「噎食 / 误食（误吸风险）」和
    # 「噎食/误食（误吸）」因为空格被判成冲突。
    out["tag"] = base.get("tag") or ag.get("tag")
    if base.get("tag") and ag.get("tag") and _norm_tag(base["tag"]) != _norm_tag(ag["tag"]):
        add_event("规则优先", "规则判「%s」，模型判「%s」，以规则为准" % (base["tag"], ag["tag"]), "安全边界")
    out["side"] = base.get("side") or []
    out["facts"] = ag.get("facts") or []
    out["ask"] = ag.get("ask")
    out["askWhy"] = ag.get("ask_why")
    out["trace"] = ag.get("trace") or []
    out["engine"] = "agent"
    out["missing"] = [k for k in ("bed", "anomaly", "done", "todo") if not out.get(k)]
    return out


def _norm_tag(t):
    return re.sub(r"[\s/／（）()·]+", "", t or "")


def _clean_todo(text):
    """护理员对追问的那一句就是答案。整句留，不重抽、不截断。"""
    t = (text or "").strip()
    t = re.sub(r"^(就是|然后|还有|另外|嗯|哦)[,，、 ]*", "", t)
    return t.rstrip("。，")


def _absorb_other_beds(text, main_bed):
    """一段话里提到的其他人：各自开一条会话，排队等「交下一位」。

    以前这些人的信息只进侧栏、变成一句「请另起一次交班」——然后就没了。
    现在他们是真正排队的会话，缺的格子会被追问，最后各出一张交接单。
    """
    drafted = []
    for bed, got in engine.extract_per_bed(text).items():
        if bed == main_bed or not resident_name(bed):
            continue
        if not (got.get("anomalies") or got.get("done") or got.get("todo") or got.get("tag")):
            continue
        session = session_for(bed, create=True)
        if session.get("sheet"):
            continue
        slots = session["slots"]
        slots["bed"] = resident_label(bed)
        for a in got.get("anomalies") or []:
            if a not in slots["anomaly"]:
                slots["anomaly"].append(a)
        slots["done"] = slots.get("done") or got.get("done")
        slots["todo"] = slots.get("todo") or got.get("todo")
        session["tag"] = session.get("tag") or got.get("tag")
        session["draft"] = True
        if session["step"] == 0:
            session["step"] = 1
        session["dialog"].append({"who": "sys",
                                  "text": "这段也提到了 %s，我先记下来，等会儿补这一位。" % resident_label(bed)})
        drafted.append(bed)
        add_event("多主体", "%s 已单独排队（待补录）" % resident_label(bed), "待补录", bed=bed)
        if session.get("tag"):
            open_risk("%d 床 · 九防：%s" % (bed, session["tag"]),
                      "交班口述命中 · 夜班跟到关闭", "夜班跟", kind="risk")
    return drafted


def _amend(n, text, ag=None):
    """已经交过班的人又说了新情况：追加进原交接单，改不改都留痕。

    补进来的这条要带出处：谁、几点说的。账本上写「痰偏黄」却不写是谁补的，
    接班的人分不清这是交班时说的还是事后补的——这两种的可信度不一样。
    """
    res = _understand(text, ag)
    bed = active_bed()
    h = handover_for(bed)
    n["dialog"].append({"who": "nurse", "text": text})
    if not h:
        return
    stamp_text = stamp()
    added = []

    def mark(item):
        item.update({"src": "补录", "by": n.get("by") or "", "byId": n.get("byId") or "",
                     "at": stamp_text})
        return item

    for a in res.get("anomalies") or []:
        if all(item_text(i) != a for i in h["items3"]):
            h["items3"].append(mark({"t": a, "k": "anomaly"}))
            added.append(a)
    todo = (res.get("todo") or "").strip()
    if todo and all(item_text(i) != todo for i in h["items3"]):
        h["items3"].append(mark({"t": todo, "k": "todo"}))
        added.append(todo)
    if res.get("tag") and bed:
        open_risk("%d 床 · 九防：%s" % (bed, res["tag"]), "交班补充命中 · 夜班跟到关闭", "夜班跟", kind="risk")
    if added:
        add_audit(n.get("by") or "", "交接单补充：%s" % resident_label(bed), "", "；".join(added), text,
                  by_id=n.get("byId") or "")
        notify("amend", bed, "%s 的交接单补了一条" % resident_label(bed), "、".join(added))
        add_event("交接单补充", "%s · %s" % (resident_label(bed), "、".join(added)), "审计", bed=bed)
        n["dialog"].append({"who": "sys",
                            "text": "补上了 %d 条（记了谁、几点补的）。这张交接单已更新，改动进了审计。"
                                    % len(added)})
    else:
        n["dialog"].append({"who": "sys", "text": "这句没有新的内容，我就没往交接单里加。"})


def nurse_say(text, ag=None, who=None):
    text = (text or "").strip()
    # 先校验输入，再看状态：空输入任何时候都该被拒绝，而不是被写死的台词兜住。
    if not text:
        raise ValueError("没有听到内容，请再说一遍")
    if not residents():
        raise ValueError("本班还没有老人档案，请院长先在名册里建档")
    by_name, by_id = person(who)

    # 这句话说的是谁：原话里的床号优先，其次当前在交的这位。
    said = _beds_in(text)
    known = [b for b in said if resident_name(b)]
    unknown = [b for b in said if not resident_name(b)]
    bed = known[0] if known else active_bed()
    if bed is None and unknown:
        add_event("主体校正", "原话说的 %d 床不在本班名册里，已按无主体处理" % unknown[0], "防编造")

    n = activate(bed)
    if by_name:
        n["by"] = by_name
        n["byId"] = by_id
    if n["sheet"]:
        return _amend(n, text, ag)

    if n["step"] == 0:
        n["dialog"].append({"who": "nurse", "text": text})
        res = _understand(text, ag)
        n["engine"] = res.get("engine")
        n["trace"] = res.get("trace") or []
        n["ask"] = res.get("ask")
        n["askWhy"] = res.get("askWhy")
        b = res.get("bed")
        if b and not resident_name(b):
            add_event("主体校正", "原话说的 %d 床不在本班名册里，已按无主体处理" % b, "防编造")
            b = None
        if b is not None and b != bed:
            n = activate(b)
            if by_name and not n.get("by"):
                n["by"] = by_name
                n["byId"] = by_id
            n["dialog"].append({"who": "nurse", "text": text})
        bed = b
        n["slots"]["bed"] = (resident_label(bed) if bed else None)
        n["slots"]["anomaly"] = res.get("anomalies") or []
        n["slots"]["done"] = res.get("done")
        n["slots"]["todo"] = res.get("todo")
        n["tag"] = res.get("tag")
        n["gate"] = bool(res.get("tag"))
        # 侧栏只留给「忌口」这类不属于交班四格的交代；别人有情况就单独排队。
        n["side"] = [x for x in (res.get("side") or []) if "忌口" in x]
        drafted = _absorb_other_beds(text, bed)
        n["multi"] = ["%d 床" % x for x in drafted]
        n["just_filled"] = [k for k, key in (("s1", "bed"), ("s2", "anomaly"), ("s3", "done"), ("s4", "todo"))
                            if n["slots"].get(key)]
        add_event("交班口述", " · ".join(filter(None, [
            ("%d 床" % bed) if bed else "（未提床号）", "；".join(res.get("anomalies") or []),
            res.get("done"), res.get("todo")])) or text, bed=bed)
        if res.get("tag"):
            add_event("关键词兜底", "命中规则 → 九防：%s" % res["tag"], "GB 38600", bed=bed)
            # 九防命中必须变成一件「有人管」的事，而不是只变成一个标签。
            # 没有床号就不建——宁可留一条待补录，也不替护理员指定床位。
            if bed:
                open_risk("%d 床 · 九防：%s" % (bed, res["tag"]),
                          "交班口述命中 · 夜班跟到关闭", "夜班跟", kind="risk")
            else:
                add_event("待补录", "命中了九防但没说床号，需要补一句是谁", "待补录")
        for f in (res.get("facts") or []):
            if f.get("bed") and f.get("text"):
                add_event("沉淀事实", "%d 床 · %s（智能体写入档案）" % (f["bed"], f["text"]), "记忆", bed=f["bed"])
                STATE["facts"].append({"id": "ag%s" % len(STATE["facts"]), "bed": f["bed"],
                                       "text": f["text"], "dyn": False,
                                       "src": "交班智能体", "when": "长期 · " + stamp(),
                                       "badge": "", "changed": False})
        for note in n["side"]:
            # 忌口这类交代属于被提到的那位，不属于当前正在交的这位
            add_event("交班口述", note, bed=bed_num(note) or bed)
            m = re.match(r"(\d+) 床 · 忌口：(.+)", note)
            if m:
                STATE["facts"].append({"id": "side%s" % m.group(1), "bed": int(m.group(1)),
                                       "text": "忌口：" + m.group(2), "dyn": False,
                                       "src": "护理员 " + (n.get("by") or ""), "when": "长期 · " + stamp(),
                                       "badge": "", "changed": False})
        n["step"] = 1
        if res.get("ask"):
            n["dialog"].append({"who": "sys", "text": res["ask"], "sub": res.get("askWhy") or "④ 还没说"})
        elif "todo" in (res.get("missing") or []):
            n["dialog"].append({"who": "sys",
                                "text": ("这属于%s。今晚要盯到什么程度？" % res["tag"]) if res.get("tag") else "今晚要盯什么？",
                                "sub": "④ 还没说"})
        else:
            n["step"] = 2
            n["dialog"].append({"who": "sys", "text": "记好了。其他几位今天都正常吗？"})
        return

    if n["step"] == 1:
        n["dialog"].append({"who": "nurse", "text": text})
        # 这一格是护理员对追问的直接回答：整句就是答案，不再二次抽取（二次抽取会截断）
        slot = n.get("askSlot") or "todo"
        if slot == "done":
            n["slots"]["done"] = _clean_todo(text)
            n["just_filled"] = ["s3"]
            add_event("交班口述", "%s · 已做：%s" % (resident_label(active_bed()), n["slots"]["done"]),
                      bed=active_bed())
            n["askSlot"] = "todo"
            n["dialog"].append({"who": "sys", "text": "今晚要盯什么？", "sub": "④ 还没说"})
            return
        n["slots"]["todo"] = _clean_todo(text)
        n["just_filled"] = ["s4"]
        add_event("交班口述", "%s · %s" % (resident_label(active_bed()), n["slots"]["todo"]),
                  bed=active_bed())
        if n["tag"] and "噎食" in (n["tag"] or ""):
            sug = "进食后让她坐 30 分钟，床头抬高"
            n["suggestion"] = sug
            n["dialog"].append({"who": "sys", "text": "建议：%s。已加入。" % sug, "sub": "行为级建议 · GB 38600 噎食/误食"})
            add_event("系统建议", "%s · %s" % (resident_label(active_bed()), sug), "行为级 · 非诊断",
                      bed=active_bed())
        n["dialog"].append({"who": "sys", "text": "记好了。其他几位今天都正常吗？"})
        n["step"] = 2
        return

    n["dialog"].append({"who": "nurse", "text": text})
    # 第三轮如果又报了别人，别当成「其余都正常」
    extra = _beds_in(text)
    others = [b for b in extra if resident_name(b) and b != active_bed()]
    if others:
        drafted = _absorb_other_beds(text, active_bed())
        if drafted:
            n["multi"] = sorted(set(n.get("multi") or []) | {"%d 床" % b for b in drafted})
            n["dialog"].append({"who": "sys",
                                "text": "这段记到另外 %d 位名下了。点「交下一位」把他们补完，别丢在侧栏里。"
                                        % len(drafted)})
    build_handover()


def nurse_skip():
    n = cur()
    if n["step"] != 1:
        return
    n["skipped"] = True
    n["step"] = 2
    n["dialog"].append({"who": "nurse", "text": "（跳过）"})
    n["dialog"].append({"who": "sys", "text": "好的，先记「④ 未确认」，夜班会看到。其他几位今天都正常吗？"})
    add_event("交班口述", "④ 要你跟什么：未说明（追问已跳过）", "未确认", bed=active_bed())


def nurse_next():
    """交下一位。排队中有待补录的先把他们补完，否则开下一位还没开始交的人。"""
    if not residents():
        raise ValueError("本班还没有老人档案，请院长先在名册里建档")
    queue = pending_beds()
    if not queue:
        raise ValueError("本班所有人都已经交过了")
    nxt = queue[0]
    n = activate(nxt["bed"])
    if n.get("sheet"):
        return nurse_next()
    if n.get("draft"):
        if not n["slots"].get("todo"):
            n["step"] = 1
            n["askSlot"] = "todo"
            question = "今晚要盯什么？"
        elif not n["slots"].get("done"):
            n["step"] = 1
            n["askSlot"] = "done"
            question = "已经做了什么？"
        else:
            build_handover()
            return
        what = "、".join(n["slots"]["anomaly"]) or "有情况"
        n["dialog"].append({"who": "sys", "text": "%s 刚才提到：%s。%s" % (
            resident_label(nxt["bed"]), what, question), "sub": "补录 · 别丢了这一段"})
        add_event("交班补录", "%s 开始补录" % resident_label(nxt["bed"]), bed=nxt["bed"])
    else:
        n["step"] = 0
        n["askSlot"] = None
        line = "下一位：%s。说说她今天的情况。" % resident_label(nxt["bed"])
        # 连点「交下一位」时队列可能还停在同一张床上：同一句提示不重复堆进对话
        if not (n["dialog"] and n["dialog"][-1].get("text") == line):
            n["dialog"].append({"who": "sys", "text": line, "sub": "① 几号床"})


def build_handover():
    n = cur()
    sl = n["slots"]
    bed = bed_num(sl.get("bed"))
    key = n["bedKey"]
    items3 = []
    for a in (sl.get("anomaly") or []):
        items3.append({"t": a, "k": "anomaly", "src": "nurse"})
    todo = (sl.get("todo") or "").strip()
    if todo:
        items3.append({"t": todo, "k": "todo", "src": "nurse"})
    elif n["skipped"]:
        items3.append({"t": "要你跟什么：未说明（追问被跳过）", "k": "miss", "src": "nurse"})
    if n.get("suggestion"):
        items3.append({"t": n["suggestion"], "k": "advice", "src": "system"})
    if not items3:
        items3.append({"t": "这一班没有口述记录", "k": "miss", "src": "nurse"})

    # 这位老人的长期事实（以前写死只查 5 床），现在是「这张单说的是谁就查谁」
    items5 = [{"t": f["text"], "k": "fact", "src": f["src"]}
              for f in STATE["facts"] if f["bed"] == bed and f["text"]]
    untouched = [r for r in residents()
                 if not _is_today(STATE["handovers"].get(str(r["bed"]))) and str(r["bed"]) not in STATE["sessions"]]

    _shift = shift_info()
    h = {
        "bed": bed, "bedKey": key,
        # 这张单属于哪个班次，生成时记下来。晚上再看，它也不会改口说自己是夜班的单。
        "shift": {"name": _shift["name"], "handoverTo": _shift["handoverTo"], "date": _shift["date"]},
        "bedLabel": (resident_label(bed) if bed else "未指定床位"),
        # 这张单算哪一天：班次开始那天。凌晨交的单也算前一天的，跟 day_key() 一个口径。
        "dateKey": _shift["startsAt"][:10],
        "items3": items3, "done3": sl.get("done") or "—",
        "todoMissing": n["skipped"] or not todo,
        "items5": items5, "ok": len(untouched), "okNames": [r["bed"] for r in untouched],
        "discussed": sorted(_discussed_beds()), "side": list(n["side"]),
        "by": n.get("by") or "", "byId": n.get("byId") or "", "at": stamp(), "atISO": stamp_iso(),
    }
    STATE["handovers"][key] = h
    STATE["handover"] = h
    add_event("交接单生成", "%s %s → %s · %s · 本班已交 %d/%d 位"
              % (_shift["date"], _shift["name"], _shift["handoverTo"],
                 h["bedLabel"], len(today_handovers()), len(residents())), bed=bed)
    if untouched:
        add_event("无异常确认", "其余 %d 位本轮未报异常 · 护理员 %s 确认（各人仍要单独交班）"
                  % (len(untouched), stamp()), "证据", bed=None)
    n["sheet"] = True
    n["just_filled"] = []
    if bed:
        notable = [item_text(i) for i in items3 if _it(i)["k"] in ("anomaly", "todo", "advice")]
        notify("handover", bed, "%s 的交接单生成了" % resident_label(bed),
               ("；".join(notable[:3]) + "。") if notable else "白班已经交班，今天没有特别要交代的。")


def handover_count():
    """整班交接项总数：今天这些交接单加起来（口述条目 + 长期事实）。"""
    return sum(len(h.get("items3") or []) + len(h.get("items5") or [])
               for h in today_handovers().values())


def oral_count():
    """只数「今天说了什么」的条目（观察 / 要跟 / 建议 / 缺项）。

    长期事实（items5）是档案里带下来的，每张单都会挂一遍。把它们算进「今日
    交接项」，院长会看到「4 项」而护理员今天其实只说了 3 句——数字虚高，
    而且和「今日交接了什么」对不上。所以院长端说「交接项」时只数口述，
    事实单独报。
    """
    return sum(len(h.get("items3") or []) for h in today_handovers().values())


def fact_count():
    """挂在交接单上的长期事实条数（档案带下来的，不是今天说的）。"""
    return sum(len(h.get("items5") or []) for h in today_handovers().values())


def confirm_shift(who):
    """接管的人确认。记录谁、几点、看到了几张单、几条。

    工号和姓名一起记：确认回执上写「李秀莲 HL-0731」，两个李秀莲才不会
    混成一个人。
    """
    if today_confirmed():
        return
    if not today_handovers():
        raise ValueError("还没有交接单，不能确认")
    by_name, by_id = person(who)
    beds = sorted(h.get("bed") for h in today_handovers().values() if h.get("bed"))
    # 每张单当时几条，按床记下来：确认之后「补进她看过的单里」和「又交了一位」
    # 是两件事，只有记到床才分得开。
    seen_by_bed = {str(h.get("bed")): _sheet_count(h)
                   for h in today_handovers().values() if h.get("bed") is not None}
    STATE["confirmed"] = {"at": stamp(), "atISO": stamp_iso(), "by": by_name, "byId": by_id,
                          "seenItems": oral_count(), "seenBeds": beds,
                          "seenByBed": seen_by_bed}
    add_event("确认接班", "%s 已确认接班 · 交接单 %d 张 · %d 项（%s）"
              % (by_name, len(today_handovers()), handover_count(),
                 "、".join("%d 床" % b for b in beds)), "回执")


def edit_handover(index, text, who=None):
    """交接单逐条改。空文本 = 删除。这是「记忆可修订」的最小实现。"""
    h = STATE["handover"]
    if not h:
        raise ValueError("交接单还没生成")
    items = h["items3"]
    if not (0 <= index < len(items)):
        raise ValueError("没有这一条")
    before = item_text(items[index])
    after = (text or "").strip()
    who, by_id = person(who or cur().get("by") or "")
    if not after:
        items.pop(index)
        add_audit(who, "交接单：%s" % before, before, "（已删除）", "", by_id=by_id)
        add_event("交接单修订", "%s · 删除「%s」" % (h["bedLabel"], before), "审计", bed=h.get("bed"))
    else:
        old = items[index]
        items[index] = {"t": after, "k": _it(old)["k"], "src": "nurse"}
        add_audit(who, "交接单：%s" % before, before, after, "", by_id=by_id)
        add_event("交接单修订", "%s · 「%s」→「%s」" % (h["bedLabel"], before, after), "审计", bed=h.get("bed"))
    if not items:
        h["items3"] = [{"t": "（本条已清空，请补一条）", "k": "miss", "src": "nurse"}]
    if any(_it(i)["k"] == "todo" for i in h["items3"]):
        h["todoMissing"] = False


def close_open(oid, by, note):
    by_name, by_id = person(by)
    for o in STATE["open"]:
        if o["id"] == oid and not o["closed"]:
            note = (note or "").strip()
            if o.get("kind") in ("risk", "med") and not note:
                raise ValueError("这条要写处理结果才能关")
            o["closed"] = True
            o["by"] = by_name
            o["by_id"] = by_id
            # 关闭序号：同一秒里关掉两件时，靠它分得出先后（ISO 只到秒）。
            STATE["closeSeq"] = int(STATE.get("closeSeq") or 0) + 1
            o["closed_seq"] = STATE["closeSeq"]
            o["resolution"] = note or "已处理"
            o["closed_at"] = stamp_iso()
            o["closedLabel"] = clock.hhmm(clock.parse(o["closed_at"]))
            bed_of_item = bed_num(o.get("text"))
            if bed_of_item and o.get("kind") in ("call", "med"):
                notify(o["kind"], bed_of_item,
                       "呼叫已处理" if o["kind"] == "call" else "用药问题已答复",
                       "由 %s 在 %s 处理：%s" % (by_name, o.get("closedLabel"), o["resolution"]))
            add_event("关闭未闭合", "%s · 由 %s 关闭（%s）" % (o["text"], by_name, o["resolution"]))
            add_audit(by_name, "未闭合：" + o["text"], "未关闭", "已关闭：" + o["resolution"], note,
                      by_id=by_id)
            return
    raise ValueError("没有这条未闭合事项，或已经关闭了")


def open_risk(text, reason, shift, kind="risk", pin=True):
    if any(o["text"] == text and not o["closed"] for o in STATE["open"]):
        return
    STATE["open"].append({"id": "risk%d" % len(STATE["events"]), "text": text, "reason": reason,
                          "shift": shift, "last": stamp(), "lastAt": stamp_iso(), "pin": pin, "closed": False,
                          "by": None, "by_id": None, "kind": kind, "resolution": None, "closed_at": None})


# ─────────────────────────── 2 床边 ───────────────────────────
def elder_call(bed):
    """床边的呼叫铃。老人自己按下，护士站和院长端立刻看到。"""
    if any(o["text"].startswith("%d 床 · 呼叫" % bed) and not o["closed"] for o in STATE["open"]):
        return
    add_event("呼叫", "%d 床 · 老人按下床头呼叫铃" % bed, "需护士到场", bed=bed)
    open_risk("%d 床 · 呼叫护士" % bed, "床头呼叫铃 · 请尽快到场", "当班护士", kind="call")


def call_state(bed):
    for o in reversed(STATE["open"]):
        if o["text"].startswith("%d 床 · 呼叫" % bed):
            return {"open": not o["closed"], "at": o["last"], "by": o["by"],
                    "resolution": o.get("resolution"), "id": o["id"]}
    return {"open": False, "at": None, "by": None, "resolution": None, "id": None}


def elder_say(text, bed):
    text = (text or "").strip()
    if not text:
        raise ValueError("没有听到内容，请再说一遍")
    if not resident_name(bed):
        raise ValueError("这台设备还没有绑定到在本院的床位")
    e = elder_state(bed)
    who = resident_label(bed)
    relation = contact_of(bed).get("relation") or "家属"
    visit = visit_of(bed)
    reply, music = "", False
    g = engine.guard(text)

    if g["rule"] == "用药":
        reply = "这个我不能替您定。我帮您记下来，现在叫护士来跟您确认。"
        add_event("安全闸门", "用药类问题，规则层硬拦（未进入模型）：「%s」" % text, "红线", bed=bed)
        open_risk("%s 问：「%s」" % (who, text), "用药问题 · 需护士确认", "当班护士", kind="med")
    elif g["blocked"]:
        reply = "我马上叫护士来，您先别动。"
        add_event("关键词兜底", "老人说「%s」→ 强制触发九防：%s" % (text, g["rule"]), "GB 38600", bed=bed)
        open_risk("%s · 床边出现「%s」" % (who, text), "关键词兜底触发 · 请护士到床边", "当班护士", kind="risk")
    elif re.search(r"你是不是|你是我", text):
        reply = "我不是您的家人，我是护理站的小助手。我在这陪着您。"
        add_event("身份声明", "老人询问系统身份 → 明示非亲人", bed=bed)
    elif re.search(r"什么时候|几点|啥时候|多久", text) and re.search(r"女儿|儿子|孩子|家里|接我|来看", text):
        # “女儿什么时候来”问的是时间，不是“今天来吗”的冲突陈述。
        # 先按已更正的探视时间回答；没更正过就问护理员，不编一个时间。
        e["asks"] += 1
        if visit_changed(bed):
            reply = visit + "就来。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 按已更正的探视时间回答" % (text, e["asks"]),
                      "事实层生效", bed=bed)
        else:
            reply = "我帮您问一下护理员，问到了就告诉您。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 档案未更正，不编时间" % (text, e["asks"]),
                      "不编造", bed=bed)
    elif re.search(r"女儿|儿子|孩子|家里.{0,4}(来|接)|(今天|今儿).{0,6}(来|接)", text):
        reply = "她惦记着您呢。"
        if not any(p["text"] == text and p.get("bed") == bed for p in STATE["pending"]):
            STATE["pending"].append({"t": stamp(), "at": stamp_iso(), "bed": bed, "text": text,
                                     "who": "%s（老人自述）" % resident_name(bed),
                                     "conflict": "档案：%s%s来" % (relation, visit),
                                     "status": "待家属确认"})
            add_event("待确认", "「%s」与档案冲突 → 进隔离区，不当事实用；不确认、不否定" % text,
                      "?", bed=bed)
            open_risk("%s 自述：「%s」" % (who, text), "与档案冲突 · 请家属核一句", "家属确认",
                      kind="pending")
            notify("pending", bed, "有句话想请你确认",
                   "她说「%s」。这和护理档案对不上，我们没当成事实用。" % text)
    elif re.search(r"接我|什么时候.*来|妈.*(来|接)", text):
        e["asks"] += 1
        if visit_changed(bed):
            reply = visit + "就来。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 按已更正的探视时间回答" % (text, e["asks"]),
                      "事实层生效", bed=bed)
        else:
            reply = content.REPLY_MOM[(e["asks"] - 1) % len(content.REPLY_MOM)]
            music = "懂你" in reply
            add_event("床边", "「%s」 · 今日第 %d 次询问 · 情绪平稳" % (text, e["asks"]),
                      "不纠正", bed=bed)
    else:
        reply = "这个我不太确定。我叫护士来陪您。"
        add_event("转人工", "超出话术范围：「%s」→ 已生成床边事项" % text, "US-5.3", bed=bed)
        # 说了「叫护士来」就必须真的叫人：兜底分支同样要落一条待处理
        open_risk("%s · 需要人到床边（「%s」）" % (who, text),
                  "超出话术范围 · 老人在等回应", "当班护士", kind="risk")

    e["say"] = reply
    e["music"] = music


# ─────────────────────────── 3 替班 ───────────────────────────
def bed_of(text):
    m = re.search(r"(\d+)\s*床", text)
    if m:
        return int(m.group(1))
    m = re.search(r"([一二三四五六七八九十])\s*床", text)
    return engine.NUM[m.group(1)] if m else None


def relief_ask(text, who_name, key):
    text = (text or "").strip()
    if not text:
        raise ValueError("没有听到内容，请再说一遍")
    r = relief_state(key)
    r["opened"] = True
    r["chat"].append({"who": "user", "text": text})
    if re.search(r"不对|改成|改为|其实", text):
        # 刚聊过 3 床，下一句「不对，她女儿周五来」不该再问一次床号。
        bed = bed_of(text) or r.get("lastBed")
        if bed is None:
            if len(residents()) == 1:
                bed = residents()[0]["bed"]
            else:
                r["chat"].append({"who": "sys", "text": "是哪一位？说一下床号我才能改，比如「3 床」。",
                                  "askBed": True})
                return
        if not resident_name(bed):
            r["chat"].append({"who": "sys", "text": "%d 床现在没有在院老人。" % bed})
            return
        r["lastBed"] = bed
        res = change_visit(text, "%s（更正）" % who_name, "待家属确认", "护理员更正", bed)
        if res["kind"] == "same":
            r["chat"].append({"who": "sys", "text": "档案里已经是「%s」了，不用改。" % res["value"]})
        elif res["kind"] == "unparsed":
            r["chat"].append({"who": "sys", "text": "我没听清要改哪一条。可以直接说：「不对，她女儿是周五下午来」。"})
        else:
            note = (res["note"] + "。") if res.get("note") else ""
            r["chat"].append({"who": "sys",
                              "text": "%s：探视时间从「%s」改为「%s」。%s家属是最终校验源，她的手机上有待确认。"
                                       % (resident_label(bed), res["before"], res["after"], note)})
    else:
        bed = bed_of(text) or r.get("lastBed")
        real_bed = bed if (bed and resident_name(bed)) else None
        if real_bed:
            r["lastBed"] = real_bed
            r["chat"].append({"who": "sys", "profile": real_bed})
        # 画像之上再给一句真话：这个问题今天到底有没有记录可答。
        # 交班助手只读记录、不改状态；它答不出来时也必须明说答不出来。
        try:
            ans = handover_ai.ask(text, real_bed)
        except Exception as exc:          # 助手挂了不能把替班端也拖挂
            r["chat"].append({"who": "sys", "text": "交接助手这次没答上来（%s）。先按交接单看。" % exc})
            return
        if ans.get("answer"):
            r["chat"].append({"who": "sys", "text": ans["answer"], "ai": True,
                              "engine": ans.get("engine"), "refs": ans.get("points") or []})


# ─────────────────────────── 4 家属 ───────────────────────────
def family_change(raw, bed, who_name):
    raw = (raw or "").strip()
    nv = parse_visit(raw)
    fam = family_state(bed)
    f = ensure_visit_fact(bed)
    visit = visit_of(bed)
    relation = contact_of(bed).get("relation") or "家属"
    if re.search(r"没变|不变|确认", raw) and not nv:
        fam["readback"] = "已确认：下次探视还是「%s」。" % visit
        add_event("家属确认", "%s · 探视时间确认无误：%s" % (resident_label(bed), visit), bed=bed)
        f["badge"] = "已确认"
        for p in STATE["pending"]:
            if p.get("bed") in (None, bed) and p.get("status") == "待家属确认":
                p["status"] = "已核实：以档案为准"
    elif nv:
        prev = visit
        res = change_visit(raw, "%s（%s）" % (who_name, relation), "已确认", "家属更正", bed)
        fam["prev_visit"] = prev if res["kind"] == "changed" else None
        for p in STATE["pending"]:
            if p.get("bed") in (None, bed) and p.get("status") == "待家属确认":
                p["status"] = "已核实：以家属更正为准"
        if res["kind"] == "same":
            fam["readback"] = "档案里已经是「%s」了，不用改。" % res["value"]
            add_event("家属确认", "%s · 探视时间确认无误：%s" % (resident_label(bed), res["value"]),
                      bed=bed)
            f["badge"] = "已确认"
        else:
            note = ("（%s。）" % res["note"]) if res.get("note") else ""
            fam["readback"] = ("收到。已改为「%s」。以后她再问，我会说「%s就来」，不会再让她空等。"
                               % (res["after"], res["after"]) + note)
    else:
        fam["readback"] = "我没听清是哪一天。可以点上面的选项，或者说「改成周五下午」。"
    fam["open"] = False


def family_undo(bed, who_name):
    fam = family_state(bed)
    prev = fam.get("prev_visit")
    if not prev:
        raise ValueError("没有可撤销的修改")
    before = visit_of(bed)
    set_visit(bed, prev)
    mark_visit_changed(bed)
    f = ensure_visit_fact(bed)
    f.update({"src": "%s（撤销）" % who_name, "when": stamp(), "badge": "已确认", "changed": True})
    add_audit(who_name, "%s探视时间" % (contact_of(bed).get("relation") or "家属"),
              before, prev, "撤销上一次修改")
    add_event("家属撤销", "%s · 探视时间：%s → %s（撤销）"
              % (resident_label(bed), before, prev), "审计", bed=bed)
    fam["prev_visit"] = None
    fam["readback"] = "已撤销，探视时间回到「%s」。" % prev


def family_resolve(index, accept, corrected, bed):
    """家属处理「老人自述 vs 档案」的那一条。只能处理自己那一位的。"""
    if not (0 <= index < len(STATE["pending"])):
        raise ValueError("没有这条待确认")
    p = STATE["pending"][index]
    if p.get("bed") not in (None, bed):
        raise ValueError("这条不是您家老人的")
    if accept:
        p["status"] = "已核实：家属确认属实"
        add_event("家属核实", "「%s」→ 家属确认属实" % p["text"], bed=bed)
    else:
        p["status"] = "已核实：以档案为准"
        add_event("家属核实", "「%s」→ 家属说以档案为准" % p["text"], bed=bed)
    for o in STATE["open"]:
        if not o["closed"] and o.get("kind") == "pending" and p["text"] in o["text"]:
            o["closed"] = True
            o["by"] = "家属"
            o["resolution"] = "家属已核实"
            o["closed_at"] = stamp_iso()
            o["closedLabel"] = clock.hhmm(clock.parse(o["closed_at"]))


# ───────────────────── 按角色裁剪的视图 ─────────────────────
def _handovers_rows():
    """已生成的交接单，一张一条。院长端、替班端都按这个看，不假设只有一张。

    条目上带着出处：交班后补录的那几条，谁补的、几点补的也一路带下去——
    账本要能回答「这句是交班时说的，还是事后补的」。
    """
    rows = []
    for h in today_handovers().values():
        items = []
        for i in h["items3"]:
            it = _it(i)
            row = {"bed": h.get("bed"), "t": item_text(i), "k": it["k"], "src": it["src"]}
            if isinstance(i, dict):
                for key in ("by", "byId", "at"):
                    if i.get(key):
                        row[key] = i[key]
            items.append(row)
        items += [{"bed": h.get("bed"), "t": item_text(i), "k": "fact", "src": _it(i)["src"]}
                  for i in h["items5"]]
        rows.append({
            "bed": h.get("bed"), "bedLabel": h.get("bedLabel"),
            "by": h.get("by"), "byId": h.get("byId"), "at": h.get("at"), "atISO": h.get("atISO"),
            # 班次日跟着行一起走：往期判断「今天这一份是不是旧口径」要用它
            "dateKey": h.get("dateKey") or _sheet_day(h),
            "missing": bool(h.get("todoMissing")),
            # oral = 今天说了几条（不含长期事实）；items 里仍然带着事实，标注为 fact。
            "oral": len(h.get("items3") or []),
            "items": items,
        })
    return rows


def _doers(start=None, end=None):
    """这一班谁动过手，以及做了什么。

    系统看不见「人到没到岗」——没有排班表就不该编一个在岗人数。所以这里只
    陈述它有证据的那部分：谁交的班、谁签的字、谁补录过、谁关掉了哪件事。
    没有账号的人不会出现在这里，因为系统真的没看见她动过手。

    start/end 给了 ISO 时刻，就只算落在这个班次里的动作——班次行点开看的就是它。
    """
    acts = {}

    def within(ts):
        if start is None and end is None:
            return True
        if not ts:
            return False
        if start and ts < start:
            return False
        if end and ts >= end:
            return False
        return True

    def add(name, pid, text, at):
        if not within(at):
            return
        key = pid or name or ""
        if not key:
            return
        row = acts.setdefault(key, {"id": pid or "", "name": name or "", "acts": [], "last": ""})
        row["acts"].append(text)
        if at and str(at) > row["last"]:
            row["last"] = str(at)

    for h in today_handovers().values():
        n = len(h.get("items3") or [])
        add(h.get("by"), h.get("byId"),
            "交班 %s · %s · %d 项" % (h.get("at") or "—", h.get("bedLabel") or "", n),
            h.get("atISO") or "")
    conf = today_confirmed()
    if conf:
        add(conf.get("by"), conf.get("byId"),
            "确认接班 %s · 看到 %d 项" % (conf.get("at") or "—", conf.get("seenItems") or 0),
            conf.get("atISO") or "")
    for o in STATE["open"]:
        if o.get("closed") and o.get("by"):
            add(o.get("by"), o.get("by_id"),
                "关掉「%s」（%s）" % (o.get("text") or "", o.get("resolution") or "已处理"),
                o.get("closed_at") or "")
    for a in STATE["audit"]:
        target = str(a.get("target") or "")
        if target.startswith("交接单："):
            add(a.get("who"), a.get("by_id"),
                "改了交接单：%s" % target.replace("交接单：", "", 1), a.get("at") or "")
        elif target.startswith("交接单补充："):
            add(a.get("who"), a.get("by_id"),
                "补录了交接单：%s" % target.replace("交接单补充：", "", 1), a.get("at") or "")
    return sorted(acts.values(), key=lambda x: x["last"], reverse=True)


def _hbed_raw():
    """当前这张交接单说的是谁。没有就是 None，不再默认 3 床。"""
    return (STATE["handover"] or {}).get("bed")


def _hbed():
    return _hbed_raw()


def family_watch(bed=3):
    h = handover_for(bed)
    if not h:
        return None
    anoms = [item_text(i) for i in h["items3"] if _it(i)["k"] == "anomaly"]
    todo = [item_text(i) for i in h["items3"] if _it(i)["k"] == "todo"]
    bits = []
    if anoms:
        bits.append("今天观察到：" + "、".join(anoms))
    if todo:
        bits.append("今晚的照看安排：" + "；".join(todo))
    elif h.get("todoMissing"):
        bits.append("今晚怎么盯，白班还没交代，护理长正在补")
    return "。".join(bits) + "。" if bits else None


def profile_rows(bed):
    rows = []
    fact_rows = []
    for f in STATE["facts"]:
        if f["bed"] != bed:
            continue
        relation = contact_of(bed).get("relation") or "家属"
        text = ("%s%s来，她容易记成“今天”，别顺着说" % (relation, visit_of(bed))) if f["dyn"] else f["text"]
        tags = []
        if f["changed"] and f["badge"] == "已确认":
            tags.append(["今天刚改过", "amber"])
        elif f["changed"]:
            tags += [["今天刚改过", "amber"], ["? 待家属确认", "gray"]]
        else:
            tags.append([f["when"], "blue"])
        if f["badge"] == "已确认" and not f["changed"]:
            tags.append(["已确认", "green"])
        fact_rows.append({"t": text, "m": "%s%s" % (f["src"], (" · " + f["when"]) if f["changed"] else ""),
                          "tags": tags})

    h = handover_for(bed)
    if h:
        anoms = [item_text(i) for i in h["items3"] if _it(i)["k"] == "anomaly"]
        todo = [item_text(i) for i in h["items3"] if _it(i)["k"] == "todo"]
        adv = [item_text(i) for i in h["items3"] if _it(i)["k"] == "advice"]
        lead = ("今日：%s。" % "、".join(anoms)) if anoms else "今日无异常记录。"
        if todo:
            lead += "今晚：%s" % "；".join(todo)
        elif h.get("todoMissing"):
            lead += "今晚怎么盯：白班没交代，请向 %s 确认" % h["by"]
        rows.append({"t": lead, "m": "%s · %s" % (h["by"], h["at"]),
                     "tags": ([["今日变化", "red"]] if anoms else [["今日", "gray"]])
                             + ([["④ 未确认", "gray"]] if h.get("todoMissing") else [])})
        for a in adv:
            rows.append({"t": a, "m": "GB 38600 · 系统建议（不是护理员说的）", "tags": [["行为级", "amber"]]})
        if h.get("done3") and h["done3"] != "—":
            rows.append({"t": "已做：%s" % h["done3"], "m": "%s · %s" % (h["by"], h["at"]),
                         "tags": [["处置", "blue"]]})
    elif resident_name(bed):
        rows.append({"t": "今天还没有 %d 床的交班记录，只能看长期档案。" % bed, "m": "",
                     "tags": [["空", "gray"]]})
    rows += fact_rows[:5]
    return rows


def profile_view(bed):
    info = next((r for r in residents() if r["bed"] == bed), {})
    head = ("%s<span>%s 岁 · %s</span>" % (resident_label(bed), info.get("age", ""), info.get("tag", ""))
            if info else "%d 床" % bed)
    rows = profile_rows(bed)[:7]
    if not rows:
        return {"head": head, "rows": [], "sum": None, "note": None, "pending": []}
    s = "".join("%s、%s。" % ("一二三四"[i], r["t"]) for i, r in enumerate(rows[:3]))
    note = "今天还没有 %d 床的交班记录，只能看长期档案。" % bed if not handover_for(bed) else None
    pend = [p for p in STATE["pending"] if p.get("bed") == bed]
    return {"head": head, "rows": rows, "sum": ("三条：" if len(rows) >= 3 else "") + s,
            "note": note, "pending": pend}


def resident_rows():
    """本班花名册。每一位的状态跟着他自己的会话和交接单走。"""
    sides = []
    for session in STATE["sessions"].values():
        sides += session.get("side") or []
    out = []
    for r in residents():
        key = str(r["bed"])
        session = STATE["sessions"].get(key)
        done = _is_today(STATE["handovers"].get(key))
        row = dict(r)
        if done or (session and session.get("sheet")):
            row["status"] = "已交班"
        elif session and session.get("draft"):
            row["status"] = "待补录"
        elif session and (session["slots"].get("anomaly") or []):
            row["status"] = "有变化"
        elif session:
            row["status"] = "待交班"
        elif any(re.match(r"%d 床" % r["bed"], x) and "忌口" in x for x in sides):
            row["status"] = "忌口"
        else:
            # 没交就是没交，不能替他写「正常」
            row["status"] = "待交班"
        out.append(row)
    return out


def queue_rows():
    """还没交的人，按排队顺序。前端据此显示「交下一位」。"""
    names = {r["bed"]: r.get("name") for r in residents()}
    return [{"bed": item["bed"], "name": names.get(item["bed"]) or "",
             "draft": item["draft"], "status": "待补录" if item["draft"] else "待交班"}
            for item in pending_beds()]


def _shift_pair():
    """这次交接的「交出班 / 接过班」。

    交接单里记着生成时刻。16:35 生成的单属于早班，不因为现在已经是夜班
    就改口——班次条和院长端的交接链都从这里取。
    """
    sheets = [h for h in today_handovers().values() if h.get("atISO")]
    at = clock.parse(sheets[-1]["atISO"]) if sheets else None
    moment = at or clock_dt()
    return clock.shift_of(moment), clock.next_shift_of(moment)


def shift_block():
    """班次条。它只陈述班次本身的事：哪一班、几点到几点、交给谁、确认了没有。

    在岗人数、排班表这些没有数据源，就不写——写一个数字出去，等于制造一条
    没人能核对的陈述。
    """
    s, nxt = _shift_pair()
    conf = today_confirmed()
    return {
        "date": s["date"], "dateFull": s["dateFull"],
        "name": s["name"], "from": s["from"], "to": s["to"],
        "handoverTo": s["handoverTo"], "handoverAt": s["handoverAt"],
        "nextName": nxt["name"], "nextFrom": nxt["from"], "nextTo": nxt["to"],
        "startsAt": s["startsAt"], "endsAt": s["endsAt"],
        "confirmed": bool(conf),
        "confirmedAt": conf.get("at"),
        "confirmedAtISO": conf.get("atISO"),
        "confirmedBy": conf.get("by"),
        "confirmedById": conf.get("byId"),
    }


def _shift_rows():
    """院长端的交接链：交出这一班、接过下一班。

    交接单里记着它属于哪个班次。16:35 生成的单属于早班，不因为现在是夜班
    就改口说是夜班的单——所以两行的人、时刻、状态都从那张单推。
    """
    from_shift, to_shift = _shift_pair()
    conf = today_confirmed()
    sheets = list(today_handovers().values())
    last = sheets[-1] if sheets else None

    done, total = len(sheets), len(residents())
    if done and done >= total:
        from_state = "已交接"
    elif done:
        from_state = "交接中 %d/%d" % (done, total)
    else:
        from_state = "进行中"
    return [
        {"name": from_shift["name"], "who": (last or {}).get("by") or "",
         "range": "%s–%s" % (from_shift["from"], from_shift["to"]),
         "state": from_state, "at": (last or {}).get("at"),
         "startsAt": from_shift["startsAt"], "endsAt": from_shift["endsAt"],
         # 点开这一行看到的是「这一班里系统看见的动作」，按班次时间窗裁出来的
         "members": _doers(from_shift["startsAt"], from_shift["endsAt"])},
        {"name": to_shift["name"], "who": conf.get("by") or "",
         "range": "%s–%s" % (to_shift["from"], to_shift["to"]),
         "state": "已确认" if conf else ("待确认" if sheets else "未开始"), "at": conf.get("at"),
         "startsAt": to_shift["startsAt"], "endsAt": to_shift["endsAt"],
         "members": _doers(to_shift["startsAt"], to_shift["endsAt"])},
    ]


def visit_options(bed):
    base = ["周三上午", "周四下午", "周五下午", "周日上午"]
    cur = visit_of(bed)
    return ([cur] if cur not in base else []) + base


def view_for(role, who, bed=None, key=None):
    """同一份 STATE，四种裁法。不是「发全量前端藏起来」，是压根不发。

    bed 是这个身份自己绑定的床位；老人端 / 家属端没有绑定就没有视图，
    不再默认 3 床——默认 3 床等于把别人家的事发给这位家属。
    """
    opened = [o for o in STATE["open"] if not o["closed"]]
    if role in ("elder", "family") and bed is None:
        raise ValueError("这个身份还没有绑定到床位，请联系机构管理员")

    if role == "nurse":
        n = cur()
        conf = today_confirmed()
        return {
            "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
            "shift": shift_block(),
            "residents": resident_rows(),
            "queue": queue_rows(),
            "nurse": {"step": n["step"], "dialog": n["dialog"], "slots": n["slots"], "tag": n["tag"],
                      "gate": n["gate"], "side": n["side"], "skipped": n["skipped"], "sheet": n["sheet"],
                      "draft": n.get("draft") or False,
                      "bedLabel": n["slots"].get("bed") or "未指定床位",
                      "confirmed": bool(conf), "confirmedBy": conf.get("by"),
                      "confirmedById": conf.get("byId"),
                      "confirmedAt": conf.get("at"), "seenItems": conf.get("seenItems"),
                      "justFilled": n["just_filled"], "engine": n["engine"],
                      "trace": n.get("trace") or [], "ask": n.get("ask"), "askWhy": n.get("askWhy"),
                      "multi": n.get("multi") or []},
            "handover": STATE["handover"], "handovers": _handovers_rows(), "count": handover_count(),
            # 主界面输入栏刚整理完的那一条：只给护士端看自己刚才记的什么
            "collect": STATE.get("collect"),
            "open": STATE["open"],
            "alert": sorted([o for o in opened if o["pin"]],
                            key=lambda o: o.get("atISO") or o.get("at") or "", reverse=True),
            "elderAsks": sum(e.get("asks", 0) for e in (STATE.get("elders") or {}).values()),
            "pendingCount": len(STATE["pending"]),
            "summary": {"total": len(residents()),
                        "changed": len(changed_beds()),
                        "remaining": len(queue_rows()),
                        "done": len(today_handovers())},
        }

    if role == "relief":
        conf = today_confirmed()
        rows = _handovers_rows()
        items = [i for row in rows for i in row["items"]]
        tag = next((x["tag"] for x in STATE["sessions"].values() if x.get("tag")), None)
        return {
            "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
            "shift": shift_block(),
            "chat": relief_state(key if key is not None else who)["chat"],
            "profiles": {str(r["bed"]): profile_view(r["bed"]) for r in residents()},
            "open": STATE["open"],
            "alert": sorted([o for o in opened if o["pin"]],
                            key=lambda o: o.get("atISO") or o.get("at") or "", reverse=True),
            "tag": tag,
            "brief": {
                "hasHandover": bool(rows),
                "count": len(rows),
                "beds": [row["bed"] for row in rows],
                "items": items,
                "missing": any(row["missing"] for row in rows),
                "by": (rows[-1]["by"] if rows else None),
                "byId": (rows[-1]["byId"] if rows else None),
                "at": (rows[-1]["at"] if rows else None),
                "openCount": len(opened),
                "asks": sum(e.get("asks", 0) for e in (STATE.get("elders") or {}).values()),
                "pending": len(STATE["pending"]),
            },
            "confirm": {"needed": bool(rows) and not conf, "by": conf.get("by"),
                        "byId": conf.get("byId"),
                        "at": conf.get("at"), "seen": conf.get("seenItems"),
                        "count": handover_count(),
                        # 还没确认时就把「要接哪几张」列出来，别让界面说「整班」
                        "beds": conf.get("seenBeds")
                                or sorted(h.get("bed") for h in today_handovers().values() if h.get("bed"))},
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events()],
            "handovers": rows,
            "residents": resident_rows(),
        }

    if role == "elder":
        e = elder_state(bed)
        return {"role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
                "bed": bed, "resident": resident_name(bed) or "",
                "say": e["say"], "music": e["music"], "asks": e["asks"],
                "call": call_state(bed)}

    if role == "family":
        h = handover_for(bed)
        conf = today_confirmed()
        fam = family_state(bed)
        info = next((r for r in residents() if r["bed"] == bed), {})
        return {
            "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
            "resident": {"bed": bed, "name": info.get("name") or "", "date": date_full(),
                         "asks": elder_state(bed)["asks"], "age": info.get("age", "")},
            "today": family_today(bed),
            "watch": family_watch(bed),
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events(bed)],
            "staff": {"name": (h or {}).get("by") or "",
                      "shift": "%s %s–%s" % (shift_info()["name"], shift_info()["from"], shift_info()["to"]),
                      "next": ("%s %s 起%s" % (shift_info()["handoverTo"], shift_info()["handoverAt"],
                                               (" · " + conf["by"] + " 已接") if conf.get("by") else ""))
                      if h else ""},
            "visit": visit_of(bed), "readback": fam["readback"],
            "visitPending": bool(fact(_visit_fid(bed), bed) and fact(_visit_fid(bed), bed).get("badge") == "待家属确认"),
            "canUndo": bool(fam.get("prev_visit")),
            "sheetOpen": fam["open"],
            "options": visit_options(bed),
            "pending": [{"i": i, "text": p["text"], "conflict": p["conflict"], "status": p["status"]}
                        for i, p in enumerate(STATE["pending"])
                        if p.get("status") == "待家属确认" and p.get("bed") in (None, bed)],
            "handoverAt": (h or {}).get("at"),
        }

    # admin
    return dict(_admin_view(), role=role, who=who)


def _sheet_count(h):
    """一张交接单上今天说了几条（只数口述条目，长期事实不算）。"""
    return len(h.get("items3") or [])


def coverage():
    """这一班交全了吗：谁有具名交接、谁只被一句「都正常」带过、谁一次都没提到。

    三段互斥，相加**等于名册在院人数**。于是所有不属于名册的床——已经转出的、
    或者交接单比名册老的——都不能算进这三段里，要单列成 `gone`（有单但人已不在
    名册）。否则色带会画到 100% 以外、数字加起来比「在院」还多。
    没提到就写「没提到」——不替护理员保证「她今天正常」。
    """
    names = {int(r["bed"]): (r.get("name") or "") for r in residents() if r.get("bed") is not None}
    named = set()
    blanket = set()
    gone = set()
    for h in today_handovers().values():
        bed = h.get("bed")
        if bed is not None:
            bed = int(bed)
            (named if bed in names else gone).add(bed)
        for b in (h.get("okNames") or []):
            if b is not None:
                b = int(b)
                if b in names:
                    blanket.add(b)
    blanket -= named
    named &= set(names)
    rest = sorted(b for b in names if b not in named and b not in blanket)
    total = len(names)
    return {
        # 今天有没有交接单。没有的时候「没提到」不是结论——那是还没开始交班。
        # 前端靠这个标记决定画色带还是写「还没有交接单」，别把 08:00 的空早班画成一屏红。
        "started": bool(today_handovers()),
        "total": total,
        "named": len(named), "namedBeds": sorted(named),
        "blanket": len(blanket), "blanketBeds": sorted(blanket),
        "unmentioned": len(rest), "unmentionedBeds": rest,
        # 有交接单、但人已经不在名册（转出/换床）。它们不进上面三段，单列出来。
        "gone": len(gone), "goneBeds": sorted(gone),
        "todoMissing": any(h.get("todoMissing") for h in today_handovers().values()),
    }


def changed_rows():
    """「有变化的人」的明细。已经不在名册的床不算——否则会出现「3 床 · 空名字」。"""
    out = []
    for bed in sorted(changed_beds()):
        name = resident_name(bed)
        if name:
            out.append({"bed": bed, "name": name})
    return out


def _admin_view():
    """院长端的视图正文。存档快照与实时看板共用这一份，免得两套口径。"""
    # 未闭合按最近更新排在前面：新的呼叫铃在最下面，等于让人往下找。
    # 同一秒里的多条用「后进来的在前」当次级键——ISO 只到秒，光比时间会退化成
    # 插入顺序（最先按的那条排最前），那正是要修的样子。
    opened_seq = [(i, o) for i, o in enumerate(STATE["open"]) if not o["closed"]]
    opened = [o for _, o in sorted(
        opened_seq, key=lambda pair: (pair[1].get("lastAt") or "", pair[0]), reverse=True)]
    closed_seq = [(i, o) for i, o in enumerate(STATE["open"]) if o["closed"]]
    closed = [o for _, o in sorted(
        closed_seq, key=lambda pair: (pair[1].get("closed_at") or "",
                                      pair[1].get("closed_seq") or 0, pair[0]), reverse=True)]
    conf = today_confirmed()
    rows = _handovers_rows()
    care_all = care_events()
    care = care_all[-60:]
    return {
        "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
        "todayKey": day_key(),
        "stats": {"residents": len(residents()), "beds": STATE.get("wardBeds"), "count": oral_count(),
                  "facts": fact_count(),
                  "open": len(opened), "confirmed": bool(conf),
                  "confirmedBy": conf.get("by"), "confirmedById": conf.get("byId"),
                  "confirmedAt": conf.get("at"), "seenItems": conf.get("seenItems")},
        # 有呼叫没人接、用药问题没确认：这是院长唯一需要立刻知道的数。
        "urgent": {"call": len([o for o in opened if o.get("kind") == "call"]),
                   "med": len([o for o in opened if o.get("kind") == "med"]),
                   "risk": len([o for o in opened if o.get("kind") == "risk"])},
        "open": opened,
        # 已经关掉的也要留在账上：院长要看的不是「关了」，是「怎么关的、谁关的」。
        "closed": [{"text": o.get("text"), "kind": o.get("kind"), "by": o.get("by"),
                    "byId": o.get("by_id"), "resolution": o.get("resolution"),
                    "at": o.get("closed_at"), "atLabel": o.get("closedLabel")}
                   for o in closed],
        "shifts": _shift_rows(),
        "doers": _doers(),
        # 回执：确认那一刻看到几条、现在几条。差额只算**当时那几张单**上多出来/少掉的
        # 条目；确认之后又交了下一位，那是新的一张单，不能算成「补进她看过的单里」。
        "confirm": _confirm_block(conf),
        # 改过的条目：谁改的、改前是什么。以前只在审计里，院长端看到的永远是改完的样子。
        # 只认「交接单：」这一种（真正的逐条修改）；「交接单补充：」是补录，另有出处。
        "revisions": [{"t": a.get("t"), "at": a.get("at"), "who": a.get("who"),
                       "byId": a.get("by_id"), "target": a.get("target"),
                       "before": a.get("before"), "after": a.get("after")}
                      for a in STATE["audit"]
                      if str(a.get("target") or "").startswith("交接单：")][-40:],
        # 覆盖：谁有具名交接、谁只被一句「都正常」带过、谁一次都没提到。
        "coverage": coverage(),
        "handovers": rows,
        "ward": {"beds": STATE.get("wardBeds"),
                 "changed": len(changed_rows()),
                 "pending": len(STATE["pending"]),
                 "records": len(care_all), "shiftResidents": len(residents())},
        # 四个数字背后的行：院长点开要能看到构成它的每一行。
        # 待核实只给床号、时刻、冲突点，不给老人原话——那是隔离区的东西。
        "changedList": changed_rows(),
        "pendingList": [{"bed": p.get("bed"), "at": p.get("t"), "conflict": p.get("conflict"),
                         "status": p.get("status")} for p in STATE["pending"]],
        "careList": [{"t": e.get("t"), "bed": e.get("bed"), "text": e.get("text")} for e in care],
        # 明细只发最近 60 条，但数字是总数：界面要写「最近 60 条，共 N 条」，
        # 不能让卡片写 80、点开只有 60。
        "careTotal": len(care_all),
        "careShown": len(care),
        # 按日期倒序的存档：出问题时从最近一天往回翻。snap 里是那天的原账，
        # 前端点开直接渲染它，不重算——查的是当时的记录，不是事后的结论。
        "archive": archive_list(),
    }


def _confirm_block(conf):
    """回执那一块：谁签的、看到几张单几条、现在多了什么。

    老数据没有 seenByBed（那时只记了总数），退回按总数算差额——这条兼容路径
    会分不清「补录」和「新交一位」，所以只用于老库。
    """
    if not conf:
        return {"by": None, "byId": None, "at": None, "seenItems": None, "count": 0,
                "seenBeds": [], "addedAfter": 0, "newBeds": 0, "legacy": False}
    seen_by_bed = conf.get("seenByBed") or {}
    count = oral_count()
    if seen_by_bed:
        added = 0
        for bed, was in seen_by_bed.items():
            h = today_handovers().get(str(bed))
            added += (_sheet_count(h) if h else 0) - int(was or 0)
        new_beds = len([1 for key, h in today_handovers().items()
                        if h.get("bed") is not None and str(key) not in seen_by_bed])
        legacy = False
    else:
        added = count - (conf.get("seenItems") or 0)
        new_beds = 0
        legacy = True
    return {"by": conf.get("by"), "byId": conf.get("byId"), "at": conf.get("at"),
            "seenItems": conf.get("seenItems"), "count": count,
            "seenBeds": conf.get("seenBeds") or [],
            "addedAfter": added, "newBeds": new_beds, "legacy": legacy}


def archive_day():
    """把「这一天」的账存一份；每次动作都重写当天这一份。

    只存渲染要用的东西（交接单、未闭合、已关闭、班次、回执），不做汇总、
    不做趋势：翻回来看到的是当时的记录，不是事后算出来的结论。
    换天之后旧的那天不再被写，等于自动冻结。
    """
    key = day_key()
    v = _admin_view()
    STATE.setdefault("archive", {})[key] = {
        "dateKey": key,
        "date": date_full(),
        "clock": stamp(),
        "stats": v["stats"],
        "urgent": v["urgent"],
        "coverage": v["coverage"],
        "confirm": v["confirm"],
        "revisions": v["revisions"],
        "shifts": v["shifts"],
        "handovers": v["handovers"],
        "open": v["open"],
        "ward": v["ward"],
        "doers": v.get("doers") or [],
        "closed": v.get("closed") or [],
    }


def _stale_today_snapshot(snap):
    """今天这一份，是不是旧口径写的。

    存档是动作之后冻结的快照，不重算——这是对的。但「今天」这一份例外：它还
    在长，每次动作都会被重写。于是有个历史问题：跨天换单修好之前写下的今天
    这一份，里面装着两天前那张单（count 也是那时候的 5）。修好之后看板说 0、
    往期说 5，同一屏两个数。

    判断不靠时间戳，靠内容：修好之后今天的账里只有今天的单，所以「今天这一份
    里出现了不是今天的单」就一定是旧口径写的。这种快照不拿来展示，也不删——
    下一个动作会把它按新口径重写。
    """
    today = day_key()
    for h in snap.get("handovers") or []:
        if _sheet_day(h) and _sheet_day(h) != today:
            return True
    return False


def archive_list():
    """按日期倒序的存档，今天这一份标「还在长」。"""
    today = day_key()
    out = []
    for k, s in sorted((STATE.get("archive") or {}).items(), reverse=True):
        # 今天这一份如果是旧口径写的，宁可不显示，也不拿它跟看板打架。
        if k == today and _stale_today_snapshot(s):
            continue
        out.append(dict(s, frozen=(k != today)))
    return out


def note_care(bed, text, kind, who):
    """护理员随手记一条护理记录。家属端的「今天怎么样」只从这里来。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("记录不能为空")
    if not resident_name(bed):
        raise ValueError("没有这位老人")
    kind = kind if kind in ("meal", "vital", "rest", "act", "talk", "observe") else "act"
    who_name, who_id = person(who)
    add_event("护理记录", text, "care:" + kind, bed=bed)
    add_audit(who_name, "护理记录 · %s" % resident_label(bed), "", text, "", by_id=who_id)


# ─────────────────────────── 动作分发 ───────────────────────────
def nurse_collect(bed, text, who):
    """主界面那条输入栏：护理员说一段，助手只做「收进来 + 拆成条目」。

    它不改交接单、不建风险、不替人下结论——只把原话落成一条护理记录，
    再把规则认出来的条目摆给护理员看一眼。不认识的部分原样留着，不猜。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("说一句再记")
    if len(text) > 200:
        text = text[:200]
    bed = bed or None
    if not bed:
        raise ValueError("先选是谁")
    if not resident_name(bed):
        raise ValueError("名册里没有 %d 床" % bed)
    who_name, who_id = person(who)
    got = engine.rule_extract(text) or {}
    items = []
    for a in got.get("anomalies") or []:
        items.append({"k": "异常", "t": a})
    if got.get("done"):
        items.append({"k": "已做", "t": got["done"]})
    if got.get("todo"):
        items.append({"k": "要你跟", "t": got["todo"]})
    tag = got.get("tag") or ""
    if tag:
        items.append({"k": "九防", "t": tag})
    if not items:
        items.append({"k": "原话", "t": text})
    kind = "observe" if tag else "act"
    note_care(bed, text, kind, who_name)
    # 正在交这一位时，顺手把条目放进四格，交接单能带上；没在交就不硬开一个会话。
    s = STATE["sessions"].get(str(bed))
    if s and s.get("draft"):
        sl = s.get("slots") or {}
        sl.setdefault("anomaly", [])
        for it in items:
            if it["k"] == "异常" and it["t"] not in sl["anomaly"]:
                sl["anomaly"].append(it["t"])
            if it["k"] == "要你跟" and not (sl.get("todo") or "").strip():
                sl["todo"] = it["t"]
    picked = {"bed": bed, "name": resident_name(bed), "at": clock.hhmm(tick()),
              "text": text, "items": items, "tag": tag}
    STATE["collect"] = picked
    return picked


def apply(role, who, action, payload, pre=None, bed=None, key=None):
    """who 可能是登录态里的身份 dict，也可能只是一个姓名。

    身份一律以传入的 who 为准，不采信 payload 里的 by——前端说「我是谁」不算数，
    登录态说才算数；工号也是从这条路上带进每一条记录的。测试和脚本可以只传
    姓名（那时工号为空），但绝不按姓名去猜工号。
    """
    by_name, by_id = person(who)
    if action == "nurse.say":
        nurse_say(payload.get("text"), ag=pre, who=who)
    elif action == "nurse.skip":
        nurse_skip()
    elif action == "nurse.next":
        nurse_next()
    elif action == "nurse.confirm":
        confirm_shift(payload.get("by") or who)
    elif action == "nurse.edit":
        edit_handover(int(payload.get("index", -1)), payload.get("text"), who=who)
    elif action == "nurse.note":
        note_care(payload.get("bed") or bed, payload.get("text"), payload.get("kind"), who)
    elif action == "nurse.record":
        nurse_collect(payload.get("bed") or bed, payload.get("text"), who)
    elif action == "elder.say":
        elder_say(payload.get("text"), bed=bed)
    elif action == "elder.call":
        elder_call(bed=bed)
    elif action == "relief.ask":
        relief_ask(payload.get("text"), by_name, key)
    elif action == "family.change":
        family_change(payload.get("raw"), bed, by_name)
    elif action == "family.open":
        family_state(bed)["open"] = bool(payload.get("open"))
    elif action == "family.undo":
        family_undo(bed, by_name)
    elif action == "family.resolve":
        family_resolve(int(payload.get("index", -1)), bool(payload.get("accept")),
                       payload.get("text"), bed)
    elif action == "open.close":
        close_open(payload.get("id"), payload.get("by") or who, payload.get("note"))
    # 先冻结当天这一份，再落库：存档没算出来就不该写进去。
    archive_day()
    memory.save(STATE)
    bump_rev()
