"""一个班次的口述如何变成交接单——这是产品的核心链路。

    prepare()        先把一句话交给模型拿一块「意图白板」（可选）
    nurse_say()      规则层优先：床位、九防、已做、待办；模型只补充规则没命中的
    build_handover() 生成交接单（三类条目 + 长期事实 + 未交班的人）
    confirm_shift()  接班的人确认「我看到了几条」
    open_risk()      九防命中 → 未闭合事项，关闭要留痕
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

from .core import STATE, _beds_in, _discussed_beds, _it, _sheet_count, activate, active_bed, add_audit, add_event, bed_num, cur, handover_for, item_text, notify, pending_beds, person, resident_label, resident_name, residents, session_for, shift_info, stamp, stamp_iso, tick, visit_of, _is_today, today_confirmed, today_handovers




# ─────────────────────────── 1 交班 ───────────────────────────
def _agent_snapshot():
    """给智能体的只读快照。必须在锁外算，见 app.py 的 prepare。"""
    from . import meal as _meal          # 局部 import：免得和 meal → handover 打结
    guess = bed_num(STATE["nurse"]["slots"].get("bed"))
    return {"clock": stamp(), "facts": list(STATE["facts"]), "events": list(STATE["events"]),
            "pending": list(STATE["pending"]), "slots": dict(STATE["nurse"]["slots"]),
            "meals": _meal.today_rows(),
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


def note_care(bed, text, kind, who):
    """护理员随手记一条护理记录。家属端的「今天怎么样」只从这里来。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("记录不能为空")
    if not resident_name(bed):
        raise ValueError("没有这位老人")
    kind = kind if kind in ("meal", "vital", "rest", "act", "talk") else "act"
    who_name, who_id = person(who)
    add_event("护理记录", text, "care:" + kind, bed=bed)
    add_audit(who_name, "护理记录 · %s" % resident_label(bed), "", text, "", by_id=who_id)


def shift_out(who):
    """下班打卡：交班的人点「交班」，扫脸确认之后记一笔。

    只记账，不碰交接单——交接单该不该确认，仍然由接班的人在替班端决定，
    交班的人不能替对方签字。
    """
    name, sid = person(who)
    at = stamp()
    shift = (shift_info() or {}).get("name") or ""
    add_event("交班打卡", "%s 下班打卡" % name)
    add_audit(name, "交班打卡", "", "%s 下班%s" % (at, (" · " + shift) if shift else ""), "", by_id=sid)
    return {"name": name, "at": at, "shift": shift}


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
    who_name, _who_id = person(who)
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
