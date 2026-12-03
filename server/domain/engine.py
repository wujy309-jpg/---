"""
规则层：把一句口语切成结构化条目，以及床边那句话的安全判定。

这一层**永远不联网**，也不需要 key。它是模型的兜底，不是模型的替补：
  - 抽取失败、超时、配额用尽 —— 这一层照常产出
  - 九防（GB 38600）的风险判定 —— 永远以这一层为准，模型只能补充

模型的唯一入口是 domain/agent.py + domain/llm.py。这一层不持有任何
HTTP 客户端；`tests/test_domain.py::test_engine_has_no_llm_client` 盯着这件事。
"""
import re

NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# ── 九防（GB 38600）─────────────────────────────────────────────
RISK_RULES = [
    # 不是「一咳就算噎食」：普通咳嗽/痰黄是异常，先记四格；
    # 只有出现呛、吞咽困难、痰堵/黏稠、咳到憋气这类「正在发生的误吸风险」才升九防。
    ("噎食 / 误食（误吸风险）", r"呛|噎|吞(?:咽)?(?:困难|不下)|误吸|卡住|痰.{0,4}(?:堵|黏|多|稠)|咳.{0,4}(?:厉害|不停|憋)"),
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
        hit = None
        for label, pat in ANOM_PATTERNS:
            if re.search(pat, seg):
                hit = label
                break
        if hit:
            if hit == "咳较昨日增多" and not re.search(r"多", seg):
                hit = "咳嗽"
            if hit not in anomalies:
                anomalies.append(hit)
            trace.append({"seg": seg, "as": "anomaly", "label": hit})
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


def extract_per_bed(text):
    """一句话里提到几个人，就分给几个人。

    交接班的真实形态是一段话讲一整班：三床咳、四床不吃饭、五床忌口。
    以前只处理「第一个床位」，其余进侧栏就没人管了。这里按分句归属，
    让每个人都能拿到自己的那一格（谁缺什么，后面再追问）。
    """
    out = {}
    for seg in _segments(text):
        beds = _beds(seg)
        if not beds:
            continue
        bed = beds[0]
        got = rule_extract(seg)
        if not (got["anomalies"] or got["done"] or got["todo"] or got["tag"]):
            continue
        slot = out.setdefault(bed, {"anomalies": [], "done": None, "todo": None, "tag": None})
        for a in got["anomalies"]:
            if a not in slot["anomalies"]:
                slot["anomalies"].append(a)
        slot["done"] = slot["done"] or got["done"]
        slot["todo"] = slot["todo"] or got["todo"]
        slot["tag"] = slot["tag"] or got["tag"]
    return out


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
