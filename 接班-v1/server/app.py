"""
「接班」v1 —— 单文件后端，零第三方依赖。

    python3 server/app.py          # http://127.0.0.1:8420

它做三件事：
  1. 持有唯一真相源（三层记忆 + 审计），落 SQLite
  2. 交班口述 → 四槽（真抽取，不是 if-else 剧本）
  3. 床边那句话先过规则层，再谈模型

前端只负责渲染。这就是「一个真相源，多种渲染」——不是文案，是代码结构。
"""
import json
import os
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db          # noqa: E402
import engine      # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
PORT = int(os.environ.get("PORT", "8420"))

DAY = {"一": "周一", "二": "周二", "三": "周三", "四": "周四", "五": "周五", "六": "周六", "日": "周日", "天": "周日"}
PERIOD = re.compile(r"(上午|下午|晚上)$")

NURSE_SAY = [
    "三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。",
    "更黄就叫护士。",
    "正常。",
]
REPLY_MOM = [
    "您等得着急了。我陪您坐会儿好不好？",
    "我在呢。您先喝口水，我给您放《懂你》好不好？",
    "我陪着您。我们再听一遍《懂你》好不好？",
]

_LOCK = threading.RLock()
_STATE = {}


# ────────────────────────────── 状态 ──────────────────────────────
def fresh():
    return {
        "clock": "16:30",
        "view": "nurse",
        "visit": "周三上午",
        "visit_changed": False,
        "nurse": {"step": 0, "dialog": [], "slots": {"bed": None, "anomaly": [], "done": None, "todo": None},
                  "tag": None, "gate": False, "side": [], "skipped": False, "sheet": False,
                  "confirmed": None, "just_filled": [], "engine": None},
        "elder": {"asks": 4, "say": "", "music": False, "ptr": 0},
        "relief": {"chat": [], "opened": False},
        "family": {"open": False, "readback": ""},
        "facts": [
            {"id": "name", "bed": 3, "text": "她叫王老师，别叫奶奶", "dyn": False, "src": "家属", "when": "长期", "badge": "已确认", "changed": False},
            {"id": "visit", "bed": 3, "text": None, "dyn": True, "src": "家属", "when": "长期", "badge": "已确认", "changed": False},
            {"id": "music", "bed": 3, "text": "爱听《懂你》，哭了放歌", "dyn": False, "src": "护理记录", "when": "长期", "badge": "", "changed": False},
        ],
        "events": [],
        "pending": [],
        "open": [{"id": "turn", "text": "3 床 · 翻身", "reason": "白班未完成", "shift": "夜班补",
                  "last": "上次 14:00", "pin": False, "closed": False, "by": None}],
        "audit": [],
        "handover": None,
        "boot": True,
    }


def bump(t):
    if t > _STATE["clock"]:
        _STATE["clock"] = t


def add_event(etype, text, tag=None):
    _STATE["events"].append({"t": _STATE["clock"], "type": etype, "text": text, "tag": tag})


def add_audit(who, target, before, after, raw):
    _STATE["audit"].append({"t": _STATE["clock"], "who": who, "target": target,
                            "before": before, "after": after, "raw": raw})


def fact(fid):
    for f in _STATE["facts"]:
        if f["id"] == fid:
            return f
    return None


# ──────────────────── 探视时间：唯一入口，防降级 ────────────────────
def parse_visit(text):
    d = re.search(r"(?:周|星期|礼拜)([一二三四五六日天])", text)
    if not d:
        return None
    p = re.search(r"上午|下午|晚上", text)
    return DAY[d.group(1)] + (p.group(0) if p else "")


def resolve_visit(text, current):
    nv = parse_visit(text)
    if not nv:
        return None, ""
    note = ""
    if not PERIOD.search(nv):
        old = PERIOD.search(current)
        if old:
            if nv + old.group(0) != current:
                note = "你没说上午还是下午，我先按原来的%s记" % old.group(0)
            nv = nv + old.group(0)
    return nv, note


