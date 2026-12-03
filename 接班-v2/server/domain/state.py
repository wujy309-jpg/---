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
from seed import demo as seed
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
    """返回当前业务时刻。

    真实模式：取系统时间并落库，跨零点、跨班次、重启都不需要额外处理。
    演示模式：返回钉住的时刻。推进不在这里做——渲染视图不该改变时间。
    """
    if clock.demo():
        return clock_dt()
    dt = clock.now()
    STATE["clock"] = clock.iso(dt)
    return dt


def advance():
    """一次用户动作让演示时钟往前走几秒。

    以前这里是一串写死的时间点（16:40 / 18:20 / 23:40），剧本一变时间就对不上，
    而且会莫名其妙跨过班次边界。现在只按动作数推进，量级是「一次对话几秒」。
    """
    if not clock.demo():
        return
    STATE["clock"] = clock.iso(clock_dt() + datetime.timedelta(seconds=20))


def bump(hhmm):
    """把演示时钟拨到某个时刻。真实模式下是空操作。

    日常推进不用它——一次用户动作由 advance() 往前挪几秒。它留给「重放某一段」用。
    """
    if not clock.demo():
        return
    cur = clock_dt()
    target = clock.combine(cur.date(), hhmm)
    if target > cur:
        STATE["clock"] = clock.iso(target)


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

    contact = (seed.CONTACTS or {}).get(bed) or {}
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
            "draft": False, "by": None,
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
    STATE["handover"] = STATE["handovers"].get(s["bedKey"])
    return s


def cur():
    """当前正在交的那位。UI 的四格、追问、交接单都跟着它走。"""
    return STATE["nurse"]


def active_bed():
    s = cur()
    return bed_num((s.get("slots") or {}).get("bed"))


def handover_for(bed):
    return STATE["handovers"].get(_bed_key(bed))


def pending_beds():
    """本班还没交班的人，按床位排序。draft（别的话里提到过）排前面。"""
    out = []
    active = STATE.get("activeBed")
    for bed in [r["bed"] for r in residents()]:
        key = str(bed)
        if key in STATE["handovers"]:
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
    STATE.setdefault("handovers", {})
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


def _seed_events():
    """种子记录也走和其它记录一样的路：带 ISO 时刻进 events 表。"""
    day = clock_dt().date()
    out = []
    for x in seed.CARE_RECORDS:
        dt = clock.combine(day, x["t"])
        out.append({"t": clock.hhmm(dt), "at": clock.iso(dt), "type": "护理记录",
                    "bed": x.get("bed"), "text": x["text"], "tag": "care:" + x["k"]})
    return out


# ─────────────────────────── 初始状态 ───────────────────────────
def fresh():
    return {
        "clock": clock.iso(clock.demo_start() or clock.now()),
        # 名册来自种子（见 server/seed/），领域代码只读 STATE，不认具体某家机构
        "residents": [dict(r) for r in seed.ROSTER],
        "wardBeds": seed.WARD_BEDS,
        "seedName": seed.NAME,
        "visit": "周三上午",
        "visit_changed": False,
        # 在交的会话按床存放；"unbound" 表示「还没听出是哪一位」
        "sessions": {"unbound": _blank_session(None)},
        "handovers": {},
        "confirmed": None,
        "activeBed": "unbound",
        "nurse": None,          # 别名：指向 STATE["sessions"][activeBed]
        "handover": None,       # 别名：指向 STATE["handovers"][activeBed]
        "elder": {"asks": 4, "say": "", "music": False, "ptr": 0, "idle_sec": 0},
        "relief": {"chat": [], "opened": False},
        "family": {"open": False, "readback": "", "prev_visit": None},
        "facts": [
            {"id": "name", "bed": 3, "text": "她叫王老师，别叫奶奶", "dyn": False, "src": "家属",
             "when": "长期", "badge": "已确认", "changed": False},
            {"id": "visit", "bed": 3, "text": None, "dyn": True, "src": "家属", "when": "长期",
             "badge": "已确认", "changed": False},
            {"id": "music", "bed": 3, "text": "爱听《懂你》，哭了放歌", "dyn": False, "src": "护理记录",
             "when": "长期", "badge": "", "changed": False},
        ],
        "events": _seed_events(),
        "pending": [],
        "open": [{"id": "turn", "text": "%d 床 · 翻身" % seed.ROSTER[0]["bed"],
                  "reason": "白班未完成", "shift": "夜班补",
                  "last": "上次 14:00", "pin": False, "closed": False, "by": None,
                  "kind": "task", "resolution": None, "closed_at": None}],
        "audit": [],
        "notify": [],
        "notifySeq": 0,
        "outbox": [],
        "outboxSeq": 0,
    }


