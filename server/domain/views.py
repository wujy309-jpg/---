"""按角色裁剪视图——全项目唯一的读出口。

    view_for(role, who, bed, key)   四种角色各自能看到什么
    _admin_view()                   院长端看板（名册、覆盖、往期）
    archive_day() / archive_list()  按日冻结的账（换天自动定稿）

铁律：裁剪只在服务端做。前端拿到的就是它被允许看的全部，页面不做权限判断。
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
from . import meal

from .core import STATE, _it, _sheet_count, _visit_fid, care_events, care_kind, changed_beds, clock_dt, contact_of, cur, date_full, day_key, elder_state, fact, family_state, handover_for, item_text, pending_beds, relief_state, resident_label, resident_name, residents, shift_info, stamp, stamp_iso, visit_of, _is_today, _sheet_day, today_confirmed, today_handovers
from .handover import fact_count, handover_count, oral_count
from .family import family_today
from .bedside import call_state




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
    就改口——院长端的交接链从这里取。
    """
    sheets = [h for h in today_handovers().values() if h.get("atISO")]
    at = clock.parse(sheets[-1]["atISO"]) if sheets else None
    moment = at or clock_dt()
    return clock.shift_of(moment), clock.next_shift_of(moment)


def _now_pair():
    """此刻在岗的「这一班 / 下一班」。

    和 _shift_pair 的区别：它看挂钟，不看交接单。早上交出去的班到晚上就该换成
    夜班——班次条讲的是「现在是谁的班」，不是「上一张单是谁写的」。
    """
    moment = clock_dt()
    return clock.shift_of(moment), clock.next_shift_of(moment)


def shift_block():
    """班次条。它只陈述班次本身的事：哪一班、几点到几点、交给谁、确认了没有。

    在岗人数、排班表这些没有数据源，就不写——写一个数字出去，等于制造一条
    没人能核对的陈述。
    """
    s, nxt = _now_pair()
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
            "open": STATE["open"],
            "collect": STATE.get("collect"),
            "alert": sorted([o for o in opened if o["pin"]],
                            key=lambda o: o.get("atISO") or o.get("at") or "", reverse=True),
            "elderAsks": sum(e.get("asks", 0) for e in (STATE.get("elders") or {}).values()),
            "pendingCount": len(STATE["pending"]),
            "collect": STATE.get("collect"),
            # 今天记过的每一餐：护理员自己看得到「刚才记的那条进没进去」，
            # 也顺便把「连续两餐进食偏少」这件事摆在她眼前。
            "meals": meal.today_rows(),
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
            "residents": residents(),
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
            # 替班走的是同一套「左栏 + 右栏」：交接单页要单张 + 总数，
            # 不然她会看到「还没有交接单」——明明单在，只是没给她。
            "handover": STATE["handover"],
            "count": handover_count(),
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