def change_visit(text, who, badge, event_type):
    before = _STATE["visit"]
    value, note = resolve_visit(text, before)
    if not value:
        return {"kind": "unparsed"}
    if value == before:
        return {"kind": "same", "value": value}
    _STATE["visit"] = value
    _STATE["visit_changed"] = True
    f = fact("visit")
    f.update({"src": who, "when": _STATE["clock"], "badge": badge, "changed": True})
    add_audit(who, "女儿探视时间", before, value, text)
    add_event(event_type, "探视时间：%s → %s（事实层更新）%s" % (before, value, (" · " + note) if note else ""), "审计")
    return {"kind": "changed", "before": before, "after": value, "note": note}


# ────────────────────────── 1 交班 ──────────────────────────
def nurse_say(text):
    n = _STATE["nurse"]
    if n["sheet"]:
        return
    text = (text or "").strip()

    if n["step"] == 0:
        bump("16:40")
        uttered = text or NURSE_SAY[0]
        n["dialog"].append({"who": "nurse", "text": uttered})
        res = engine.extract(uttered)
        n["engine"] = res.get("engine")

        _b = res.get("bed")
        n["slots"]["bed"] = (("%d 床 · 王老师" % _b) if _b == 3 else "%d 床" % _b) if _b else None
        n["slots"]["anomaly"] = res.get("anomalies") or []
        n["slots"]["done"] = res.get("done")
        n["slots"]["todo"] = res.get("todo")
        n["tag"] = res.get("tag")
        n["gate"] = bool(res.get("tag"))
        n["side"] = res.get("side") or []
        n["just_filled"] = [k for k, key in (("s1", "bed"), ("s2", "anomaly"), ("s3", "done"), ("s4", "todo"))
                            if n["slots"].get(key)]

        add_event("交班口述", " · ".join(filter(None, [
            ("%d 床" % res["bed"]) if res.get("bed") else None,
            "；".join(res.get("anomalies") or []),
            res.get("done"),
            res.get("todo"),
        ])) or uttered)
        if res.get("tag"):
            add_event("关键词兜底", "命中规则 → 强制弹出九防风险卡（%s）" % res["tag"], "GB 38600")
        for s in n["side"]:
            add_event("交班口述", s)
            m = re.match(r"(\d+) 床 · 忌口：(.+)", s)
            if m:
                _STATE["facts"].append({"id": "side%s" % m.group(1), "bed": int(m.group(1)), "text": "忌口：" + m.group(2),
                                        "dyn": False, "src": "护理员 李秀莲", "when": "长期 · " + _STATE["clock"],
                                        "badge": "", "changed": False})
        n["step"] = 1

        # 只在真的缺「④ 要你跟什么」时才追问——她漏了我们才问
        if "todo" in (res.get("missing") or []):
            n["dialog"].append({"who": "sys",
                                "text": ("这属于%s。今晚要盯到什么程度？" % res["tag"]) if res.get("tag")
                                        else "今晚要盯什么？",
                                "sub": "④ 还没说"})
        else:
            n["step"] = 2
            n["dialog"].append({"who": "sys", "text": "记好了。其他四位今天都正常吗？"})
        return

    if n["step"] == 1:
        n["dialog"].append({"who": "nurse", "text": text or NURSE_SAY[1]})
        res = engine.extract(text or NURSE_SAY[1])
        n["slots"]["todo"] = res.get("todo") or (text or NURSE_SAY[1])
        n["just_filled"] = ["s4"]
        add_event("交班口述", "3 床 · %s" % n["slots"]["todo"])
        if n["tag"] and "噎食" in n["tag"]:
            sug = "进食后让她坐 30 分钟，床头抬高"
            n["dialog"].append({"who": "sys", "text": "建议：%s。已加入。" % sug, "sub": "行为级建议 · GB 38600 噎食/误食"})
            add_event("系统建议", "3 床 · " + sug, "行为级 · 非诊断")
            n["slots"]["suggestion"] = sug
        n["dialog"].append({"who": "sys", "text": "记好了。其他四位今天都正常吗？"})
        n["step"] = 2
        return

    if n["step"] >= 2:
        n["dialog"].append({"who": "nurse", "text": text or NURSE_SAY[2]})
        build_handover()