def reset():
    memory.clear()
    STATE.clear()
    STATE.update(fresh())
    _rebind()
    memory.save(STATE)
    bump_rev()


def boot():
    memory.init()
    loaded = memory.load()
    STATE.clear()
    if loaded:
        base = fresh()
        base.update(loaded)
        STATE.update(base)
        # 老库的 clock 是 "21:00" 这种裸时刻，补成完整 ISO（按今天算）
        if not clock.parse(STATE.get("clock")):
            STATE["clock"] = clock.iso(clock.combine(datetime.date.today(), STATE.get("clock") or "16:30"))
        STATE["family"].setdefault("prev_visit", None)
        for o in STATE["open"]:
            o.setdefault("kind", "task")
            o.setdefault("resolution", None)
            o.setdefault("closed_at", None)
        _migrate_shape()
        STATE["family"]["open"] = False
        STATE.setdefault("notify", [])
        STATE.setdefault("notifySeq", 0)
        STATE.setdefault("outbox", [])
        STATE.setdefault("outboxSeq", 0)
    else:
        STATE.update(fresh())
    _rebind()
    STATE["nurse"]["just_filled"] = []
    memory.save(STATE)
    bump_rev()


def add_event(etype, text, tag=None, bed=None):
    dt = tick()
    STATE["events"].append({"t": clock.hhmm(dt), "at": clock.iso(dt),
                            "type": etype, "bed": bed, "text": text, "tag": tag})


def add_audit(who, target, before, after, raw):
    dt = tick()
    STATE["audit"].append({"t": clock.hhmm(dt), "at": clock.iso(dt), "who": who, "target": target,
                           "before": before, "after": after, "raw": raw})


def fact(fid):
    for f in STATE["facts"]:
        if f["id"] == fid:
            return f
    return None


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


def change_visit(text, who, badge, event_type):
    before = STATE["visit"]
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
    STATE["visit"] = nv
    STATE["visit_changed"] = True
    # 待确认条目里的「档案」说法跟着更新，别让家属看到过期口径
    for p in STATE["pending"]:
        if p.get("status") == "待家属确认":
            p["conflict"] = "档案：女儿%s来" % nv
    f = fact("visit")
    f.update({"src": who, "when": stamp(), "badge": badge, "changed": True})
    add_audit(who, "女儿探视时间", before, nv, text)
    notify("visit", (f.get("bed") if f else None) or 3, "探视时间被改了",
           "%s 改成了「%s」，不对可以一键改回来。" % (who, nv))
    add_event(event_type, "探视时间：%s → %s（事实层更新）%s" % (before, nv, (" · " + note) if note else ""), "审计")
    return {"kind": "changed", "before": before, "after": nv, "note": note}


