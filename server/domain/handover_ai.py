"""交班助手：把上一个护工留下的记录，压成下一个护工读得完、问得动的东西。

为什么单独一层
    交接单是交的人写给下一班的清单，但它只覆盖「交过班」的人。刚接手的人
    拿到单子还是要问：她今天为什么闹？水到底喝够没有？这一摊还欠什么？
    这一层只做两件事，而且只读：
        summary()  从当天的记录里压出每位老人的三行摘要
        ask(q)     回答追问，每条结论都带得回原话的出处

三条硬约束
    1. 只说记录里写过的。记录里没有，就明说「今天没有关于她的记录」，
       不拿「一般情况下」补空。
    2. 每条结论带 refs：几点、谁说的、原话是哪一条。前端点得回去。
    3. 没有模型 key 时全走规则；有 key 时模型只负责把话说顺，refs 由规则层
       校验，对不上就退回规则稿——不让模型替护理员编一段病史。
"""
import json
import re

CARE_LABEL = {"meal": "吃饭", "vital": "体征", "rest": "休息", "act": "活动", "talk": "说话"}
KIND_LABEL = {"anomaly": "异常", "todo": "要你跟", "advice": "系统建议", "miss": "缺项",
              "risk": "九防", "call": "呼叫", "med": "用药", "pending": "待确认"}

OWE_WORDS = ("没关", "未关", "没处理", "还欠", "遗留", "风险", "跟一下")
EAT_WORDS = ("吃", "饭", "喝", "水", "胃口", "噎", "呛", "饮", "食")
MOOD_WORDS = ("闹", "情绪", "烦", "睡", "夜", "哭", "想家", "低落")
BODY_WORDS = ("咳", "痰", "压疮", "皮肤", "疼", "痛", "烧", "血压", "血糖", "跌", "摔", "走丢")

# 「要你跟」的东西比重复的异常更要紧：三条里先保这些，再补异常。
URGENT = ("九防", "要你跟", "缺项", "系统建议", "待确认", "呼叫", "呼救", "用药")
MAX_SAID = 4
MAX_POINTS = 7


def _st():
    """延迟导入：state 的动作分发会调本模块，顶层导入会成环。"""
    from . import state
    return state