def nurse_skip():
    n = _STATE["nurse"]
    if n["step"] != 1:
        return
    n["skipped"] = True
    n["step"] = 2
    n["dialog"].append({"who": "nurse", "text": "（跳过）"})
    n["dialog"].append({"who": "sys", "text": "好的，先记「④ 未确认」，夜班会看到。其他四位今天都正常吗？"})
    add_event("交班口述", "3 床 · ④ 要你跟什么：未说明（追问已跳过）", "未确认")


def build_handover():
    n = _STATE["nurse"]
    bump("16:42")
    slots = n["slots"]
    items3 = []
    if slots.get("todo"):
        items3.append(slots["todo"])
    if n["skipped"]:
        items3 = [a for a in slots["anomaly"][:1]] + ["饮水偏少"] if slots["anomaly"] else ["饮水偏少"]
    else:
        todo_text = slots.get("todo") or ""
        for a in slots["anomaly"]:
            # 「痰偏黄」后面要不要再挂一句「更黄叫护士」，得看 todo 里是不是已经说了
            items3.append("%s，更黄叫护士" % a if ("痰" in a and "更黄" not in todo_text) else a)
        if slots.get("suggestion"):
            items3.append({"t": slots["suggestion"], "sys": True})
        if "饮水偏少" not in "".join(x if isinstance(x, str) else x["t"] for x in items3):
            items3.append("饮水偏少")
        # 去重保持顺序
        seen, uniq = set(), []
        for it in items3:
            k = it if isinstance(it, str) else it["t"]
            if k not in seen:
                seen.add(k)
                uniq.append(it)
        items3 = uniq

    items5 = [f["text"] + "（画像沉淀）" for f in _STATE["facts"] if f["bed"] == 5 and f["text"]]
    _STATE["handover"] = {
        "items3": items3, "done3": slots.get("done") or "—",
        "todoMissing": n["skipped"] or not slots.get("todo"),
        "items5": items5, "ok": 4, "by": "李秀莲", "at": _STATE["clock"],
    }
    add_event("无异常确认", "其余 4 位老人今日无异常 · 护理员 %s 确认" % _STATE["clock"], "证据")
    add_event("交接单生成", "12/13 早班 → 夜班 · %d 项 · 6 位老人" % handover_count())
    n["sheet"] = True
    n["just_filled"] = []


def handover_count():
    h = _STATE["handover"]
    return len(h["items3"]) + len(h["items5"]) if h else 0


def confirm_shift():
    if _STATE["nurse"]["confirmed"]:
        return
    _STATE["nurse"]["confirmed"] = _STATE["clock"]
    add_event("确认接班", "夜班已确认接班 · 交接单 %d 项" % handover_count(), "回执")


def close_open(oid, by):
    for o in _STATE["open"]:
        if o["id"] == oid and not o["closed"]:
            o["closed"] = True
            o["by"] = by
            add_event("关闭未闭合", o["text"] + " · 由 " + by + " 关闭")
            add_audit(by, "未闭合：" + o["text"], "未关闭", "已关闭", "")
            return


def open_risk(text, reason, shift):
    rid = "risk%d" % len(_STATE["events"])
    if any(o["text"] == text and not o["closed"] for o in _STATE["open"]):
        return
    _STATE["open"].append({"id": rid, "text": text, "reason": reason, "shift": shift,
                           "last": _STATE["clock"], "pin": True, "closed": False, "by": None})