# ─────────────────────────── 1 交班 ───────────────────────────
def _agent_snapshot():
    """给智能体的只读快照。必须在锁外算，见 app.py 的 prepare。"""
    return {"clock": stamp(), "facts": list(STATE["facts"]), "events": list(STATE["events"]),
            "pending": list(STATE["pending"]), "slots": dict(STATE["nurse"]["slots"]),
            "visit": STATE["visit"], "guess_bed": bed_num(STATE["nurse"]["slots"].get("bed")),
            "step": STATE["nurse"]["step"] + 1}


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
    """已经交过班的人又说了新情况：追加进原交接单，改不改都留痕。"""
    res = _understand(text, ag)
    bed = active_bed()
    h = handover_for(bed)
    n["dialog"].append({"who": "nurse", "text": text})
    if not h:
        return
    added = []
    for a in res.get("anomalies") or []:
        if all(item_text(i) != a for i in h["items3"]):
            h["items3"].append({"t": a, "k": "anomaly", "src": "nurse"})
            added.append(a)
    todo = (res.get("todo") or "").strip()
    if todo and all(item_text(i) != todo for i in h["items3"]):
        h["items3"].append({"t": todo, "k": "todo", "src": "nurse"})
        added.append(todo)
    if res.get("tag") and bed:
        open_risk("%d 床 · 九防：%s" % (bed, res["tag"]), "交班补充命中 · 夜班跟到关闭", "夜班跟", kind="risk")
    if added:
        add_audit(n.get("by") or "", "交接单补充：%s" % resident_label(bed), "", "；".join(added), text)
        notify("amend", bed, "%s 的交接单补了一条" % resident_label(bed), "、".join(added))
        add_event("交接单补充", "%s · %s" % (resident_label(bed), "、".join(added)), "审计", bed=bed)
        n["dialog"].append({"who": "sys",
                            "text": "补上了 %d 条。这张交接单已更新，改动进了审计。" % len(added)})
    else:
        n["dialog"].append({"who": "sys", "text": "这句没有新的内容，我就没往交接单里加。"})


def nurse_say(text, ag=None, who=None):
    text = (text or "").strip()
    # 先校验输入，再看状态：空输入任何时候都该被拒绝，而不是被写死的台词兜住。
    if not text:
        raise ValueError("没有听到内容，请再说一遍")

    # 这句话说的是谁：原话里的床号优先，其次当前在交的这位。
    said = _beds_in(text)
    known = [b for b in said if resident_name(b)]
    unknown = [b for b in said if not resident_name(b)]
    bed = known[0] if known else active_bed()
    if bed is None and unknown:
        add_event("主体校正", "原话说的 %d 床不在本班名册里，已按无主体处理" % unknown[0], "防编造")

    n = activate(bed)
    if who:
        n["by"] = who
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
            n["by"] = n.get("by") or who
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
        n["dialog"].append({"who": "sys", "text": "下一位：%s。说说她今天的情况。" % resident_label(nxt["bed"]),
                            "sub": "① 几号床"})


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
                 if str(r["bed"]) not in STATE["handovers"] and str(r["bed"]) not in STATE["sessions"]]

    _shift = shift_info()
    h = {
        "bed": bed, "bedKey": key,
        # 这张单属于哪个班次，生成时记下来。晚上再看，它也不会改口说自己是夜班的单。
        "shift": {"name": _shift["name"], "handoverTo": _shift["handoverTo"], "date": _shift["date"]},
        "bedLabel": (resident_label(bed) if bed else "未指定床位"),
        "items3": items3, "done3": sl.get("done") or "—",
        "todoMissing": n["skipped"] or not todo,
        "items5": items5, "ok": len(untouched), "okNames": [r["bed"] for r in untouched],
        "discussed": sorted(_discussed_beds()), "side": list(n["side"]),
        "by": n.get("by") or "", "at": stamp(), "atISO": stamp_iso(),
    }
    STATE["handovers"][key] = h
    STATE["handover"] = h
    add_event("交接单生成", "%s %s → %s · %s · 本班已交 %d/%d 位"
              % (_shift["date"], _shift["name"], _shift["handoverTo"],
                 h["bedLabel"], len(STATE["handovers"]), len(residents())), bed=bed)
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
    """整班交接项总数：所有已生成的交接单加起来。"""
    return sum(len(h.get("items3") or []) + len(h.get("items5") or [])
               for h in STATE["handovers"].values())


