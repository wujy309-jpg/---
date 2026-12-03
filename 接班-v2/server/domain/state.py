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
import os
import re

from . import engine
from . import memory
from . import agent

DAY = {"一": "周一", "二": "周二", "三": "周三", "四": "周四", "五": "周五", "六": "周六", "日": "周日", "天": "周日"}
PERIOD = re.compile(r"(上午|下午|晚上)$")

NURSE_SAY = [
    "三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。",
    "更黄就叫护士。",
    "正常。",
]
REPLY_MOM = [
    "您等得着急了。我陪您坐会儿好不好？",
    "我在呢。您先喝点水，我给您放《懂你》好不好？",
    "我陪着您。我们再听一遍《懂你》好不好？",
]
# 没有配语音时，老人端点一下「按住说话」就按顺序说这几句——
# 顺序是对着《模拟验收脚本》排的：第 2 幕两次、第 3 幕一次、第 5 幕一次。
# 第 4 句必须是「我妈什么时候来接我？」，否则最后一幕会落到「女儿今天来」那条隔离区分支上。
ELDER_SCRIPT = ["我妈怎么还不来接我？", "我妈怎么还不来接我？", "我今天能吃两片吗？",
                "我妈什么时候来接我？", "我女儿今天来接我"]

# 本班 6 位老人。名册是「本班」的，不是「全院」的。
RESIDENTS = [
    {"bed": 3, "name": "王秀兰", "age": 86, "tag": "阿尔茨海默病中期"},
    {"bed": 4, "name": "陈桂兰", "age": 81, "tag": "高血压"},
    {"bed": 5, "name": "刘秀英", "age": 79, "tag": "2 型糖尿病"},
    {"bed": 6, "name": "赵秀芝", "age": 88, "tag": "长期卧床"},
    {"bed": 7, "name": "孙尽忠", "age": 84, "tag": "髋关节术后"},
    {"bed": 8, "name": "周玉梅", "age": 76, "tag": "轻度认知障碍"},
]
WARD_BEDS = 32          # 全院床位。名册只有本班 6 位——两个数不是一回事，界面上分开写。

# 演示日：默认取真实日期，需要固定某天时用 JB_DAY=2026-12-13
def _demo_date():
    raw = os.environ.get("JB_DAY")
    if raw:
        try:
            return datetime.date.fromisoformat(raw)
        except ValueError:
            pass
    return datetime.date.today()


TODAY = _demo_date()
_WD = "一二三四五六日"
DATE_SHORT = "%d/%d" % (TODAY.month, TODAY.day)
DATE_LONG = "%d 月 %d 日" % (TODAY.month, TODAY.day)
DATE_FULL = "%s 星期%s" % (DATE_LONG, _WD[TODAY.weekday()])

# 一个班不止一个人。这份是排班表：工号、姓名、岗位、有没有系统账号。
# 「在岗几个人」从这里数，不再写死；院长点开班次看到的就是这几个人。
#
# 工号是身份，姓名只是显示。同名在两个班都有并不稀奇（一层楼两个「李秀莲」很正常），
# 所以每条动作都记 by_id：姓名撞了，工号不会。
# 只有带 account 的两位能登录（nurse-li / relief-zhou），其余几位系统记不到动作——
# 界面如实写「本系统没有账号」，不替这个人编一条记录。
STAFF = {
    "白班": [
        {"id": "HL-0731", "name": "李秀莲", "role": "主班护理员", "account": "nurse-li"},
        {"id": "HL-0744", "name": "张凤兰", "role": "责任护理员"},
        {"id": "HL-0758", "name": "王建国", "role": "护理员"},
    ],
    "夜班": [
        {"id": "HL-0812", "name": "小周", "role": "夜班护理员", "account": "relief-zhou"},
        {"id": "HL-0826", "name": "陈玉梅", "role": "护理员"},
    ],
}


def staff_id(name):
    """按姓名反查工号。全表唯一才返回，同名返回 None——宁可不知道，也不张冠李戴。"""
    hits = [m["id"] for members in STAFF.values() for m in members if m["name"] == name]
    return hits[0] if len(hits) == 1 else None


def person(who):
    """把「谁」统一成 (姓名, 工号)。

    who 可能是姓名（测试、旧记录、内部调用），也可能是 token 解析出来的
    {role, id, name, ...}。带工号时以工号为准；只有姓名时按排班表反查，
    同名反查不到就留空——空着比认错人强。
    """
    if isinstance(who, dict):
        name = (who.get("name") or "").strip()
        return name, (who.get("id") or staff_id(name))
    name = str(who or "").strip()
    return name, staff_id(name)


def same_person(m, rec_name, rec_id):
    """这条记录是不是这个人做的：两边都有工号就比工号，否则才比姓名。"""
    if m.get("id") and rec_id:
        return m["id"] == rec_id
    return m.get("name") == rec_name

# 两班对半：白班 07:00–19:00，夜班 19:00–次日 07:00。
# 交班点在 19:00，所以演示时钟从 18:50 起——她还没下班，交接单在 19:00 前生成。
SHIFT = {"date": DATE_SHORT, "name": "白班", "from": "07:00", "to": "19:00",
         "staff": "李秀莲", "on_duty": len(STAFF["白班"]),
         "handover_to": "夜班", "handover_at": "19:00"}

# 今日已经发生的事 —— 这是演示用的**种子记录**，进 events 表，走和其它记录一样的路。
# 不再由视图层直接吐给家属端。
SEED_CARE = [
    {"t": "07:20", "text": "早饭吃了一碗粥、半个馒头", "k": "meal"},
    {"t": "09:10", "text": "量血压 138/82，比昨天稳", "k": "vital"},
    {"t": "10:00", "text": "跟着做手指操，中途走开两次", "k": "act"},
    {"t": "12:30", "text": "午睡 40 分钟", "k": "rest"},
    {"t": "15:40", "text": "在走廊走了两圈，没要扶", "k": "act"},
    {"t": "16:20", "text": "问了四次「我妈什么时候来接我」", "k": "talk"},
]

STATE = {}


def _seed_events():
    return [{"t": x["t"], "type": "护理记录", "text": x["text"], "tag": "care:" + x["k"]} for x in SEED_CARE]


