"""家属端：探视安排、更正、确认与追看。

家属绑定的是老人，不是亲属角色；同一位老人的多位家属看到同一份内容。
家属看没看、确认没确认，会回到护理端与院长端的回执里。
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

from .core import DAY, PERIOD, STATE, add_audit, add_event, care_events, care_kind, contact_of, ensure_visit_fact, family_state, mark_visit_changed, notify, resident_label, set_visit, stamp, stamp_iso, visit_of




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
        hit = [_tidy(t) for t in groups.get(k) or []]
        hit = [t for t in hit if t]
        if hit:
            parts.append("%s：%s" % (lab, "；".join(hit)))
    return "。".join(parts) + "。" if parts else None


def _tidy(text):
    """护理员敲的记录常自带句号；拼句时再去掉，免得出现「。。」。"""
    return str(text or "").strip().rstrip("。；;，,")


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