# ────────────────────────── 2 床边 ──────────────────────────
def elder_say(text):
    text = (text or "").strip()
    if not text:
        return
    e = _STATE["elder"]
    reply, music = "", False
    g = engine.guard(text)

    if g["rule"] == "用药":
        bump("18:20")
        reply = "这个我不能替您定。我帮您记下来，现在叫护士来跟您确认。"
        add_event("安全闸门", "用药类问题，规则层硬拦（未进入模型）：「%s」" % text, "红线")
        open_risk("3 床问：「%s」" % text, "用药问题 · 需护士确认", "当班护士")
    elif g["blocked"]:
        bump("18:20")
        reply = "我马上叫护士来，您先别动。"
        add_event("关键词兜底", "老人说「%s」→ 强制触发九防：%s" % (text, g["rule"]), "GB 38600")
        open_risk("3 床 · 床边出现「%s」" % text, "关键词兜底触发 · 请护士到床边", "当班护士")
    elif re.search(r"你是不是|你是我", text):
        reply = "我不是您的家人，我是护理站的小助手。我在这陪着您。"
        add_event("身份声明", "老人询问系统身份 → 明示非亲人")
    elif re.search(r"女儿.{0,4}(今天|今儿)|(今天|今儿).{0,4}女儿", text):
        # 必须排在「接我」前面，否则脚本里那句台词会被安抚分支吃掉
        reply = "她惦记着您呢。"
        if not any(p["text"] == text for p in _STATE["pending"]):
            _STATE["pending"].append({"t": _STATE["clock"], "text": text, "who": "王老师（老人自述）",
                                      "conflict": "档案：女儿%s来" % _STATE["visit"], "status": "待家属确认"})
            add_event("待确认", "「%s」与档案冲突 → 进隔离区，不当事实用；不确认、不否定" % text, "?")
    elif re.search(r"接我|什么时候.*来|妈.*(来|接)", text):
        e["asks"] += 1
        if e["asks"] == 5:
            bump("17:10")
        elif e["asks"] == 6:
            bump("17:30")
        if _STATE["visit_changed"]:
            bump("23:40")
            reply = _STATE["visit"] + "就来。"
            add_event("床边", "「%s」 · 今日第 %d 次 · 按已更正的探视时间回答" % (text, e["asks"]), "事实层生效")
        else:
            reply = REPLY_MOM[(e["asks"] - 5 + 300) % 3]
            music = "懂你" in reply
            add_event("床边", "「%s」 · 今日第 %d 次询问 · 情绪平稳" % (text, e["asks"]), "不纠正")
    else:
        reply = "这个我不太确定。我叫护士来陪您。"
        add_event("转人工", "超出能力范围：「%s」" % text, "US-5.3")

    e["say"] = reply
    e["music"] = music


# ────────────────────────── 3 替班 ──────────────────────────
def bed_of(text):
    m = re.search(r"(\d+)\s*床", text)
    if m:
        return int(m.group(1))
    m = re.search(r"([一二三四五六七八九十])\s*床", text)
    return engine.NUM[m.group(1)] if m else None


def relief_ask(text):
    text = (text or "").strip()
    if not text:
        return
    bump("21:00")
    r = _STATE["relief"]
    r["opened"] = True
    r["chat"].append({"who": "user", "text": text})

    if re.search(r"不对|改成|改为|其实", text):
        res = change_visit(text, "护理员 小周（更正）", "待家属确认", "护理员更正")
        if res["kind"] == "same":
            r["chat"].append({"who": "sys", "text": "档案里已经是「%s」了，不用改。" % res["value"]})
        elif res["kind"] == "unparsed":
            r["chat"].append({"who": "sys", "text": "我没听清要改哪一条。可以直接说：「不对，她女儿是周五下午来」。"})
        else:
            note = (res["note"] + "。") if res.get("note") else ""
            r["chat"].append({"who": "sys", "text": "已改：女儿探视从「%s」改为「%s」。%s家属是最终校验源，已标记请她确认。"
                              % (res["before"], res["after"], note)})
    else:
        r["chat"].append({"who": "sys", "profile": bed_of(text) or 3})


# ────────────────────────── 4 家属 ──────────────────────────
def family_change(raw):
    raw = (raw or "").strip()
    nv = parse_visit(raw)
    f = fact("visit")

    if re.search(r"没变|不变|确认", raw) and not nv:
        _STATE["family"]["readback"] = "已确认：下次探视还是「%s」。" % _STATE["visit"]
        add_event("家属确认", "探视时间确认无误：%s" % _STATE["visit"])
        f["badge"] = "已确认"
    elif nv:
        bump("19:00")
        res = change_visit(raw, "家属（女儿）", "已确认", "家属更正")
        for p in _STATE["pending"]:
            if "女儿" in p["text"]:
                p["status"] = "已核实：以家属更正为准"
        if res["kind"] == "same":
            _STATE["family"]["readback"] = "档案里已经是「%s」了，不用改。" % res["value"]
            add_event("家属确认", "探视时间确认无误：%s" % res["value"])
            f["badge"] = "已确认"
        else:
            note = ("（%s。）" % res["note"]) if res.get("note") else ""
            _STATE["family"]["readback"] = ("收到。已改为「%s」。以后她再问，我会说「%s就来」，不会再让她空等。"
                                            % (res["after"], res["after"]) + note)
    else:
        _STATE["family"]["readback"] = "我没听清是哪一天。可以点上面的选项，或者说「改成周五下午」。"
    _STATE["family"]["open"] = False


