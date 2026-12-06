"""
交班智能体。不是「调一次模型抽字段」，是让模型在工具循环里自己决定：

    听完这句话 → 要不要先查这个人的旧档案 → 四格能填几个 →
    缺的那格要不要追问 → 属于九防哪一类 → 有什么值得长期记住

工具是它唯一能动世界的方式，而且**它动不了状态**：所有工具都写到一块白板上，
由 state.py 看过之后才真正落库。这样模型再飘，也越不过规则层。

风险判定例外：九防标签**永远以规则层为准**，模型只是补充。
"我们没有让模型决定一件事算不算风险。"
"""
import base64
import json
import re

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
7. 你能看到照片记下的进食（read_memory 里「今天照片记下的进食」）。它和你听到的不一致时，
   指出来，并且说明「照片上看」——照片是观察，不是护理员说过的话。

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
    today = [e for e in ctx["events"]
             if e.get("bed") == bed or (e.get("bed") is None and str(bed) in (e.get("text") or ""))][-6:]
    if today:
        lines.append("今天已经记过的：")
        for e in today:
            lines.append("  - %s %s" % (e.get("t"), e.get("text")))
    meals = [m for m in (ctx.get("meals") or []) if m.get("bed") == bed][-4:]
    if meals:
        lines.append("今天照片记下的进食：")
        for m in meals:
            what = m.get("summary") or m.get("note") or "没记菜名"
            extra = "，约 %d kcal" % m.get("kcal", 0) if m.get("items") else ""
            lines.append("  - %s %s（%s%s）" % (m.get("slotLabel"), what, m.get("eatenLabel"), extra))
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


# ─────────────────────── 第二只耳朵之外：眼睛 ───────────────────────
# 交班智能体只听得见。这一层让它看得见一餐：照片 → 结构化的一餐。
# 它仍然**碰不到状态**：只返回建议，由护理员确认后才走 state.apply。
MEAL_SYSTEM = """
你是帮养老机构护理员记进食的营养助手。看这张餐盘照片，认出能吃的东西，一道一行。

每道菜给这些字段：
- name     中文家常叫法（清蒸鲈鱼、白粥、炒青菜）。拿不准就写最像的那个，别写「未知食物」。
- kind     staple 谷薯 / protein 肉蛋鱼豆 / veg 蔬菜 / fruit 水果 / dairy 奶 /
           fat 油脂 / soup 汤 / drink 饮料 / snack 点心
- grams    这一份「能吃的部分」的估计克数，不含骨头、壳、包装、餐具。
           锚：一碗米饭约 200 克；一小盘炒菜约 150 克；一个鸡蛋约 50 克；一杯奶约 250 克；
           一条鱼的可食部分约为整条的一半。
- kcal     这一份的热量（千卡）；protein / carb / fat 是这一份的克数。
           三个数要能对上热量：蛋白×4 + 碳水×4 + 脂肪×9。
- texture  soft 软烂 / normal 普通 / dry 干硬 / sticky 黏糯 / bony 带骨刺 / whole 整颗圆滑
- certain  0 到 1，你对这道菜的把握

规则：
1. 餐具、餐巾、桌布、包装袋不算；蘸料只有明显一大碗时才单列。
2. 看不清是什么就少列一道，不要凑数。
3. 照片里没有食物，dishes 给空数组。
4. 只输出 JSON，不要解释、不要 Markdown：
   {"dishes":[{"name":"米饭","kind":"staple","grams":200,"kcal":232,"protein":5,
               "carb":52,"fat":1,"texture":"normal","certain":0.9}],
    "note":"这餐里哪一项估得最不准，一句话"}
"""


def _json_block(raw):
    """模型偶尔会裹一层 markdown 代码块，剥掉再解析。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = text.rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        return None


def _vision_error(raw):
    """把模型的错误翻成护理员能懂的一句话。别把 400 原文甩到她脸上。"""
    text = str(raw or "")
    code = 0
    hit = re.search(r"HTTP\s+(\d{3})", text)
    if hit:
        code = int(hit.group(1))
    if code == 401:
        return "识别服务的 key 不对或已失效（401）。"
    if code == 402:
        return "识别服务的余额不够了（402）。"
    if code == 413:
        return "照片太大了，重拍一张。"
    if code == 429:
        return "拍得太勤或者问得太快（429），过一会儿再试。"
    if code in (400, 404, 422) and re.search(r"image|vision|content|modal", text, re.I):
        return "这个模型看不了图（%d），换一个支持图片的模型，或者手填。" % code
    if 500 <= code < 600:
        return "识别服务出错了（%d），等会儿再试。" % code
    if re.search(r"timed? ?out|timeout", text, re.I):
        return "等太久了：网络慢或者照片太大。"
    return "识别没成功：%s" % (text[:80] or "未知原因")


def meal_proposal(jpeg, mime="image/jpeg", timeout=None):
    """一张图 → 一餐的建议。只返回建议，**不写状态**。

    返回 {"ok": True, "dishes": [...], "note": str, "model": str}
      或 {"ok": False, "error": str, "fallback": "manual"}
    「没配视觉模型」不是异常，是一种正常状态：前端据此切成手填。
    """
    if not llm.vision_available():
        return {"ok": False, "fallback": "manual",
                "error": "还没配会看图的模型（LLM_VISION_MODEL），可以手填。"}
    if not jpeg:
        return {"ok": False, "fallback": "manual", "error": "这张照片读不出来，换一张。"}

    encoded = base64.b64encode(jpeg).decode("ascii")
    messages = [
        {"role": "system", "content": MEAL_SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": "这是这一餐，帮我看看都是什么、大概多少。"},
            {"type": "image_url",
             "image_url": {"url": "data:%s;base64,%s" % (mime or "image/jpeg", encoded)}},
        ]},
    ]
    try:
        got = llm.vision_chat(messages, timeout=timeout)
    except llm.LLMError as exc:
        return {"ok": False, "fallback": "manual", "error": _vision_error(str(exc))}

    data = _json_block(got.get("content") or "")
    if not data:
        return {"ok": False, "fallback": "manual",
                "error": "模型没按格式回答，再试一次，或者手填。"}
    dishes = data.get("dishes")
    if dishes is None:
        dishes = data.get("items") or []
    if not isinstance(dishes, list):
        dishes = []
    return {"ok": True, "dishes": dishes, "note": str(data.get("note") or "")[:120],
            "model": llm.VISION_MODEL}
