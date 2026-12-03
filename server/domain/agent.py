"""
交班智能体。不是「调一次模型抽字段」，是让模型在工具循环里自己决定：

    听完这句话 → 要不要先查这个人的旧档案 → 四格能填几个 →
    缺的那格要不要追问 → 属于九防哪一类 → 有什么值得长期记住

工具是它唯一能动世界的方式，而且**它动不了状态**：所有工具都写到一块白板上，
由 state.py 看过之后才真正落库。这样模型再飘，也越不过规则层。

风险判定例外：九防标签**永远以规则层为准**，模型只是补充。
"我们没有让模型决定一件事算不算风险。"
"""
import json

from . import llm

MAX_STEPS = 6

TOOLS = [
    {"type": "function", "function": {
        "name": "read_memory",
        "description": "查这位老人的长期档案、今天已发生的事、以及待确认记录。判断之前先查，不要凭想象。",
        "parameters": {"type": "object", "properties": {
            "bed": {"type": "integer", "description": "床位号"}}, "required": ["bed"]}}},
    {"type": "function", "function": {
        "name": "record_slots",
        "description": "把这句话里**真的说了的**信息记进四格。没说的一律不填，绝不补全。",
        "parameters": {"type": "object", "properties": {
            "bed": {"type": "integer"},
            "anomalies": {"type": "array", "items": {"type": "string"},
                          "description": "异常，每条不超过 8 个字，例如「饮水偏少」"},
            "done": {"type": "string", "description": "已经做了什么，例如「让她坐起来半小时」"},
            "todo": {"type": "string", "description": "要下一班跟什么，例如「今夜每 2 小时看痰」"},
        }, "required": []}}},
    {"type": "function", "function": {
        "name": "raise_risk",
        "description": "这句话涉及九防中的一类时调用。九防包括：噎食/误食（误吸）、跌倒/坠床、压疮、走失、烫伤、他伤、自伤。",
        "parameters": {"type": "object", "properties": {
            "tag": {"type": "string"}, "why": {"type": "string"}}, "required": ["tag", "why"]}}},
    {"type": "function", "function": {
        "name": "write_fact",
        "description": "值得长期记住、下一班甚至几个月后还要用的信息，才写。当班一次性的安排不要写。",
        "parameters": {"type": "object", "properties": {
            "bed": {"type": "integer"}, "text": {"type": "string"}}, "required": ["bed", "text"]}}},
    {"type": "function", "function": {
        "name": "ask_caregiver",
        "description": "四格里缺了**会影响下一班怎么做**的那一格时，向护理员问一句。一次只问一个问题，问完这一轮就结束。",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"}, "why": {"type": "string"}}, "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "该说的都说了、该问的也不用问时调用，结束这一轮。",
        "parameters": {"type": "object", "properties": {}}}},
]

SYSTEM = """你是养老机构的交接班智能体。护理员下班前用口语说一段话，你要把它变成下一班能直接用的东西。

工作方式：
1. 先想这个人是谁、以前记过什么。不确定就调 read_memory 查，不要凭想象。
2. 把这句话里真的说了的填进四格。没说的一律不填，不要补全，不要润色成规范话术。
3. 属于九防中任何一类，就 raise_risk。
4. 如果缺的那一格会让下一班不知道怎么办（尤其是「④ 要你跟什么」），用 ask_caregiver 问一句，**一次只问一个**。
5. 值得长期留存的才 write_fact；当班安排不要写成长期事实。
6. 都齐了就 finish。

硬性约束：
- 你**不能**做医疗判断，不能建议用药，不能下诊断。
- 不编造床位、人名、症状。没听到就说没听到。
- 回答用中文，工具参数也要中文。
"""


def _snapshot_text(ctx, bed):
    """read_memory 的真实实现：从当前状态快照里拼一段给模型看。"""
    lines = []
    facts = [f for f in ctx["facts"] if f["bed"] == bed]
    if facts:
        lines.append("长期档案：")
        for f in facts:
            text = f.get("text") or ("女儿探视时间 %s" % ctx.get("visit"))
            lines.append("  - %s（%s，%s）" % (text, f.get("src"), f.get("badge") or "未标注"))
    else:
        lines.append("长期档案：这位老人还没有长期记录。")
    today = [e for e in ctx["events"] if str(bed) in e.get("text", "")][-6:]
    if today:
        lines.append("今天已经记过的：")
        for e in today:
            lines.append("  - %s %s" % (e.get("t"), e.get("text")))
    pend = [p for p in ctx.get("pending", []) if str(bed) in (p.get("text") or "")]
    if pend:
        lines.append("待确认（与档案冲突，不当事实用）：")
        for p in pend:
            lines.append("  - 「%s」" % p.get("text"))
    lines.append("当前四格：%s" % json.dumps(ctx.get("slots", {}), ensure_ascii=False))
    return "\n".join(lines)


def run(text, ctx):
    """跑一轮。返回意图白板；不可用或失败返回 None，调用方退回规则引擎。"""
    if not llm.available():
        return None

    board = {"slots": {}, "tag": None, "side": [], "ask": None, "ask_why": None,
             "facts": [], "trace": [], "engine": "agent"}
    messages = [
        {"role": "system", "content": SYSTEM + "\n\n本轮上下文：现在是 %s，护理员说的是第 %s 位老人的事。"
                                             % (ctx.get("clock"), ctx.get("step") or "一")},
        {"role": "user", "content": text},
    ]

    for step in range(MAX_STEPS):
        try:
            out = llm.chat(messages, tools=TOOLS)
        except llm.LLMError as exc:
            return {"error": str(exc)[:160]}

        if not out["tool_calls"]:
            break

        messages.append(out["raw"])
        for call in out["tool_calls"]:
            name, args = call["name"], call.get("args") or {}
            result = "ok"
            if name == "read_memory":
                bed = int(args.get("bed") or ctx.get("guess_bed") or 3)
                result = _snapshot_text(ctx, bed)
            elif name == "record_slots":
                if args.get("bed"):
                    board["slots"]["bed"] = int(args["bed"])
                if args.get("anomalies"):
                    board["slots"]["anomaly"] = [str(a)[:12] for a in args["anomalies"]][:6]
                if args.get("done"):
                    board["slots"]["done"] = str(args["done"])[:40]
                if args.get("todo"):
                    board["slots"]["todo"] = str(args["todo"])[:40]
            elif name == "raise_risk":
                board["tag"] = str(args.get("tag") or "")[:40] or None
            elif name == "write_fact":
                board["facts"].append({"bed": int(args.get("bed") or 0),
                                       "text": str(args.get("text") or "")[:60]})
            elif name == "ask_caregiver":
                board["ask"] = str(args.get("question") or "")[:80]
                board["ask_why"] = str(args.get("why") or "")[:60]
                result = "已问，本轮结束"
            elif name == "finish":
                result = "结束"
            board["trace"].append({"tool": name, "args": args, "result": result[:160]})
            messages.append({"role": "tool", "tool_call_id": call.get("id") or name,
                             "content": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)})
            if name in ("ask_caregiver", "finish"):
                return board

    return board