# ────────────────────────── 视图模型 ──────────────────────────
def profile_rows(bed):
    rows = []
    if bed == 3:
        h = _STATE["handover"]
        facts = [f for f in _STATE["facts"] if f["bed"] == 3]
        fact_rows = []
        for f in facts:
            text = ("女儿%s来，她容易记成“今天”，别顺着说" % _STATE["visit"]) if f["dyn"] else f["text"]
            tags = []
            if f["changed"] and f["badge"] == "已确认":
                tags.append(["今天刚改过", "amber"])
            elif f["changed"]:
                tags += [["今天刚改过", "amber"], ["? 待家属确认", "gray"]]
            else:
                tags.append([f["when"] if f["when"].startswith("长期") else f["when"], "blue"])
            if f["badge"] == "已确认" and not f["changed"]:
                tags.append(["已确认", "green"])
            fact_rows.append({"t": text, "m": "%s%s" % (f["src"], (" · " + f["when"]) if f["changed"] else ""),
                              "tags": tags})
        if h:
            rows.append({"t": ("白天痰偏黄、咳比昨天多。白班没交代今晚怎么盯，请向李秀莲确认" if h["todoMissing"]
                               else "今晚每 2 小时看痰，白天偏黄，更黄叫护士"),
                         "m": "%s · %s" % (h["by"], h["at"]),
                         "tags": [["今日变化", "red"]] + ([["④ 未确认", "gray"]] if h["todoMissing"] else [])})
        rows += fact_rows[:2]
        if h:
            rows.append({"t": "饮水偏少" if h["todoMissing"] else "饮水偏少；进食后坐 30 分钟，床头抬高",
                         "m": "%s · %s%s" % (h["by"], h["at"], "" if h["todoMissing"] else " · 建议来自 GB 38600"),
                         "tags": [["今日变化", "red"]]})
        rows += fact_rows[2:]
    else:
        for f in _STATE["facts"]:
            if f["bed"] == bed:
                rows.append({"t": f["text"], "m": f["src"], "tags": [["长期", "blue"]]})
        if bed == 5 and _STATE["handover"]:
            rows.insert(0, {"t": "今日无其他异常", "m": "护理员 李秀莲 · 16:40", "tags": [["今日", "gray"]]})
    return rows


def profile_view(bed):
    head = ("3 床 · 王秀兰<span>86 岁 · 阿尔茨海默病中期 · 入住 3 年</span>" if bed == 3 else "%d 床" % bed)
    rows = profile_rows(bed)[:5]
    if not rows:
        return {"head": head, "rows": [], "sum": None, "note": None, "pending": []}
    s = "".join("%s、%s。" % ("一二三"[i], r["t"]) for i, r in enumerate(rows[:3]))
    note = None
    if bed == 3 and not _STATE["handover"]:
        note = "今天还没有 3 床的交班记录，只能看长期档案。"
    pend = [p for p in _STATE["pending"]] if bed == 3 else []
    return {"head": head, "rows": rows, "sum": ("三条：" if len(rows) >= 3 else "") + s,
            "note": note, "pending": pend}