# ─────────────────────────── 初始状态 ───────────────────────────
def fresh():
    return {
        "clock": "18:50",
        "visit": "周三上午",
        "visit_changed": False,
        "nurse": {"step": 0, "dialog": [], "slots": {"bed": None, "anomaly": [], "done": None, "todo": None},
                  "tag": None, "gate": False, "side": [], "skipped": False, "sheet": False,
                  "confirmed": None, "confirmedBy": None, "seenItems": None,
                  "just_filled": [], "engine": None, "suggestion": None,
                  "trace": [], "ask": None, "askWhy": None, "multi": [],
                  # 交班后对「其余几位」的处理：逐个核对 = checked，补录 = extra
                  "checked": [], "extra": []},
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
        # 按日期存档的账本快照。键是 ISO 日期，值是「那一天原样长什么样」。
        # 当天随时刷新；换天后自动冻结，谁也不能再改那一天。
        "archive": {},
        "pending": [],
        "open": [{"id": "turn", "text": "3 床 · 翻身", "reason": "白班未完成", "shift": "夜班补",
                  "last": "上次 14:00", "created": None, "pin": False, "closed": False, "by": None,
                  "kind": "task", "resolution": None, "closed_at": None}],
        "audit": [],
        "handover": None,
    }


def reset():
    memory.clear()
    STATE.clear()
    STATE.update(fresh())
    memory.save(STATE)


def boot():
    memory.init()
    loaded = memory.load()
    STATE.clear()
    if loaded:
        base = fresh()
        base.update(loaded)
        STATE.update(base)
        # 兼容老库：补齐新字段
        n = STATE["nurse"]
        n.setdefault("confirmedBy", None)
        n.setdefault("seenItems", None)
        n.setdefault("multi", [])
        n.setdefault("checked", [])
        n.setdefault("extra", [])
        STATE["family"].setdefault("prev_visit", None)
        for o in STATE["open"]:
            o.setdefault("kind", "task")
            o.setdefault("resolution", None)
            o.setdefault("closed_at", None)
            o.setdefault("created", None)
        STATE["nurse"]["just_filled"] = []
        STATE["family"]["open"] = False
    else:
        STATE.update(fresh())
        memory.save(STATE)


def bump(t):
    if t > STATE["clock"]:
        STATE["clock"] = t


def add_event(etype, text, tag=None):
    STATE["events"].append({"t": STATE["clock"], "type": etype, "text": text, "tag": tag})


