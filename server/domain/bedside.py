"""床边端与替班：老人自己按铃说话，替班的人临时来问询。

替班只能问询与确认，不能改账；床边设备一台绑一张床（配对码一次性）。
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

from .core import STATE, add_event, contact_of, elder_state, notify, relief_state, resident_label, resident_name, residents, stamp, stamp_iso, visit_changed, visit_of
from .handover import open_risk
from .family import change_visit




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
        if bed and resident_name(bed):
            r["lastBed"] = bed
            r["chat"].append({"who": "sys", "profile": bed})
        else:
            r["chat"].append({"who": "sys",
                              "text": "问哪一位？说个床号，比如「3 床晚上怎么盯」。"})