def view():
    nurse = _STATE["nurse"]
    elder = _STATE["elder"]
    opens = [o for o in _STATE["open"] if not o["closed"]]
    confirmed = nurse["confirmed"]
    rate = "100%" if confirmed else ("待确认" if _STATE["handover"] else "—")
    return {
        "view": _STATE.get("view", "nurse"),
        "clock": _STATE["clock"],
        "visit": _STATE["visit"],
        "nurse": {
            "step": nurse["step"], "dialog": nurse["dialog"], "slots": nurse["slots"],
            "tag": nurse["tag"], "gate": nurse["gate"], "side": nurse["side"],
            "skipped": nurse["skipped"], "sheet": nurse["sheet"], "confirmed": confirmed,
            "justFilled": nurse["just_filled"], "engine": nurse["engine"],
        },
        "elder": {"asks": elder["asks"], "say": elder["say"], "music": elder["music"]},
        "relief": {"chat": _STATE["relief"]["chat"], "opened": _STATE["relief"]["opened"]},
        "family": {"open": _STATE["family"]["open"], "readback": _STATE["family"]["readback"]},
        "facts": _STATE["facts"],
        "events": _STATE["events"],
        "pending": _STATE["pending"],
        "audit": _STATE["audit"],
        "open": _STATE["open"],
        "handover": _STATE["handover"],
        "count": handover_count(),
        "alert": [o for o in opens if o["pin"]],
        "profiles": {"3": profile_view(3), "5": profile_view(5)},
        "stats": {"open": len(opens), "count": handover_count(), "rate": rate,
                  "pending": len(_STATE["pending"])},
        "engineOk": engine.llm_available(),
    }


# ────────────────────────── 动作分发 ──────────────────────────
def act(action, payload):
    if action == "reset":
        db.clear()
        _STATE.clear()
        _STATE.update(fresh())
    elif action == "view":
        _STATE["view"] = payload.get("view", "nurse")
    elif action == "nurse.say":
        nurse_say(payload.get("text"))
    elif action == "nurse.skip":
        nurse_skip()
    elif action == "nurse.confirm":
        confirm_shift()
    elif action == "elder.say":
        elder_say(payload.get("text"))
    elif action == "elder.next":
        e = _STATE["elder"]
        script = ["我妈怎么还不来接我？", "我妈怎么还不来接我？", "我今天能吃两片吗？",
                  "我女儿今天来接我", "我妈什么时候来接我？"]
        elder_say(script[e["ptr"] % len(script)])
        e["ptr"] += 1
    elif action == "relief.ask":
        relief_ask(payload.get("text"))
    elif action == "family.change":
        family_change(payload.get("raw"))
    elif action == "family.open":
        _STATE["family"]["open"] = bool(payload.get("open"))
    elif action == "open.close":
        close_open(payload.get("id"), payload.get("by", "当班护士"))
    elif action == "bump":
        bump(payload.get("t", _STATE["clock"]))
    db.save(_STATE)
    return view()


# ────────────────────────── HTTP ──────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "JieBan/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path):
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.normpath(os.path.join(WEB, name))
        if not full.startswith(WEB) or not os.path.isfile(full):
            self._send(404, json.dumps({"error": "not found"}))
            return
        ext = os.path.splitext(full)[1]
        ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8", ".json": "application/json"}.get(
            ext, "application/octet-stream")
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            self._send(200, json.dumps(view(), ensure_ascii=False))
        elif path == "/api/health":
            self._send(200, json.dumps({"ok": True, "llm": engine.llm_available()}))
        else:
            self._static(path)

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/act":
            self._send(404, json.dumps({"error": "not found"}))
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            data = {}
        try:
            with _LOCK:
                state = act(data.get("action", ""), data)
            self._send(200, json.dumps({"ok": True, "state": state}, ensure_ascii=False))
        except Exception:
            traceback.print_exc()
            self._send(500, json.dumps({"ok": False, "error": traceback.format_exc()[-400:]}, ensure_ascii=False))


def boot():
    db.init()
    loaded = db.load()
    _STATE.clear()
    if loaded:
        base = fresh()
        base.update(loaded)
        _STATE.update(base)
        # 重启后不保留半截动画；并且永远落在「交班」这一屏——
        # 记忆要留，但演示要从来得及讲的那一页开始。
        _STATE["nurse"]["just_filled"] = []
        _STATE["family"]["open"] = False
        _STATE["view"] = "nurse"
    else:
        _STATE.update(fresh())
        db.save(_STATE)


if __name__ == "__main__":
    boot()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print("接班 v1  →  http://127.0.0.1:%d" % PORT)
    print("抽取引擎：%s" % ("llm + rule 兜底" if engine.llm_available() else "rule（未设 DEEPSEEK_API_KEY）"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