def _clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _clip(text, n=64):
    text = _clean(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def _ref(item):
    return {"id": item.get("id") or "", "at": item.get("at") or "",
            "who": item.get("who") or "", "text": _clip(item.get("text"), 90)}


# ─────────────────────────── 记录盘点 ───────────────────────────
def _audit_who():
    """护理记录是谁写的：事件表里没存名字，审计表里有，按 (床, 原话) 对上。

    对不上就留空——宁可在出处里只写时间，也不把别人的名字安上去。
    """
    st = _st()
    out = {}
    for a in st.STATE.get("audit") or []:
        target = a.get("target") or ""
        if not target.startswith("护理记录"):
            continue
        bed = st.bed_num(target)
        after = _clean(a.get("after"))
        if bed and after:
            out[(bed, after)] = a.get("who") or ""
    return out


def _material(day=None):
    """把某一天（默认今天）的记录按床位收拢。只读，不改 STATE。"""
    st = _st()
    S = st.STATE
    today = st.day_key()
    day = day or today
    past = day != today
    with st.LOCK:
        names = {r.get("bed"): r.get("name") or "" for r in st.residents()}
        tags = {r.get("bed"): r.get("tag") or "" for r in st.residents()}
        who_of = _audit_who()
        box = {}

        def at(bed):
            if bed not in box:
                box[bed] = {"bed": bed, "name": names.get(bed, ""), "tag": tags.get(bed, ""),
                            "said": [], "notes": [], "open": [], "facts": [],
                            "handover": None, "asked": 0}
            return box[bed]

        def on_day(value):
            return (value or "")[:10] == day

        for i, e in enumerate(S.get("events") or []):
            bed = e.get("bed")
            if not bed:
                continue
            if not on_day(e.get("at")):
                continue
            kind = e.get("type") or ""
            tag = e.get("tag") or ""
            text = _clean(e.get("text"))
            if not text:
                continue
            b = at(bed)
            if kind == "护理记录":
                key = tag.split(":", 1)[1] if ":" in tag else ""
                b["notes"].append({"id": "e%d" % i, "at": e.get("t") or "",
                                   "kind": CARE_LABEL.get(key, "护理记录"),
                                   "text": text, "who": who_of.get((bed, text), "")})
            elif kind in ("呼救", "呼叫", "家属确认", "关闭未闭合", "待确认", "转人工"):
                b["notes"].append({"id": "e%d" % i, "at": e.get("t") or "",
                                   "kind": kind, "text": text, "who": who_of.get((bed, text), "")})

        for bed_key, h in (S.get("handovers") or {}).items():
            bed = h.get("bed") or st.bed_num(h.get("bedLabel"))
            if not bed:
                continue
            if not on_day(h.get("atISO")) and not on_day(h.get("dateKey")):
                continue
            b = at(bed)
            b["handover"] = h
            by = h.get("by") or ""
            for j, it in enumerate(h.get("items3") or []):
                k = it.get("k") or ""
                if k in ("anomaly", "todo", "advice"):
                    b["said"].append({"id": "h%d-%d" % (bed, j), "at": h.get("at") or "",
                                      "kind": KIND_LABEL.get(k, k),
                                      "text": _clean(it.get("t")), "who": by if it.get("src") == "nurse" else ""})

        for o in (S.get("open") or []):
            bed = st.bed_num(o.get("text"))
            if not bed:
                continue
            o_at = o.get("lastAt") or o.get("closed_at") or ""
            if not on_day(o_at):
                continue
            b = at(bed)
            b["open"].append({"id": o.get("id") or "", "at": o.get("last") or "",
                              "kind": KIND_LABEL.get(o.get("kind") or "", "事项"),
                              "text": _clean(o.get("text")), "reason": _clean(o.get("reason")),
                              "closed": bool(o.get("closed")), "resolution": _clean(o.get("resolution")),
                              # 未闭合事项是系统按规则生成的，没有具体经办人；出处写「系统」比留空诚实。
                              "who": o.get("by") or "系统"})

        for f in (S.get("facts") or []):
            bed = f.get("bed")
            if not bed:
                continue
            if not _clean(f.get("text")):
                continue
            # 长期档案不按天归档：它一直在，哪个白天都该看得到
            at(bed)["facts"].append({"id": "f:%s" % (f.get("id") if f.get("id") is not None else ""),
                                     "at": _clean(f.get("when")), "kind": "档案",
                                     "text": _clean(f.get("text")),
                                     "who": _clean(f.get("src"))})

        if not past:
            for key, s in (S.get("sessions") or {}).items():
                bed = st.bed_num((s.get("slots") or {}).get("bed")) or (int(key) if str(key).isdigit() else None)
                if not bed or not s.get("draft"):
                    continue
                b = at(bed)
                sl = s.get("slots") or {}
                for a in sl.get("anomaly") or []:
                    b["said"].append({"id": "d%d-a%d" % (bed, len(b["said"])), "at": "",
                                      "kind": "在交", "text": _clean(a), "who": s.get("by") or ""})
                if _clean(sl.get("todo")):
                    b["said"].append({"id": "d%d-t" % bed, "at": "", "kind": "要你跟",
                                      "text": _clean(sl.get("todo")), "who": s.get("by") or ""})

        del names, tags
        return box


# ─────────────────────────── 摘要 ───────────────────────────
def _rule_bed(m):
    """一位老人的摘要。每条都指回原话。"""
    owed = [o for o in m["open"] if not o["closed"]]
    said = sorted(m["said"], key=lambda i: 0 if i["kind"] in URGENT else 1)
    points = []
    for it in said[:MAX_SAID]:
        points.append({"k": it["kind"], "t": it["text"], "refs": [_ref(it)]})
    done = _clean((m["handover"] or {}).get("done3"))
    if done and done != "—":
        points.append({"k": "已做", "t": "已经做了：%s" % done,
                       "refs": [{"id": "h%d-done" % m["bed"], "at": (m["handover"] or {}).get("at") or "",
                                 "who": (m["handover"] or {}).get("by") or "", "text": "交接单 · 已做"}]})
    for o in owed[:2]:
        points.append({"k": "还欠", "t": "%s（%s 起的）" % (o["text"], o["at"] or "本班"),
                       "refs": [_ref(o)]})
    hot = [n for n in m["notes"] if n["kind"] in ("呼救", "呼叫", "转人工", "待确认")]
    for n in hot[:1]:
        if len(points) < 7:
            points.append({"k": n["kind"], "t": n["text"], "refs": [_ref(n)]})
    # 平常的护理记录（吃饭、体征、观察）也要露出来：
    # 只说「呼救」会把「今天只吃了半个馒头」这种最该交接的话丢掉。
    plain = [n for n in m["notes"] if n not in hot]
    for n in plain[:2]:
        if len(points) < 7:
            points.append({"k": n["kind"], "t": n["text"], "refs": [_ref(n)]})
    for f in m["facts"][:1]:
        if len(points) < 7:
            points.append({"k": "长期", "t": f["text"], "refs": [_ref(f)]})

    if not points:
        points = [{"k": "空", "t": "今天没有关于她的记录。不是「没事」，是没人记过。", "refs": []}]

    head = "%d 床 · %s" % (m["bed"], m["name"]) if m["name"] else "%d 床" % m["bed"]
    if m["tag"]:
        head += "（%s）" % m["tag"]
    return {"bed": m["bed"], "name": m["name"], "tag": m["tag"], "headline": head,
            "points": points, "openCount": len(owed),
            "handover": {"at": (m["handover"] or {}).get("at") or "",
                         "by": (m["handover"] or {}).get("by") or "",
                         "shift": (m["handover"] or {}).get("shift") or {}},
            "empty": not (m["said"] or m["notes"] or m["open"] or m["handover"])}


def summary(beds=None, day=None):
    """交接摘要。规则稿为主；有模型时只让它把句子顺一遍，结论仍是同一批。

    day 传 ISO 日期就总结那一天（日历点进去用）；不传就是今天。
    """
    st = _st()
    day = day or st.day_key()
    mat = _material(day)
    order = sorted(beds if beds else [b for b in mat if mat[b]["said"] or mat[b]["notes"]
                                      or mat[b]["open"] or mat[b]["handover"]])
    rows = [_rule_bed(mat[b]) for b in order]
    if day == st.day_key():
        shift = st.shift_info()
        shift_bits = {"name": shift.get("name"), "handoverTo": shift.get("handoverTo")}
    else:
        # 过去的日子没有「当前班次」可借，能用的只有那天交接单上写着的班次
        names = {r.get("bed"): r.get("name") for r in st.residents()}
        first = next((mat[b]["handover"] for b in order if mat[b]["handover"]), None)
        shift_bits = {"name": ((first or {}).get("shift") or {}).get("name") or "",
                      "handoverTo": ((first or {}).get("shift") or {}).get("handoverTo") or ""}
        del names
    out = {"day": day, "shift": shift_bits,
           "engine": "rule", "beds": rows,
           "totals": {"beds": len(rows), "open": sum(r["openCount"] for r in rows),
                      "said": sum(len(mat[b]["said"]) for b in order),
                      "records": sum(len(mat[b]["notes"]) for b in order)}}
    if rows and _llm_ready():
        polished = _polish(rows)
        if polished:
            by_bed = {r["bed"]: r for r in polished}
            for r in rows:
                got = by_bed.get(r["bed"])
                if got and got.get("points"):
                    r["points"] = got["points"]
                    r["engine"] = "model"
            out["engine"] = "model"
    return out


# ─────────────────────────── 追问 ───────────────────────────
def _intent(text):
    if any(w in text for w in OWE_WORDS):
        return "owe"
    if any(w in text for w in EAT_WORDS):
        return "eat"
    if any(w in text for w in MOOD_WORDS):
        return "mood"
    if any(w in text for w in BODY_WORDS):
        return "body"
    return "all"


def _match(item, intent):
    if intent == "all":
        return True
    words = {"eat": EAT_WORDS, "mood": MOOD_WORDS, "body": BODY_WORDS}.get(intent, ())
    return any(w in item["text"] for w in words)


def _find_bed(st, text):
    bed = st.bed_of(text)
    if bed:
        return bed
    for r in st.residents():
        name = r.get("name") or ""
        if name and name in text:
            return r.get("bed")
    return None


def ask(q, bed=None):
    """回答下一班的追问。查不到就说查不到，并列出这条床上到底有什么。"""
    st = _st()
    text = _clean(q)
    if not text:
        raise ValueError("问一句再说")
    mat = _material()
    target = bed or _find_bed(st, text)
    intent = _intent(text)

    if target and target not in mat:
        return {"q": text, "bed": target, "engine": "rule", "empty": True, "points": [],
                "answer": "%d 床今天没有记录，也没有交接单。没有人记过，我也不能替她说一句。" % target}
    if not target and not mat:
        return {"q": text, "bed": None, "engine": "rule", "empty": True, "points": [],
                "answer": "今天还没有任何记录。先把交班说一遍，我才有东西可查。"}

    pools = [mat[target]] if target else [mat[b] for b in sorted(mat)]
    hits = []
    for m in pools:
        for it in m["said"] + m["notes"]:
            if _match(it, intent):
                hits.append((m, it))
        for o in m["open"]:
            if not o["closed"] and (intent in ("all", "owe") or _match(o, intent)):
                hits.append((m, o))
        if intent == "all" and not hits and m["facts"]:
            hits.append((m, m["facts"][0]))

    seen = set()
    points = []
    for m, it in hits:
        key = (it["text"], it["at"])
        if key in seen:
            continue
        seen.add(key)
        points.append({"k": it["kind"], "t": it["text"], "refs": [_ref(it)],
                       "bed": m["bed"], "who": m["name"]})
        if len(points) >= MAX_POINTS:
            break

    where = ("%d 床 · %s" % (target, mat[target]["name"])) if target else "全院"
    if not points:
        own = []
        if target:
            m = mat[target]
            own = [("said", i["text"]) for i in m["said"]] + [("note", n["text"]) for n in m["notes"]]
        if own:
            listing = "；".join(t for _, t in own[:4])
            answer = "关于 %s，记录里没有「%s」。今天她名下只有这些：%s。" % (where, text, listing)
        else:
            answer = "关于 %s，记录里没有「%s」，也没有别的记录。这句话我不能替她说。" % (where, text)
        return {"q": text, "bed": target, "engine": "rule", "empty": True, "points": [],
                "answer": answer}

    owed = [p for p in points if p["k"] in ("九防", "呼叫", "用药", "待确认", "还欠")]
    head = "关于 %s：" % where
    body = ""
    if _llm_ready():
        body = _llm_text(text, where, points)
    engine = "rule"
    if body:
        engine = "model"
    else:
        body = "；".join(p["t"] for p in points[:4])
        body = body + "。"
    tail = ""
    if owed:
        tail = " 还欠 %d 项没关，交接前必须有着落。" % len(owed)
    elif target:
        tail = " 以上 %d 条都来自今天的记录。" % len(points)
    answer = head + body + tail
    return {"q": text, "bed": target, "engine": engine, "empty": False,
            "points": [{k: p[k] for k in ("k", "t", "refs", "bed", "who")} for p in points],
            "answer": answer}


# ─────────────────────────── 模型（可选） ───────────────────────────
def _llm_ready():
    from . import llm
    return llm.available()


SUMMARY_PROMPT = (
    "你在给养老院的下一班护理员写交接摘要。只能使用我给你的条目，不能补充任何"
    "没写过的信息、不能推测病情、不能给医嘱。每条结论必须带 refs，refs 里的 id "
    "只能来自输入。只输出 JSON：{\"beds\":[{\"bed\":3,\"points\":[{\"k\":\"异常\","
    "\"t\":\"……\",\"refs\":[\"e12\"]}]}]}，每位最多 3 条，句子短、口语、中文。"
)


def _polish(rows):
    from . import llm
    payload = []
    for r in rows:
        payload.append({"bed": r["bed"], "name": r["name"],
                        "items": [{"id": ref["id"], "at": ref["at"], "who": ref["who"],
                                   "text": ref["text"]} for p in r["points"] for ref in p["refs"]]})
    try:
        got = llm.chat([{"role": "system", "content": SUMMARY_PROMPT},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                       temperature=0.1, timeout=25)
        data = json.loads(_json_only(got.get("content") or ""))
    except Exception:
        return None
    out = []
    for row in data.get("beds") or []:
        bed = row.get("bed")
        src = next((r for r in rows if r["bed"] == bed), None)
        if not src:
            continue
        known = {ref["id"]: ref for p in src["points"] for ref in p["refs"]}
        points = []
        for p in (row.get("points") or [])[:3]:
            text = _clean(p.get("t"))
            refs = [known[i] for i in (p.get("refs") or []) if i in known]
            if text and refs:
                points.append({"k": _clean(p.get("k")) or "记录", "t": text, "refs": refs})
        if points:
            out.append({"bed": bed, "points": points})
    return out or None


def _llm_text(question, where, points):
    from . import llm
    numbered = "\n".join("[%d] %s（%s）" % (i + 1, p["t"],
                                          "%s %s" % (p["refs"][0]["at"], p["refs"][0]["who"]))
                         for i, p in enumerate(points))
    prompt = ("护理员问：「%s」。下面是%s今天的记录，编号列出。请用两句话回答，"
              "只能引用这些记录，不要补充、不要推测、不要给医嘱；引用哪几条就在句末写"
              "（见 %s）。如果记录不足以回答，直接说记录里没有。"
              % (question, where, numbered))
    try:
        got = llm.chat([{"role": "system", "content": "你只复述记录，不做推断，不给医疗建议。"},
                        {"role": "user", "content": prompt}], temperature=0.1, timeout=25)
    except Exception:
        return ""
    text = _clean(got.get("content"))
    return text[:220]


def _json_only(text):
    text = _clean(text)
    m = re.search(r"\{.*\}", text, re.S)
    return m.group(0) if m else "{}"