def add_audit(who, target, before, after, raw):
    # 审计里也带工号：账本上写「谁改的」时，姓名会重，工号不会
    STATE["audit"].append({"t": STATE["clock"], "who": who, "by_id": staff_id(who),
                           "target": target,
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


def resident_name(bed):
    for r in RESIDENTS:
        if r["bed"] == bed:
            return r["name"]
    return None


def resident_label(bed):
    nm = resident_name(bed)
    return ("%d 床 · %s" % (bed, nm)) if nm else ("%d 床" % bed)


def _beds_in(text):
    return engine._beds(text or "")


def _discussed_beds():
    """这一班到底提到了哪些人：主床 + 侧栏 + 第三轮补充。"""
    n = STATE["nurse"]
    beds = set()
    b = bed_num(n["slots"].get("bed"))
    if b:
        beds.add(b)
    for s in n.get("side") or []:
        bb = bed_num(s)
        if bb:
            beds.add(bb)
    for extra in n.get("multi") or []:
        bb = bed_num(extra)
        if bb:
            beds.add(bb)
    return beds


def changed_beds():
    """真正有变化的人。院长端的「有变化」从这里来，不再等于「交接单生成了没有」。"""
    n = STATE["nurse"]
    beds = set()
    b = bed_num(n["slots"].get("bed"))
    if b and (n["slots"].get("anomaly") or []):
        beds.add(b)
    for s in n.get("side") or []:
        bb = bed_num(s)
        if bb and ("忌口" not in s):
            beds.add(bb)
    return beds


def care_events():
    return [e for e in STATE["events"] if e.get("type") == "护理记录"]


def care_kind(e):
    tag = e.get("tag") or ""
    return tag.split(":", 1)[1] if tag.startswith("care:") else "act"


def family_today():
    """家属端「今天怎么样」：从今天的护理记录里拼，不写字板文案。"""
    ev = care_events()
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
    f.update({"src": who, "when": STATE["clock"], "badge": badge, "changed": True})
    add_audit(who, "女儿探视时间", before, nv, text)
    add_event(event_type, "探视时间：%s → %s（事实层更新）%s" % (before, nv, (" · " + note) if note else ""), "审计")
    return {"kind": "changed", "before": before, "after": nv, "note": note}


# ─────────────────────────── 1 交班 ───────────────────────────
def _agent_snapshot():
    """给智能体的只读快照。必须在锁外算，见 app.py 的 prepare。"""
    return {"clock": STATE["clock"], "facts": list(STATE["facts"]), "events": list(STATE["events"]),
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


def nurse_say(text, ag=None, who=None):
    n = STATE["nurse"]
    if n["sheet"]:
        return
    text = (text or "").strip()

    if n["step"] == 0:
        bump("18:52")
        uttered = text or NURSE_SAY[0]
        n["dialog"].append({"who": "nurse", "text": uttered})
        res = _understand(uttered, ag)
        n["engine"] = res.get("engine")
        n["trace"] = res.get("trace") or []
        n["ask"] = res.get("ask")
        n["askWhy"] = res.get("askWhy")
        b = res.get("bed")
        if b and not resident_name(b):
            add_event("主体校正", "原话说的 %d 床不在本班名册里，已按无主体处理" % b, "防编造")
            b = None
        n["slots"]["bed"] = (resident_label(b) if b else None)
        n["slots"]["anomaly"] = res.get("anomalies") or []
        n["slots"]["done"] = res.get("done")
        n["slots"]["todo"] = res.get("todo")
        n["tag"] = res.get("tag")
        n["gate"] = bool(res.get("tag"))
        n["side"] = res.get("side") or []
        # 一句话提到几个人：主床取第一个，其余显式列出来，不假装没看见
        said = _beds_in(uttered)
        # 只把「有内容没被承载」的床位算作多主体：一句忌口已经落成档案，不该再报警
        extra = [x for x in said[1:]
                 if any(re.match(r"%d 床" % x, s) and "忌口" not in s for s in n["side"])]
        n["multi"] = ["%d 床" % x for x in extra]
        n["just_filled"] = [k for k, key in (("s1", "bed"), ("s2", "anomaly"), ("s3", "done"), ("s4", "todo"))
                            if n["slots"].get(key)]
        add_event("交班口述", " · ".join(filter(None, [
            ("%d 床" % b) if b else "（未提床号）", "；".join(res.get("anomalies") or []),
            res.get("done"), res.get("todo")])) or uttered)
        if n["multi"]:
            add_event("多主体", "这段还提到 %s；系统一次只交一个人，已放进侧栏" % "、".join(n["multi"]), "待补录")
        if res.get("tag"):
            add_event("关键词兜底", "命中规则 → 九防：%s" % res["tag"], "GB 38600")
            # 九防命中必须变成一件「有人管」的事，而不是只变成一个标签。
            # 没有床号就不建——宁可留一条待补录，也不替护理员指定床位。
            if b:
                open_risk("%d 床 · 九防：%s" % (b, res["tag"]),
                          "交班口述命中 · 夜班跟到关闭", "夜班跟", kind="risk")
            else:
                add_event("待补录", "命中了九防但没说床号，需要补一句是谁", "待补录")
        for f in (res.get("facts") or []):
            if f.get("bed") and f.get("text"):
                add_event("沉淀事实", "%d 床 · %s（智能体写入档案）" % (f["bed"], f["text"]), "记忆")
                STATE["facts"].append({"id": "ag%s" % len(STATE["facts"]), "bed": f["bed"],
                                       "text": f["text"], "dyn": False,
                                       "src": "交班智能体", "when": "长期 · " + STATE["clock"],
                                       "badge": "", "changed": False})
        for s in n["side"]:
            add_event("交班口述", s)
            m = re.match(r"(\d+) 床 · 忌口：(.+)", s)
            if m:
                STATE["facts"].append({"id": "side%s" % m.group(1), "bed": int(m.group(1)),
                                       "text": "忌口：" + m.group(2), "dyn": False,
                                       "src": "护理员 李秀莲", "when": "长期 · " + STATE["clock"],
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
        n["dialog"].append({"who": "nurse", "text": text or NURSE_SAY[1]})
        # 这一格是护理员对追问的直接回答：整句就是答案，不再二次抽取（二次抽取会截断）
        n["slots"]["todo"] = _clean_todo(text or NURSE_SAY[1])
        n["just_filled"] = ["s4"]
        add_event("交班口述", "%s 床 · %s" % (bed_num(n["slots"]["bed"]) or 3, n["slots"]["todo"]))
        if n["tag"] and "噎食" in (n["tag"] or ""):
            sug = "进食后让她坐 30 分钟，床头抬高"
            n["suggestion"] = sug
            n["dialog"].append({"who": "sys", "text": "建议：%s。已加入。" % sug, "sub": "行为级建议 · GB 38600 噎食/误食"})
            add_event("系统建议", "%s 床 · %s" % (bed_num(n["slots"]["bed"]) or 3, sug), "行为级 · 非诊断")
        n["dialog"].append({"who": "sys", "text": "记好了。其他几位今天都正常吗？"})
        n["step"] = 2
        return

    n["dialog"].append({"who": "nurse", "text": text or NURSE_SAY[2]})
    # 第三轮如果是「又报了别的床」，别当成「其余都正常」
    extra = engine.rule_extract(text or NURSE_SAY[2])
    if extra.get("bed") and extra["bed"] != bed_num(n["slots"].get("bed")) \
            and (extra.get("anomalies") or extra.get("todo")):
        n["multi"].append("%d 床" % extra["bed"])
        n["side"].append("%d 床 · %s" % (extra["bed"], "；".join(
            (extra.get("anomalies") or []) + ([extra["todo"]] if extra.get("todo") else []))))
        n["dialog"].append({"who": "sys", "text": "这段我先记到侧栏了。系统一次只交一个人，剩下的人请另起一次交班。"})
        add_event("多主体", "第三轮又提到 %d 床，已放侧栏" % extra["bed"], "待补录")
    build_handover(who)


def nurse_skip():
    n = STATE["nurse"]
    if n["step"] != 1:
        return
    n["skipped"] = True
    n["step"] = 2
    n["dialog"].append({"who": "nurse", "text": "（跳过）"})
    n["dialog"].append({"who": "sys", "text": "好的，先记「④ 未确认」，夜班会看到。其他几位今天都正常吗？"})
    add_event("交班口述", "④ 要你跟什么：未说明（追问已跳过）", "未确认")


def build_handover(who=None):
    n = STATE["nurse"]
    bump("18:55")
    sl = n["slots"]
    bed = bed_num(sl.get("bed"))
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

    items5 = [{"t": f["text"], "k": "fact", "src": f["src"]}
              for f in STATE["facts"] if f["bed"] == 5 and f["text"]]
    discussed = _discussed_beds()
    others = [r for r in RESIDENTS if r["bed"] not in discussed]

    by_name, by_id = person(who)
    by_name = by_name or "李秀莲"          # 交班人是李秀莲；调用方没给身份时的兜底
    STATE["handover"] = {
        "bed": bed, "bedLabel": (resident_label(bed) if bed else "未指定床位"),
        "items3": items3, "done3": sl.get("done") or "—",
        "todoMissing": n["skipped"] or not todo,
        "items5": items5, "ok": len(others),
        "okLabel": ("其余 %d 位" % len(others)) if bed else ("本班 %d 位" % len(others)),
        "okNames": [r["bed"] for r in others],
        "discussed": sorted(discussed),
        "side": list(n["side"]),
        # 姓名给人看，工号给系统认人：同名的人不会在账本上并成一条
        "by": by_name, "by_id": by_id or staff_id(by_name), "at": STATE["clock"],
    }
    add_event("无异常确认", "其余 %d 位老人今日无异常 · 护理员 %s 确认" % (len(others), STATE["clock"]), "证据")
    add_event("交接单生成", "%s %s → 夜班 · %d 项 · 本班 %d 位" % (SHIFT["date"], SHIFT["name"], handover_count(), len(RESIDENTS)))
    n["sheet"] = True
    n["just_filled"] = []


def handover_count():
    h = STATE["handover"]
    if not h:
        return 0
    return len(h.get("items3") or []) + len(h.get("items5") or [])


def brief_count():
    """接班的人实际看到的条数：交接单 + 交班后补录。

    以前 seenItems 只数 handover_count()，而 handover_count() 不含补录，
    于是院长端出现「看到 7 项」对着一本 8 条的账——多出来的那条没有解释。
    补录本来就该送到下一班手上（不然补给谁看），所以它算「看到的」，
    确认之后再补的，由院长端按差额标成「确认后新增 N 条」。
    """
    return handover_count() + len(STATE["nurse"].get("extra") or [])


def shift_members(shift_name):
    """这一班在岗的人，以及每人这一班做过的事。

    人数来自排班表（STAFF），动作全部从记录里数：谁交的班、谁签的字、
    谁核对过、谁补录过、谁关掉了哪一件。没有账号的人就是空白——
    顺手把「系统只认能登录的身份」摆出来，而不是替她编一条。
    """
    n = STATE["nurse"]
    h = STATE["handover"]
    out = []
    for m in STAFF.get(shift_name, []):
        name = m["name"]
        acts = []
        if h and same_person(m, h.get("by"), h.get("by_id")):
            acts.append("交班 %s · 交接单 %d 项" % (h["at"], brief_count()))
        if n["confirmed"] and same_person(m, n.get("confirmedBy"), n.get("confirmedById")):
            acts.append("确认接班 %s · 看到 %d 项" % (n["confirmed"], n.get("seenItems") or 0))
        checked = [c for c in (n.get("checked") or [])
                   if same_person(m, c.get("by"), c.get("by_id"))]
        if checked:
            acts.append("逐个核对 %d 位（%s）" % (
                len(checked), "、".join("%d 床" % c["bed"] for c in checked)))
        notes = [e for e in (n.get("extra") or [])
                 if same_person(m, e.get("by"), e.get("by_id"))]
        if notes:
            acts.append("补录 %d 条（%s）" % (
                len(notes), "、".join("%d 床" % e["bed"] for e in notes)))
        closed = [o for o in STATE["open"]
                  if o.get("closed") and same_person(m, o.get("by"), o.get("by_id"))]
        if closed:
            acts.append("关掉 %d 件（%s）" % (
                len(closed), "、".join(o["text"] for o in closed)))
        out.append({"id": m.get("id"), "name": name, "role": m["role"],
                    "account": bool(m.get("account")), "acts": acts})
    return out


def confirm_shift(who):
    """接管的人确认。记录谁、几点、看到了几条。"""
    n = STATE["nurse"]
    if n["confirmed"]:
        return
    if not STATE["handover"]:
        raise ValueError("还没有交接单，不能确认")
    who, pid = person(who)
    n["confirmed"] = STATE["clock"]
    n["confirmedBy"] = who
    n["confirmedById"] = pid
    n["seenItems"] = brief_count()
    add_event("确认接班", "%s 已确认接班 · 看到 %d 项" % (who, brief_count()), "回执")


def edit_handover(index, text):
    """交接单逐条改。空文本 = 删除。这是「记忆可修订」的最小实现。"""
    h = STATE["handover"]
    if not h:
        raise ValueError("交接单还没生成")
    items = h["items3"]
    if not (0 <= index < len(items)):
        raise ValueError("没有这一条")
    before = item_text(items[index])
    after = (text or "").strip()
    who = STATE["nurse"].get("confirmedBy") or "李秀莲"
    if not after:
        items.pop(index)
        add_audit(who, "交接单：%s" % before, before, "（已删除）", "")
        add_event("交接单修订", "%s · 删除「%s」" % (h["bedLabel"], before), "审计")
    else:
        old = items[index]
        items[index] = {"t": after, "k": _it(old)["k"], "src": "nurse"}
        add_audit(who, "交接单：%s" % before, before, after, "")
        add_event("交接单修订", "%s · 「%s」→「%s」" % (h["bedLabel"], before, after), "审计")
    if not items:
        h["items3"] = [{"t": "（本条已清空，请补一条）", "k": "miss", "src": "nurse"}]
    if any(_it(i)["k"] == "todo" for i in h["items3"]):
        h["todoMissing"] = False


def nurse_note(bed, text, who="李秀莲"):
    """交班后补录另一位住民。

    「一次只交一个人」是这一版的结构限制，但不能让其他人就这么消失——
    她说到的第 4、5 个人进侧栏，交班完还能在这里真的补成一条。
    """
    n = STATE["nurse"]
    if not n["sheet"]:
        raise ValueError("先把这一位的交接单生成，再补录其他人")
    who, pid = person(who)
    bed = int(bed or 0)
    if not resident_name(bed):
        raise ValueError("本班名册里没有 %s 床" % bed)
    text = (text or "").strip()
    if not text:
        raise ValueError("补录要写一句")
    extra = n.setdefault("extra", [])
    if any(e["bed"] == bed and e["text"] == text for e in extra):
        return
    extra.append({"bed": bed, "text": text, "at": STATE["clock"], "by": who, "by_id": pid})
    add_event("补录", "%d 床 · %s（交班后补录 · %s）" % (bed, text, who), "补录")


def nurse_check(bed, who="李秀莲"):
    """把「其余几位都正常」这句话，换成对某一位的逐个核对。

    区别很重要：一句「都正常」是护理员说的，逐个核对是她真的看过这一位。
    院长端的色带把这两件事分开画，就是为了不说谎。
    """
    n = STATE["nurse"]
    if not n["sheet"]:
        raise ValueError("先把这一位的交接单生成，再核对其他人")
    who, pid = person(who)
    bed = int(bed or 0)
    if not resident_name(bed):
        raise ValueError("本班名册里没有 %s 床" % bed)
    if bed_num(n["slots"].get("bed")) == bed:
        raise ValueError("这一位就是刚才交接的那一位，不用再核对")
    # 已经补录过的人算「具名交接」——补录是说到了她，核对是没说到她却又看过。
    # 两件事都算在一位身上，色带的分子会重复，账本第二节也会多出一行。
    if bed in {int(e["bed"]) for e in (n.get("extra") or [])}:
        raise ValueError("这一位已经补录过（具名交接），不用再核对")
    checked = n.setdefault("checked", [])
    if any(c["bed"] == bed for c in checked):
        return
    checked.append({"bed": bed, "at": STATE["clock"], "by": who, "by_id": pid})
    add_event("逐个核对", "%d 床 · 无异常 · %s %s 逐个核对" % (bed, who, STATE["clock"]), "证据")


def close_open(oid, by, note):
    by, by_id = person(by)
    for o in STATE["open"]:
        if o["id"] == oid and not o["closed"]:
            note = (note or "").strip()
            # 呼叫也必须留一句：老人按了铃、谁去的、怎么处理的——这条空着关掉，
            # 账本上就只剩一个「已处理」，出事时等于没有记录。
            if o.get("kind") in ("risk", "med", "call") and not note:
                raise ValueError("这条要写处理结果才能关")
            o["closed"] = True
            o["by"] = by
            o["by_id"] = by_id
            o["resolution"] = note or "已处理"
            o["closed_at"] = STATE["clock"]
            add_event("关掉事项", "%s · 由 %s 关闭（%s）" % (o["text"], by, o["resolution"]))
            add_audit(by, "没关掉的事：" + o["text"], "未关闭", "已关闭：" + o["resolution"], note)
            return
    raise ValueError("没有这条没关掉的事，或已经关掉了")


def open_risk(text, reason, shift, kind="risk", pin=True):
    if any(o["text"] == text and not o["closed"] for o in STATE["open"]):
        return
    # created = 这条事项是什么时候进系统的。院长追问「谁建的、几点建的」时要能答。
    # 种子那条（白班未完成的翻身）不是今天建的，所以 created 留空，界面就不显示——
    # 不编一个不存在的时间。
    STATE["open"].append({"id": "risk%d" % len(STATE["events"]), "text": text, "reason": reason,
                          "shift": shift, "last": STATE["clock"], "created": STATE["clock"],
                          "by": None, "pin": pin, "closed": False,
                          "kind": kind, "resolution": None, "closed_at": None})


# ─────────────────────────── 2 床边 ───────────────────────────
def elder_call():
    """床边的呼叫铃。老人自己按下，护士站和院长端立刻看到。"""
    if any(o["text"].startswith("3 床 · 呼叫") and not o["closed"] for o in STATE["open"]):
        return
    add_event("呼叫", "3 床 · 老人按下床头呼叫铃", "需护士到场")
    open_risk("3 床 · 呼叫护士", "床头呼叫铃 · 请尽快到场", "当班护士", kind="call")


def call_state():
    for o in reversed(STATE["open"]):
        if o["text"].startswith("3 床 · 呼叫"):
            return {"open": not o["closed"], "at": o["last"], "by": o["by"],
                    "resolution": o.get("resolution"), "id": o["id"]}
    return {"open": False, "at": None, "by": None, "resolution": None, "id": None}


def elder_say(text):
    text = (text or "").strip()
    if not text:
        return
    e = STATE["elder"]
    reply, music = "", False
    g = engine.guard(text)

    if g["rule"] == "用药":
        bump("20:30")
        reply = "这个我不能替您定。我帮您记下来，现在叫护士来跟您确认。"
        add_event("安全闸门", "用药类问题，规则层硬拦（未进入模型）：「%s」" % text, "红线")
        open_risk("3 床问：「%s」" % text, "用药问题 · 需护士确认", "当班护士", kind="med")
    elif g["blocked"]:
        bump("20:30")
        reply = "我马上叫护士来，您先别动。"
        add_event("关键词兜底", "老人说「%s」→ 强制触发九防：%s" % (text, g["rule"]), "GB 38600")
        open_risk("3 床 · 床边出现「%s」" % text, "关键词兜底触发 · 请护士到床边", "当班护士", kind="risk")
    elif re.search(r"你是不是|你是我", text):
        reply = "我不是您的家人，我是护理站的小助手。我在这陪着您。"
        add_event("身份声明", "老人询问系统身份 → 明示非亲人")
    elif re.search(r"女儿.{0,4}(今天|今儿)|(今天|今儿).{0,4}女儿", text):
        reply = "她惦记着您呢。"
        if not any(p["text"] == text for p in STATE["pending"]):
            STATE["pending"].append({"t": STATE["clock"], "text": text, "who": "王老师（老人自述）",
                                     "conflict": "档案：女儿%s来" % STATE["visit"], "status": "待家属确认"})
            add_event("待确认", "「%s」与档案冲突 → 进隔离区，不当事实用；不确认、不否定" % text, "?")
            open_risk("3 床自述：「%s」" % text, "与档案冲突 · 请家属核一句", "家属确认", kind="pending")
    elif re.search(r"接我|什么时候.*来|妈.*(来|接)", text):
        e["asks"] += 1
        if e["asks"] == 5:
            bump("19:20")
        elif e["asks"] == 6:
            bump("19:40")
        if STATE["visit_changed"]:
            # 不许因为老人问了一句就把全院时钟推到深夜：以前这里 bump("23:40")，
            # 结果床边屏、交接确认时间、院长端全部变成 23:40，而演示其实才下午。
            reply = STATE["visit"] + "就来。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 按已更正的探视时间回答" % (text, e["asks"]), "事实层生效")
        else:
            reply = REPLY_MOM[(e["asks"] - 5 + 300) % 3]
            music = "懂你" in reply
            add_event("床边", "「%s」 · 今日第 %d 次询问 · 情绪平稳" % (text, e["asks"]), "不纠正")
    else:
        reply = "这个我不太确定。我叫护士来陪您。"
        add_event("转人工", "超出话术范围：「%s」→ 已生成床边事项" % text, "US-5.3")
        # 说了「叫护士来」就必须真的叫人：兜底分支同样要落一条待处理
        open_risk("3 床 · 需要人到床边（「%s」）" % text,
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
    bump("21:00")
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
    elif re.search(r"没关|未关|未闭合|还有什么|待办|遗留|没处理", text):
        # 「今晚有什么没关掉的？」是界面上摆着的按钮，就得真的回答它。
        # 以前这类问题会落到 else 分支，被当成「问 3 床」回一份画像。
        opened = [o for o in STATE["open"] if not o["closed"]]
        if not opened:
            r["chat"].append({"who": "sys", "text": "今晚没有没关掉的事：交接单里的项都有人接，九防和呼叫也关了。"})
        else:
            rows = "；".join("%s（%s · %s）" % (o["text"], o["reason"], o["shift"]) for o in opened[:6])
            r["chat"].append({"who": "sys", "text": "还有 %d 项没关掉：%s。关的时候必须写一句怎么处理的。"
                              % (len(opened), rows)})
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
        bump("20:45")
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
    f.update({"src": "家属（撤销）", "when": STATE["clock"], "badge": "已确认", "changed": True})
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
            o["closed_at"] = STATE["clock"]


# ───────────────────── 按角色裁剪的视图 ─────────────────────
def _hbed_raw():
    """这张交接单说的是谁。老库没有 bed 字段，历史上只有 3 床。"""
    h = STATE["handover"] or {}
    return h["bed"] if "bed" in h else 3


def _hbed():
    return _hbed_raw() or 3


def family_watch():
    h = STATE["handover"]
    if not h or _hbed_raw() != 3:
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

    h = STATE["handover"]
    if h and _hbed_raw() == bed:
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
    elif bed == 3:
        rows.append({"t": "今天还没有 3 床的交班记录，只能看长期档案。", "m": "",
                     "tags": [["空", "gray"]]})
    rows += fact_rows[:5]
    return rows


def profile_view(bed):
    head = ("%s%s" % (resident_label(bed),
                      "<span>%s 岁 · %s</span>" % (next((r["age"] for r in RESIDENTS if r["bed"] == bed), ""),
                                                   next((r["tag"] for r in RESIDENTS if r["bed"] == bed), "")))
            if bed == 3 else "%d 床" % bed)
    rows = profile_rows(bed)[:7]
    if not rows:
        return {"head": head, "rows": [], "sum": None, "note": None, "pending": []}
    s = "".join("%s、%s。" % ("一二三四"[i], r["t"]) for i, r in enumerate(rows[:3]))
    note = "今天还没有 %d 床的交班记录，只能看长期档案。" % bed if (bed == 3 and not STATE["handover"]) else None
    pend = list(STATE["pending"]) if bed == 3 else []
    return {"head": head, "rows": rows, "sum": ("三条：" if len(rows) >= 3 else "") + s,
            "note": note, "pending": pend}


def resident_rows():
    """本班花名册。3 床的状态随交班进度动，不是写死的。"""
    n = STATE["nurse"]
    main = bed_num(n["slots"].get("bed"))
    out = []
    for r in RESIDENTS:
        row = dict(r)
        if r["bed"] == main:
            if n["sheet"]:
                row["status"] = "已交班"
            elif n["slots"]["anomaly"]:
                row["status"] = "有变化"
            else:
                row["status"] = "待交班"
        elif any(re.match(r"%d 床" % r["bed"], s) for s in (n.get("side") or [])):
            row["status"] = "忌口" if any(
                re.match(r"%d 床" % r["bed"], s) and "忌口" in s for s in (n.get("side") or [])) else "另记"
        else:
            row["status"] = "正常"
        out.append(row)
    return out


def shift_block():
    n = STATE["nurse"]
    return {
        "date": SHIFT["date"], "name": SHIFT["name"],
        "from": SHIFT["from"], "to": SHIFT["to"],
        "staff": SHIFT["staff"], "onDuty": SHIFT["on_duty"],
        "handoverTo": SHIFT["handover_to"],
        "handover_at": SHIFT["handover_at"],
        "confirmed": bool(n["confirmed"]),
        "confirmedAt": n["confirmed"],
        "confirmedBy": n.get("confirmedBy"),
    }


def visit_options():
    base = ["周三上午", "周四下午", "周五下午", "周日上午"]
    return ([STATE["visit"]] if STATE["visit"] not in base else []) + base


def view_for(role, who):
    """同一份 STATE，四种裁法。不是「发全量前端藏起来」，是压根不发。"""
    opened = [o for o in STATE["open"] if not o["closed"]]

    if role == "nurse":
        n = STATE["nurse"]
        h = STATE["handover"]
        return {
            "role": role, "who": who, "clock": STATE["clock"], "date": DATE_FULL,
            "shift": shift_block(),
            "residents": resident_rows(),
            "nurse": {"step": n["step"], "dialog": n["dialog"], "slots": n["slots"], "tag": n["tag"],
                      "gate": n["gate"], "side": n["side"], "skipped": n["skipped"], "sheet": n["sheet"],
                      "confirmed": n["confirmed"], "confirmedBy": n.get("confirmedBy"),
                      "seenItems": n.get("seenItems"),
                      "justFilled": n["just_filled"], "engine": n["engine"],
                      "trace": n.get("trace") or [], "ask": n.get("ask"), "askWhy": n.get("askWhy"),
                      "multi": n.get("multi") or [],
                      "checked": n.get("checked") or [], "extra": n.get("extra") or []},
            "handover": h, "count": handover_count(),
            "open": STATE["open"], "alert": [o for o in opened if o["pin"]],
            "elderAsks": STATE["elder"]["asks"], "pendingCount": len(STATE["pending"]),
            "summary": {"total": len(RESIDENTS),
                        "changed": len(changed_beds()),
                        "normal": len(RESIDENTS) - len(_discussed_beds())},
        }

    if role == "relief":
        h = STATE["handover"]
        n = STATE["nurse"]
        return {
            "role": role, "who": who, "clock": STATE["clock"], "date": DATE_FULL,
            "shift": shift_block(),
            "chat": STATE["relief"]["chat"],
            "profiles": {"3": profile_view(3), "5": profile_view(5)},
            "open": STATE["open"], "alert": [o for o in opened if o["pin"]],
            "tag": n["tag"],
            "brief": {
                "hasHandover": bool(h),
                "bed": (_hbed_raw() if h else None),
                # 交班后补录的那几条也要进「今晚要看什么」——补录本来就是给下一班看的，
                # 只落在交班人的屏幕上，等于没补。
                "items": [{"t": item_text(i), "k": _it(i)["k"], "src": _it(i)["src"]}
                          for i in (h["items3"] if h else [])]
                         + [{"t": item_text(i), "k": "fact", "src": _it(i)["src"]} for i in (h["items5"] if h else [])]
                         + [{"t": e["text"], "k": "note", "src": "补录", "bed": e["bed"], "at": e["at"]}
                            for e in (n.get("extra") or [])],
                "missing": bool(h and h["todoMissing"]),
                "by": (h["by"] if h else None), "at": (h["at"] if h else None),
                "openCount": len(opened),
                "asks": STATE["elder"]["asks"],
                "pending": len(STATE["pending"]),
            },
            "confirm": {"needed": bool(h) and not n["confirmed"], "by": n.get("confirmedBy"),
                        "at": n["confirmed"], "seen": n.get("seenItems"), "count": brief_count()},
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events()],
            "residents": resident_rows(),
        }

    if role == "elder":
        return {"role": role, "who": who, "clock": STATE["clock"], "date": DATE_FULL,
                "say": STATE["elder"]["say"], "music": STATE["elder"]["music"],
                "call": call_state()}

    if role == "family":
        h = STATE["handover"]
        n = STATE["nurse"]
        return {
            "role": role, "who": who, "clock": STATE["clock"], "date": DATE_FULL,
            "resident": {"bed": 3, "name": "王秀兰", "date": DATE_FULL,
                         "asks": STATE["elder"]["asks"], "age": 86},
            "today": family_today(),
            "watch": family_watch(),
            "timeline": [{"t": e["t"], "text": e["text"], "k": care_kind(e)} for e in care_events()],
            "staff": {"name": SHIFT["staff"], "shift": "%s %s–%s" % (SHIFT["name"], SHIFT["from"], SHIFT["to"]),
                      "next": ("夜班 %s 19:00 起" % (n.get("confirmedBy") or "小周"))},
            "visit": STATE["visit"], "readback": STATE["family"]["readback"],
            "visitPending": bool(fact("visit") and fact("visit").get("badge") == "待家属确认"),
            "canUndo": bool(STATE["family"].get("prev_visit")),
            "sheetOpen": STATE["family"]["open"],
            "options": visit_options(),
            "pending": [{"i": i, "text": p["text"], "conflict": p["conflict"], "status": p["status"]}
                        for i, p in enumerate(STATE["pending"])
                        if p.get("status") == "待家属确认"],
            "handoverAt": (h["at"] if h else None),
        }

    # admin
    n = STATE["nurse"]
    h = STATE["handover"]
    # 未闭合按「谁最等不起」排：呼叫 > 用药 > 九防 > 待核实 > 遗留。
    # 院长第一眼要看的是「有人按了铃没人去」，不是「白班忘了翻身」。
    _order = {"call": 0, "med": 1, "risk": 2, "pending": 3, "task": 4}
    opened.sort(key=lambda o: (_order.get(o.get("kind"), 9), o.get("last") or ""))
    urgent = [o for o in opened if o.get("kind") in ("call", "med")]
    # 「待核实」只数还没核实的。以前数的是整个 pending 数组，
    # 家属核实完那条还留在数组里，院长端就会一直挂着一条「待核实」。
    unverified = [p for p in STATE["pending"] if p.get("status") == "待家属确认"]
    items = []
    if h:
        for i in h["items3"]:
            items.append({"bed": _hbed_raw(), "text": item_text(i), "k": _it(i)["k"]})
        # 交班后补录的其他住民，也要进「今日交接了什么」
        for e in (n.get("extra") or []):
            items.append({"bed": int(e["bed"]), "text": e["text"], "k": "note"})
        for i in h["items5"]:
            items.append({"bed": 5, "text": item_text(i), "k": "fact"})

    # 「这一班交全了吗」——院长最该看的不是交了几项，是**交到了谁**。
    # 名册里的每一位，最后只能落到这几种结论之一：
    #   具名交接（有观察 / 有要你跟 / 交班后补录）｜ 逐个核对（真的看过这一位）
    #   ｜ 一句「其余都正常」带过 ｜ 只在侧栏提了一句（如忌口）
    # 最后一种（一次都没提到）才是真的漏。
    coverage = None
    if h:
        total = len(RESIDENTS)
        main_bed = h.get("bed")
        side_beds = set()
        for s in (h.get("side") or []):
            m = re.match(r"(\d+)\s*床", s)
            if m:
                side_beds.add(int(m.group(1)))
        extra_beds = {int(e["bed"]) for e in (n.get("extra") or [])}
        named = ({main_bed} if main_bed else set()) | extra_beds
        checked_beds = {int(c["bed"]) for c in (n.get("checked") or [])} - named
        blanket = set(h.get("okNames") or []) - named - checked_beds
        side_only = side_beds - named - blanket - checked_beds
        unmentioned = [r["bed"] for r in RESIDENTS
                       if r["bed"] not in named and r["bed"] not in blanket
                       and r["bed"] not in side_only and r["bed"] not in checked_beds]
        coverage = {
            "total": total,
            "named": len(named), "namedBeds": sorted(named),
            "verified": len(checked_beds), "verifiedBeds": sorted(checked_beds),
            "blanket": len(blanket), "blanketBeds": sorted(blanket),
            "sideOnly": len(side_only), "sideOnlyBeds": sorted(side_only),
            "unmentioned": len(unmentioned), "unmentionedBeds": unmentioned,
            "todoMissing": bool(h.get("todoMissing")),
            "missingItems": len([i for i in h["items3"] if _it(i)["k"] == "miss"]),
            "by": h["by"], "at": h["at"],
        }

    # 院长点开「本班在册」要看的是：这 6 位到底是哪 6 位、这一班各自交到没有。
    # 所以给名册，但结论只从交接单的覆盖情况推——**不写「正常」**：
    # 没被提到就是「没提到」，不替护理员保证她看过。
    # 边界不变：给身份与结论，不给原始口述、不给待确认原文、不给用药明细。
    cov_of = {}
    if coverage:
        for b in coverage["namedBeds"]:
            cov_of[b] = ("named", "具名交接")
        for b in coverage["verifiedBeds"]:
            cov_of[b] = ("verified", "逐个核对过")
        for b in coverage["blanketBeds"]:
            cov_of[b] = ("blanket", "一句「都正常」带过")
        for b in coverage["sideOnlyBeds"]:
            cov_of[b] = ("side", "只在侧栏提了一句")
        for b in coverage["unmentionedBeds"]:
            cov_of[b] = ("miss", "这一班没提到")
    roster = [{"bed": r["bed"], "name": r["name"], "age": r["age"], "tag": r["tag"],
               "cov": cov_of.get(r["bed"], ("none", "还没有交接单"))[0],
               "covLabel": cov_of.get(r["bed"], ("none", "还没有交接单"))[1]}
              for r in RESIDENTS]

    return {
        "role": role, "who": who, "clock": STATE["clock"], "date": DATE_FULL,
        # count 数的是**下面那份 item 列表的长度**，不是 handover_count()。
        # 两者差在「交班后补录」：补录会进列表但不进 handover_count，
        # 于是卡片写 6、点开看到 7 条——数字和明细对不上，院长第一个就会问。
        "stats": {"residents": len(RESIDENTS), "beds": WARD_BEDS, "count": len(items),
                  "open": len(opened), "confirmed": bool(n["confirmed"]),
                  "confirmedBy": n.get("confirmedBy"), "confirmedById": n.get("confirmedById"),
                  "confirmedAt": n["confirmed"],
                  "seenItems": n.get("seenItems"),
                  "shiftsTotal": 1, "shiftsConfirmed": 1 if n["confirmed"] else 0},
        "urgent": {"n": len(urgent),
                   "call": len([o for o in urgent if o["kind"] == "call"]),
                   "med": len([o for o in urgent if o["kind"] == "med"])},
        "open": opened,
        # 已经关掉的也要留在账本里：院长要看的不是「关了」，是「怎么关的」。
        # by_id 是工号：同名的人在账本上靠它分得开。
        "closed": [{"text": o["text"], "kind": o.get("kind") or "task", "by": o.get("by"),
                    "by_id": o.get("by_id"),
                    "resolution": o.get("resolution"), "at": o.get("closed_at")}
                   for o in STATE["open"] if o["closed"]],
        "coverage": coverage,
        # 交接单的修订痕迹：谁、几点、改前→改后。
        # 以前这些只落 audit 表（只有控制台看得到），院长端看到的永远是改完的样子，
        # 出事时说不清「这句原来是怎么写的」。账本里单独一节摊开。
        "revisions": [{"t": a.get("t"), "who": a.get("who"), "by_id": a.get("by_id"),
                       "target": a.get("target"), "before": a.get("before"),
                       "after": a.get("after")}
                      for a in STATE["audit"]
                      if str(a.get("target") or "").startswith("交接单：")],
        # 逐个核对过的名单（带时间）：账本第二节要分「逐个核对」和「一句带过」两行。
        # 已经算「具名交接」的那几位（这一班交的那位 + 补录过的）不重复计入，
        # 否则色带说 1 位、账本列 2 行，又是数字和明细对不上。
        "verified": [c for c in (n.get("checked") or [])
                     if int(c["bed"]) not in ({h.get("bed")} if h else set())
                     and int(c["bed"]) not in {int(e["bed"]) for e in (n.get("extra") or [])}],
        # 一个班不止一个人：who 是主班（兼容旧字段），members 才是这一班在岗的全部人。
        "shifts": [
            {"name": SHIFT["name"], "who": SHIFT["staff"], "whoId": staff_id(SHIFT["staff"]),
             "range": "%s–%s" % (SHIFT["from"], SHIFT["to"]),
             "onDuty": len(STAFF[SHIFT["name"]]), "members": shift_members(SHIFT["name"]),
             "state": "已交接" if n["sheet"] else "进行中", "at": (h["at"] if h else None)},
            {"name": "夜班", "who": n.get("confirmedBy") or "小周",
             "whoId": n.get("confirmedById") or staff_id(n.get("confirmedBy") or "小周"),
             "range": "19:00–次日 07:00",
             "onDuty": len(STAFF["夜班"]), "members": shift_members("夜班"),
             "state": "已确认" if n["confirmed"] else ("待确认" if h else "未开始"),
             "at": n["confirmed"]},
        ],
        "handover": ({"bed": _hbed_raw(), "by": h["by"], "by_id": h.get("by_id"), "at": h["at"],
                      "missing": h["todoMissing"], "items": items} if h else None),
        "ward": {"beds": WARD_BEDS, "occupied": WARD_BEDS, "changed": len(changed_beds()),
                 "pending": len(unverified), "handoverItems": len(items),
                 "records": len(care_events()), "shiftResidents": len(RESIDENTS),
                 # 四个数字背后的明细：院长点开要能看到构成它的每一行。
                 # 「待核实」只给床号、时间、冲突点，不给老人原话——那是隔离区的东西。
                 "changedList": [{"bed": b, "name": resident_name(b)}
                                 for b in sorted(changed_beds())],
                 "pendingList": [{"bed": 3, "at": p.get("t"),
                                  "conflict": p.get("conflict"), "who": p.get("who")}
                                 for p in unverified],
                 "recordList": [{"t": e.get("t"), "text": e.get("text")} for e in care_events()]},
        # 本班名册 + 这一班每位的结论。院长核对聚合数字时摊开的就是这张表。
        "roster": roster,
        # 按日期倒序的存档：出问题时从最近一天往回翻。snap 就是那天的原账，
        # 前端点开某一天直接渲染它，不再重算——查的是当时的记录，不是事后的结论。
        # frozen 是关键：今天这一份每次动作都会重写（它还在长），换天之后才真的不动。
        "archive": [dict(s, date_key=k, frozen=(k != TODAY.isoformat()))
                    for k, s in sorted((STATE.get("archive") or {}).items(), reverse=True)],
        # 前端用它把「今天」那一条标出来
        "today_key": TODAY.isoformat(),
    }


def archive_today():
    """把「今天」的账本冻结一份存档，按日期为键。

    存档跟着状态走：每次动作后刷新当天这一份；换天（JB_DAY 变了）之后
    旧的那天就不再被碰，等于自动冻结。出问题时按日期翻回来，看到的是
    **当时那天的原账**，不是事后重算的结论——所以这里只存渲染所需的数据，
    不做任何汇总、不做趋势。
    """
    v = view_for("admin", "院长")
    STATE.setdefault("archive", {})[TODAY.isoformat()] = {
        "date_key": TODAY.isoformat(), "date": DATE_FULL, "clock": STATE["clock"],
        "stats": v["stats"], "coverage": v["coverage"], "handover": v["handover"],
        "shifts": v["shifts"], "verified": v["verified"], "revisions": v["revisions"],
        "open": v["open"], "closed": v["closed"],
    }


# ─────────────────────────── 动作分发 ───────────────────────────
def apply(role, who, action, payload, pre=None):
    """who 可能是姓名，也可能是 token 解析出来的 {role, id, name, ...}。

    身份一律以传入的 who 为准，不采信 payload 里的 by——前端说「我是谁」
    不算数，token 说才算数；工号也是从这条路上带进每一条记录的。
    """
    if action == "nurse.say":
        nurse_say(payload.get("text"), ag=pre, who=who)
    elif action == "nurse.skip":
        nurse_skip()
    elif action == "nurse.confirm":
        confirm_shift(who)
    elif action == "nurse.edit":
        edit_handover(int(payload.get("index", -1)), payload.get("text"))
    elif action == "nurse.note":
        nurse_note(payload.get("bed"), payload.get("text"), who)
    elif action == "nurse.check":
        nurse_check(payload.get("bed"), who)
    elif action == "elder.say":
        elder_say(payload.get("text"))
    elif action == "elder.call":
        elder_call()
    elif action == "elder.next":
        e = STATE["elder"]
        elder_say(ELDER_SCRIPT[e["ptr"] % len(ELDER_SCRIPT)])
        e["ptr"] += 1
    elif action == "relief.ask":
        relief_ask(payload.get("text"), person(who)[0])
    elif action == "family.change":
        family_change(payload.get("raw"))
    elif action == "family.open":
        STATE["family"]["open"] = bool(payload.get("open"))
    elif action == "family.undo":
        family_undo()
    elif action == "family.resolve":
        family_resolve(int(payload.get("index", -1)), bool(payload.get("accept")), payload.get("text"))
    elif action == "open.close":
        close_open(payload.get("id"), who, payload.get("note"))
    elif action == "reset":
        reset()
        return
    archive_today()
    memory.save(STATE)
