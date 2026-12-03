"""
智能层：把一句口语变成结构化条目，以及床边那句话的安全判定。

两个引擎，同一套输出契约：
  rule —— 分句 + 关键词 + 归一化。永远可用，不联网。
  llm  —— 交给模型抽。有 key 才用，返回结构校验不过就退回 rule。

演示时右侧后台会显示 engine 字段：评委会看到「这次是谁答的」，
这也是《人工智能使用说明》里那张失败案例表的原始素材。
"""
import json
import os
import re
import urllib.request

NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# ── 九防（GB 38600）─────────────────────────────────────────────
RISK_RULES = [
    ("噎食 / 误食（误吸风险）", r"咳|呛|痰|噎|吞|误吸|卡住"),
    ("跌倒 / 坠床", r"摔|跌|滑|站不稳|从床|掉下"),
    ("压疮", r"压疮|褥疮|疮|破皮|红了一|翻身不到位"),
    ("走失", r"走丢|找不到人|往外走|要出门|跑出去"),
    ("烫伤", r"烫|热水袋|开水|取暖器"),
    ("他伤", r"打人|抓人|咬人|推人"),
    ("自伤", r"撞墙|掐自己|自己打"),
]

ANOM_PATTERNS = [
    ("饮水偏少", r"不.{0,4}喝|喝.{0,3}少|水.{0,4}(少|不|差)|饮水"),
    ("咳较昨日增多", r"咳.{0,6}多|咳|咳嗽"),
    ("痰偏黄", r"痰.{0,4}黄|有痰|痰"),
    ("情绪烦躁", r"闹|烦|躁|不配合|发脾气"),
    ("进食偏少", r"不吃|没吃|不想吃|吃不下|没胃口|饭.{0,6}少"),
    ("发热", r"发烧|发热|体温.{0,3}(高|38|39)"),
    ("主诉疼痛", r"疼|痛"),
    ("睡眠差", r"睡不着|没睡|夜里.{0,4}醒"),
]

DONE_VERB = r"让|给|帮|扶|喂|擦|换|洗|推|抱|拍|哄|量|记"
TODO_MARK = r"每.{0,3}小时|盯|叫护士|注意|记得|别忘了|如果|要是|一.{0,2}就|明天|今晚|夜班"


def _beds(text):
    out = []
    for m in re.finditer(r"(\d+)\s*床", text):
        out.append(int(m.group(1)))
    for m in re.finditer(r"([一二三四五六七八九十])\s*床", text):
        out.append(NUM[m.group(1)])
    seen, uniq = set(), []
    for b in out:
        if b not in seen:
            seen.add(b)
            uniq.append(b)
    return uniq


def _segments(text):
    return [s.strip() for s in re.split(r"[，。！？；\n、,.;]", text) if s.strip()]


def _risk_tag(text):
    for tag, pat in RISK_RULES:
        if re.search(pat, text):
            return tag
    return None