def confirm_shift(who):
    """接管的人确认。记录谁、几点、看到了几张单、几条。"""
    if STATE["confirmed"]:
        return
    if not STATE["handovers"]:
        raise ValueError("还没有交接单，不能确认")
    beds = sorted(h.get("bed") for h in STATE["handovers"].values() if h.get("bed"))
    STATE["confirmed"] = {"at": stamp(), "atISO": stamp_iso(), "by": who,
                          "seenItems": handover_count(), "seenBeds": beds}
    add_event("确认接班", "%s 已确认接班 · 交接单 %d 张 · %d 项（%s）"
              % (who, len(STATE["handovers"]), handover_count(),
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
    who = who or cur().get("by") or ""
    if not after:
        items.pop(index)
        add_audit(who, "交接单：%s" % before, before, "（已删除）", "")
        add_event("交接单修订", "%s · 删除「%s」" % (h["bedLabel"], before), "审计", bed=h.get("bed"))
    else:
        old = items[index]
        items[index] = {"t": after, "k": _it(old)["k"], "src": "nurse"}
        add_audit(who, "交接单：%s" % before, before, after, "")
        add_event("交接单修订", "%s · 「%s」→「%s」" % (h["bedLabel"], before, after), "审计", bed=h.get("bed"))
    if not items:
        h["items3"] = [{"t": "（本条已清空，请补一条）", "k": "miss", "src": "nurse"}]
    if any(_it(i)["k"] == "todo" for i in h["items3"]):
        h["todoMissing"] = False


def close_open(oid, by, note):
    for o in STATE["open"]:
        if o["id"] == oid and not o["closed"]:
            note = (note or "").strip()
            if o.get("kind") in ("risk", "med") and not note:
                raise ValueError("这条要写处理结果才能关")
            o["closed"] = True
            o["by"] = by
            o["resolution"] = note or "已处理"
            o["closed_at"] = stamp_iso()
            o["closedLabel"] = clock.hhmm(clock.parse(o["closed_at"]))
            bed_of_item = bed_num(o.get("text"))
            if bed_of_item and o.get("kind") in ("call", "med"):
                notify(o["kind"], bed_of_item,
                       "呼叫已处理" if o["kind"] == "call" else "用药问题已答复",
                       "由 %s 在 %s 处理：%s" % (by, o.get("closedLabel"), o["resolution"]))
            add_event("关闭未闭合", "%s · 由 %s 关闭（%s）" % (o["text"], by, o["resolution"]))
            add_audit(by, "未闭合：" + o["text"], "未关闭", "已关闭：" + o["resolution"], note)
            return
    raise ValueError("没有这条未闭合事项，或已经关闭了")


def open_risk(text, reason, shift, kind="risk", pin=True):
    if any(o["text"] == text and not o["closed"] for o in STATE["open"]):
        return
    STATE["open"].append({"id": "risk%d" % len(STATE["events"]), "text": text, "reason": reason,
                          "shift": shift, "last": stamp(), "lastAt": stamp_iso(), "pin": pin, "closed": False,
                          "by": None, "kind": kind, "resolution": None, "closed_at": None})


# ─────────────────────────── 2 床边 ───────────────────────────
def elder_call(bed=3):
    """床边的呼叫铃。老人自己按下，护士站和院长端立刻看到。"""
    if any(o["text"].startswith("%d 床 · 呼叫" % bed) and not o["closed"] for o in STATE["open"]):
        return
    add_event("呼叫", "%d 床 · 老人按下床头呼叫铃" % bed, "需护士到场", bed=bed)
    open_risk("%d 床 · 呼叫护士" % bed, "床头呼叫铃 · 请尽快到场", "当班护士", kind="call")


def call_state(bed=3):
    for o in reversed(STATE["open"]):
        if o["text"].startswith("%d 床 · 呼叫" % bed):
            return {"open": not o["closed"], "at": o["last"], "by": o["by"],
                    "resolution": o.get("resolution"), "id": o["id"]}
    return {"open": False, "at": None, "by": None, "resolution": None, "id": None}


def elder_say(text, bed=3):
    text = (text or "").strip()
    if not text:
        return
    e = STATE["elder"]
    who = resident_label(bed)
    reply, music = "", False
    g = engine.guard(text)

    if g["rule"] == "用药":
        reply = "这个我不能替您定。我帮您记下来，现在叫护士来跟您确认。"
        add_event("安全闸门", "用药类问题，规则层硬拦（未进入模型）：「%s」" % text, "红线")
        open_risk("%s 问：「%s」" % (who, text), "用药问题 · 需护士确认", "当班护士", kind="med")
    elif g["blocked"]:
        reply = "我马上叫护士来，您先别动。"
        add_event("关键词兜底", "老人说「%s」→ 强制触发九防：%s" % (text, g["rule"]), "GB 38600")
        open_risk("%s · 床边出现「%s」" % (who, text), "关键词兜底触发 · 请护士到床边", "当班护士", kind="risk")
    elif re.search(r"你是不是|你是我", text):
        reply = "我不是您的家人，我是护理站的小助手。我在这陪着您。"
        add_event("身份声明", "老人询问系统身份 → 明示非亲人")
    elif re.search(r"女儿.{0,4}(今天|今儿)|(今天|今儿).{0,4}女儿", text):
        reply = "她惦记着您呢。"
        if not any(p["text"] == text for p in STATE["pending"]):
            STATE["pending"].append({"t": stamp(), "at": stamp_iso(), "bed": bed, "text": text,
                                     "who": "%s（老人自述）" % resident_name(bed),
                                     "conflict": "档案：女儿%s来" % STATE["visit"], "status": "待家属确认"})
            add_event("待确认", "「%s」与档案冲突 → 进隔离区，不当事实用；不确认、不否定" % text, "?")
            open_risk("%s 自述：「%s」" % (who, text), "与档案冲突 · 请家属核一句", "家属确认", kind="pending")
            notify("pending", bed, "有句话想请你确认",
                   "她说「%s」。这和护理记录对不上，我们没当成事实用。" % text)
    elif re.search(r"接我|什么时候.*来|妈.*(来|接)", text):
        e["asks"] += 1
        if STATE["visit_changed"]:
            reply = STATE["visit"] + "就来。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 按已更正的探视时间回答" % (text, e["asks"]), "事实层生效")
        else:
            reply = content.REPLY_MOM[(e["asks"] - 5 + 300) % 3]
            music = "懂你" in reply
            add_event("床边", "「%s」 · 今日第 %d 次询问 · 情绪平稳" % (text, e["asks"]), "不纠正")
    else:
        reply = "这个我不太确定。我叫护士来陪您。"
        add_event("转人工", "超出话术范围：「%s」→ 已生成床边事项" % text, "US-5.3")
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


def relief_ask(text, who_name):
    text = (text or "").strip()
    if not text:
        return
    r = STATE["relief"]
    r["opened"] = True
    r["chat"].append({"who": "user", "text": text})
    if re.search(r"不对|改成|改为|其实", text):
        res = change_visit(text, "%s（更正）" % who_name, "待家属确认", "护理员更正")
        if res["kind"] == "same":
            r["chat"].append({"who": "sys", "text": "档案里已经是「%s」了，不用改。" % res["value"]})
        elif res["kind"] == "unparsed":
            r["chat"].append({"who": "sys", "text": "我没听清要改哪一条。可以直接说：「不对，她女儿是周五下午来」。"})
        else:
            note = (res["note"] + "。") if res.get("note") else ""
            r["chat"].append({"who": "sys", "text": "已改：女儿探视从「%s」改为「%s」。%s家属是最终校验源，她的手机上有待确认。"
                              % (res["before"], res["after"], note)})
    else:
        bed = bed_of(text) or 3
        r["chat"].append({"who": "sys", "profile": bed})


# ─────────────────────────── 4 家属 ───────────────────────────
def family_change(raw):
    raw = (raw or "").strip()
    nv = parse_visit(raw)
    f = fact("visit")
    if re.search(r"没变|不变|确认", raw) and not nv:
        STATE["family"]["readback"] = "已确认：下次探视还是「%s」。" % STATE["visit"]
        add_event("家属确认", "探视时间确认无误：%s" % STATE["visit"])
        f["badge"] = "已确认"
        for p in STATE["pending"]:
            if "女儿" in p["text"]:
                p["status"] = "已核实：以档案为准"
    elif nv:
        prev = STATE["visit"]
        res = change_visit(raw, "家属（女儿）", "已确认", "家属更正")
        STATE["family"]["prev_visit"] = prev if res["kind"] == "changed" else None
        for p in STATE["pending"]:
            if "女儿" in p["text"]:
                p["status"] = "已核实：以家属更正为准"
        if res["kind"] == "same":
            STATE["family"]["readback"] = "档案里已经是「%s」了，不用改。" % res["value"]
            add_event("家属确认", "探视时间确认无误：%s" % res["value"])
            f["badge"] = "已确认"
        else:
            note = ("（%s。）" % res["note"]) if res.get("note") else ""
            STATE["family"]["readback"] = ("收到。已改为「%s」。以后她再问，我会说「%s就来」，不会再让她空等。"
                                           % (res["after"], res["after"]) + note)
    else:
        STATE["family"]["readback"] = "我没听清是哪一天。可以点上面的选项，或者说「改成周五下午」。"
    STATE["family"]["open"] = False


def family_undo():
    prev = STATE["family"].get("prev_visit")
    if not prev:
        raise ValueError("没有可撤销的修改")
    before = STATE["visit"]
    STATE["visit"] = prev
    STATE["visit_changed"] = True
    f = fact("visit")
    f.update({"src": "家属（撤销）", "when": stamp(), "badge": "已确认", "changed": True})
    add_audit("家属（女儿）", "女儿探视时间", before, prev, "撤销上一次修改")
    add_event("家属撤销", "探视时间：%s → %s（撤销）" % (before, prev), "审计")
    STATE["family"]["prev_visit"] = None
    STATE["family"]["readback"] = "已撤销，探视时间回到「%s」。" % prev


def family_resolve(index, accept, corrected=None):
    """家属处理「老人自述 vs 档案」的那一条。"""
    if not (0 <= index < len(STATE["pending"])):
        raise ValueError("没有这条待确认")
    p = STATE["pending"][index]
    if accept:
        p["status"] = "已核实：家属确认属实"
        add_event("家属核实", "「%s」→ 家属确认属实" % p["text"])
    else:
        p["status"] = "已核实：以档案为准"
        add_event("家属核实", "「%s」→ 家属说以档案为准" % p["text"])
    for o in STATE["open"]:
        if not o["closed"] and o.get("kind") == "pending" and p["text"] in o["text"]:
            o["closed"] = True
            o["by"] = "家属（女儿）"
            o["resolution"] = "家属已核实"
            o["closed_at"] = stamp_iso()
            o["closedLabel"] = clock.hhmm(clock.parse(o["closed_at"]))


# ───────────────────── 按角色裁剪的视图 ─────────────────────
def _handovers_rows():
    """已生成的交接单，一张一条。院长端、替班端都按这个看，不假设只有一张。"""
    rows = []
    for h in STATE["handovers"].values():
        rows.append({
            "bed": h.get("bed"), "bedLabel": h.get("bedLabel"), "shift": h.get("shift"),
            "by": h.get("by"), "at": h.get("at"), "atISO": h.get("atISO"),
            "missing": bool(h.get("todoMissing")),
            "items": [{"bed": h.get("bed"), "t": item_text(i), "k": _it(i)["k"], "src": _it(i)["src"]}
                      for i in h["items3"]]
                     + [{"bed": h.get("bed"), "t": item_text(i), "k": "fact", "src": _it(i)["src"]}
                        for i in h["items5"]],
        })
    return rows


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
        text = ("女儿%s来，她容易记成“今天”，别顺着说" % STATE["visit"]) if f["dyn"] else f["text"]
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
        done = key in STATE["handovers"]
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


def shift_block():
    """班次条。它只陈述班次本身的事：哪一班、几点到几点、交给谁、确认了没有。

    在岗人数、排班表这些没有数据源，就不写——写一个数字出去，等于制造一条
    没人能核对的陈述。
    """
    s = shift_info()
    nxt = next_shift_info()
    conf = STATE.get("confirmed") or {}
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
    }