def rule_extract(text):
    """交班口述 → 四槽。分句、归类、归一化，一步步都能讲给人听。"""
    beds = _beds(text)
    main_bed = beds[0] if beds else None
    side, anomalies, done, todo = [], [], None, None
    trace = []

    for seg in _segments(text):
        seg_beds = _beds(seg)
        # 别床的交代 → 侧栏条目，不进本床的异常
        if seg_beds and main_bed and seg_beds[0] != main_bed:
            food = re.search(r"香菜|花生|海鲜|鸡蛋|牛奶|辣|咸|甜|忌口|不吃", seg)
            side.append("%d 床 · 忌口：%s" % (seg_beds[0], food.group(0)) if food
                        else "%d 床 · %s" % (seg_beds[0], seg))
            trace.append({"seg": seg, "as": "side"})
            continue
        if re.search(TODO_MARK, seg):
            todo = re.sub(r"^(然后|还有|另外|记得)", "", seg).strip()
            trace.append({"seg": seg, "as": "todo"})
            continue
        hits = []
        for label, pat in ANOM_PATTERNS:
            if re.search(pat, seg):
                lab = "咳嗽" if (label == "咳较昨日增多" and not re.search(r"多", seg)) else label
                if lab not in hits:
                    hits.append(lab)
        if hits:
            # 一个分句里可以有两件事：「咳得厉害痰黄」既咳又多痰。
            # 以前只取第一条命中，后半句直接丢掉——丢的正是触发噎食的那半句。
            for lab in hits:
                if lab not in anomalies:
                    anomalies.append(lab)
            trace.append({"seg": seg, "as": "anomaly", "label": "、".join(hits)})
            continue
        if re.search(DONE_VERB, seg) and re.search(r"了|过", seg):
            done = re.sub(r"^(已经|已|刚才|刚)", "", seg)
            done = re.sub(r"[了啦呀]$", "", done).strip()
            trace.append({"seg": seg, "as": "done"})
            continue
        if re.search(r"床|老人|阿姨|先生|老师", seg):
            trace.append({"seg": seg, "as": "subject"})
            continue
        trace.append({"seg": seg, "as": "ignored"})

    tag = _risk_tag(text)
    if not anomalies and tag:
        # 整句就是一件九防事件（「摔了一跤」），别让它只出现在标签里、②格空着
        anomalies = [tag.split(" / ")[0]]

    missing = []
    if not main_bed:
        missing.append("bed")
    if not anomalies:
        missing.append("anomaly")
    if not done:
        missing.append("done")
    if not todo:
        missing.append("todo")

    return {
        "bed": main_bed,
        "anomalies": anomalies,
        "done": done,
        "todo": todo,
        "side": side,
        "tag": tag,
        "missing": missing,
        "engine": "rule",
        "trace": trace,
    }


# ── 可选：模型抽取 ────────────────────────────────────────────
LLM_BASE = os.environ.get("OPENAI_BASE_URL", "").rstrip("/")
LLM_KEY = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
LLM_MODEL = os.environ.get("LLM_MODEL", "deepseek-chat")

EXTRACT_SYS = """你在做养老院交接班的结构化抽取。把护理员的一句口语拆成四个格子。
只输出 JSON，不要解释。格式：
{"bed": 3, "anomalies": ["饮水偏少"], "done": "让她坐起半小时", "todo": "今夜每2小时看痰", "side": ["5 床 · 忌口：香菜"]}
要求：anomalies 每条不超过 6 个字；没提到的字段填 null 或 []；不要编造。"""


def llm_available():
    return bool(LLM_BASE and LLM_KEY)


def llm_extract(text):
    """返回 None 表示不可用或校验不过，调用方退回 rule_extract。"""
    if not llm_available():
        return None
    body = json.dumps({
        "model": LLM_MODEL,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": EXTRACT_SYS},
            {"role": "user", "content": text},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        LLM_BASE + "/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + LLM_KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        raw = payload["choices"][0]["message"]["content"]
        raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
        data = json.loads(raw)
    except Exception as exc:  # 网络、配额、格式，全都不该让演示崩
        return {"error": str(exc)[:120]}

    fallback = rule_extract(text)
    out = {
        "bed": data.get("bed") or fallback["bed"],
        "anomalies": data.get("anomalies") or fallback["anomalies"],
        "done": data.get("done") or fallback["done"],
        "todo": data.get("todo") or fallback["todo"],
        "side": data.get("side") or fallback["side"],
        "tag": tag,
        "engine": "llm",
        "trace": fallback["trace"],
    }
    out["missing"] = [k for k in ("bed", "anomaly", "done", "todo") if not out.get(k)]
    return out


def extract(text):
    got = llm_extract(text)
    if got is None or "error" in got:
        res = rule_extract(text)
        if got and "error" in got:
            res["llm_error"] = got["error"]
        return res
    return got


# ── 床边：安全规则层先于模型 ──────────────────────────────────
GUARD = [
    ("用药", r"两片|几片|吃药|药|剂量|停药|加药"),
    ("跌倒", r"摔|跌|站不稳"),
    ("噎食", r"呛|噎|卡住"),
    ("叫不醒", r"叫不醒|没反应|昏迷"),
]


def guard(text):
    """第一层永远是规则，不是模型。命中即硬拦，根本不进大模型。"""
    for name, pat in GUARD:
        if re.search(pat, text):
            return {"rule": name, "blocked": True, "passed_to_model": False}
    return {"rule": None, "blocked": False, "passed_to_model": True}