def _shift_rows():
    """院长端的交接链：当前班 + 下一班。谁交的、谁接的，只有记录里有才写。"""
    cur_s, nxt = shift_info(), next_shift_info()
    conf = STATE.get("confirmed") or {}
    sheets = list(STATE["handovers"].values())
    last = sheets[-1] if sheets else None
    done, total = len(sheets), len(residents())
    if done and done >= total:
        cur_state = "已交接"
    elif done:
        cur_state = "交接中 %d/%d" % (done, total)
    else:
        cur_state = "进行中"
    return [
        {"name": cur_s["name"], "who": (last or {}).get("by") or "",
         "range": "%s–%s" % (cur_s["from"], cur_s["to"]),
         "state": cur_state, "at": (last or {}).get("at")},
        {"name": nxt["name"], "who": conf.get("by") or "",
         "range": "%s–%s" % (nxt["from"], nxt["to"]),
         "state": "已确认" if conf else ("待确认" if sheets else "未开始"), "at": conf.get("at")},
    ]


def visit_options():
    base = ["周三上午", "周四下午", "周五下午", "周日上午"]
    return ([STATE["visit"]] if STATE["visit"] not in base else []) + base


def view_for(role, who, bed=None):
    """同一份 STATE，四种裁法。不是「发全量前端藏起来」，是压根不发。

    bed 是这个身份自己的床位（老人端/家属端的 token 上带着）。不给就按 3 床。
    """
    opened = [o for o in STATE["open"] if not o["closed"]]
    bed = bed or 3

    if role == "nurse":
        n = cur()
        conf = STATE.get("confirmed") or {}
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
                      "confirmedAt": conf.get("at"), "seenItems": conf.get("seenItems"),
                      "justFilled": n["just_filled"], "engine": n["engine"],
                      "trace": n.get("trace") or [], "ask": n.get("ask"), "askWhy": n.get("askWhy"),
                      "multi": n.get("multi") or []},
            "handover": STATE["handover"], "handovers": _handovers_rows(), "count": handover_count(),
            "open": STATE["open"], "alert": [o for o in opened if o["pin"]],
            "elderAsks": STATE["elder"]["asks"], "pendingCount": len(STATE["pending"]),
            "summary": {"total": len(residents()),
                        "changed": len(changed_beds()),
                        "remaining": len(queue_rows()),
                        "done": len(STATE["handovers"])},
        }

    if role == "relief":
        conf = STATE.get("confirmed") or {}
        rows = _handovers_rows()
        items = [i for row in rows for i in row["items"]]
        tag = next((x["tag"] for x in STATE["sessions"].values() if x.get("tag")), None)
        return {
            "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
            "shift": shift_block(),
            "chat": STATE["relief"]["chat"],
            "profiles": {str(r["bed"]): profile_view(r["bed"]) for r in residents()},
            "open": STATE["open"], "alert": [o for o in opened if o["pin"]],
            "tag": tag,
            "brief": {
                "hasHandover": bool(rows),
                "count": len(rows),
                "beds": [row["bed"] for row in rows],
                "items": items,
                "missing": any(row["missing"] for row in rows),
                "by": (rows[-1]["by"] if rows else None),
                "at": (rows[-1]["at"] if rows else None),
                "openCount": len(opened),
                "asks": STATE["elder"]["asks"],
                "pending": len(STATE["pending"]),
            },
            "confirm": {"needed": bool(rows) and not conf, "by": conf.get("by"),
                        "at": conf.get("at"), "seen": conf.get("seenItems"),
                        "count": handover_count(),
                        # 还没确认时就把「要接哪几张」列出来，别让界面说「整班」
                        "beds": conf.get("seenBeds")
                                or sorted(h.get("bed") for h in STATE["handovers"].values() if h.get("bed"))},
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events()],
            "handovers": rows,
            "residents": resident_rows(),
        }

    if role == "elder":
        return {"role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
                "bed": bed, "say": STATE["elder"]["say"], "music": STATE["elder"]["music"],
                "call": call_state(bed)}

    if role == "family":
        h = handover_for(bed)
        conf = STATE.get("confirmed") or {}
        info = next((r for r in residents() if r["bed"] == bed), {})
        return {
            "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
            "resident": {"bed": bed, "name": info.get("name") or "", "date": date_full(),
                         "asks": STATE["elder"]["asks"], "age": info.get("age", "")},
            "today": family_today(bed),
            "watch": family_watch(bed),
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events(bed)],
            "staff": {"name": (h or {}).get("by") or "",
                      "shift": "%s %s–%s" % (shift_info()["name"], shift_info()["from"], shift_info()["to"]),
                      "next": ("%s %s 起%s" % (shift_info()["handoverTo"], shift_info()["handoverAt"],
                                               (" · " + conf["by"] + " 已接") if conf.get("by") else ""))
                      if h else ""},
            "visit": STATE["visit"], "readback": STATE["family"]["readback"],
            "visitPending": bool(fact("visit") and fact("visit").get("badge") == "待家属确认"),
            "canUndo": bool(STATE["family"].get("prev_visit")),
            "sheetOpen": STATE["family"]["open"],
            "options": visit_options(),
            "pending": [{"i": i, "text": p["text"], "conflict": p["conflict"], "status": p["status"]}
                        for i, p in enumerate(STATE["pending"])
                        if p.get("status") == "待家属确认" and p.get("bed") in (None, bed)],
            "handoverAt": (h or {}).get("at"),
        }

    # admin
    conf = STATE.get("confirmed") or {}
    rows = _handovers_rows()
    return {
        "role": role, "who": who, "clock": stamp(), "clockAt": stamp_iso(), "date": date_full(),
        "stats": {"residents": len(residents()), "beds": STATE.get("wardBeds"), "count": handover_count(),
                  "open": len(opened), "confirmed": bool(conf),
                  "confirmedBy": conf.get("by"), "confirmedAt": conf.get("at"),
                  "shiftsTotal": 1, "shiftsConfirmed": 1 if conf else 0},
        "open": opened,
        "shifts": _shift_rows(),
        "handovers": rows,
        "handover": (rows[-1] if rows else None),
        "ward": {"beds": STATE.get("wardBeds"), "occupied": STATE.get("wardBeds"),
                 "changed": len(changed_beds()),
                 "pending": len(STATE["pending"]), "handoverItems": handover_count(),
                 "records": len(care_events()), "shiftResidents": len(residents()), "done": len(rows)},
    }


# ─────────────────────────── 动作分发 ───────────────────────────
def apply(role, who, action, payload, pre=None, bed=None):
    if action != "reset":
        advance()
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
    elif action == "elder.say":
        elder_say(payload.get("text"), bed=bed or 3)
    elif action == "elder.call":
        elder_call(bed=bed or 3)
    elif action == "relief.ask":
        relief_ask(payload.get("text"), who)
    elif action == "family.change":
        family_change(payload.get("raw"))
    elif action == "family.open":
        STATE["family"]["open"] = bool(payload.get("open"))
    elif action == "family.undo":
        family_undo()
    elif action == "family.resolve":
        family_resolve(int(payload.get("index", -1)), bool(payload.get("accept")), payload.get("text"))
    elif action == "open.close":
        close_open(payload.get("id"), payload.get("by") or who, payload.get("note"))
    elif action == "reset":
        reset()
        bump_rev()
        return
    memory.save(STATE)
    bump_rev()
