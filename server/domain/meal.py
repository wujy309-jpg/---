"""进食记录：换算、分类、落账。**不联网，不要 key。**

这一层面对的是「一餐」，只做四件事：

    1. 把模型/前端给的「这一份」换成「每 100 克」，并把每个数夹进合理范围
    2. 按吃了多少折算出实际摄入
    3. 给结构标签（缺蔬菜 / 没有优质蛋白 / 油脂偏高 …）与质地标签（黏糯 / 带骨刺 …）
    4. 写进三层记忆：meals 一行、event 一条、audit 一条；必要时开一条未闭合事项

三条刻意的边界：

  * **不做营养评分，不下诊断。** 只说「这一餐有什么、缺什么」，不说「营养状况良」。
  * **质地只是提示，不是判定。** 吃了年糕不等于噎食；九防仍然只由 engine.py 的
    口述规则判定。这里给的是「这一餐吃起来是什么质地」，帮下一班多看一眼。
  * **照片证明不了吃了多少。** 所以 eat 档位由护理员选，不从这里推断。

换算一律先落到「每 100 克」再乘克数：克数是会改的（模型估 180，人看着像 250），
存绝对值的话每次加减都要反推，来回几次数字会漂。这是从参考实现里学到的：每 100 克
是这道菜的属性，改克数只乘一次。
"""
import re

from .core import (STATE, add_audit, add_event, cur, day_key, person,
                   resident_label, resident_name, shift_info, stamp, stamp_iso)

MAX_ITEMS = 12

# 吃了多少。用行为判，不用热量判——一碗粥和一盘菜不是一个量级，
# 拿固定卡路里线去判会冤枉人。
EATEN = (("全部", 1.0), ("大半", 0.7), ("少量", 0.3), ("没吃", 0.0))
LOW_EATEN = 2                     # 少量 / 没吃 算「进食偏少」

SLOTS = ("早餐", "午餐", "晚餐", "加餐")

# 营养类型：界面上一行一个字，不做评分。
KINDS = {
    "staple": "谷薯", "protein": "肉蛋鱼豆", "veg": "蔬菜", "fruit": "水果",
    "dairy": "奶类", "fat": "油脂", "soup": "汤", "drink": "饮料", "snack": "点心",
    "other": "其他",
}
# 放进来的别名，模型写中文也认
KIND_ALIAS = {"谷薯": "staple", "主食": "staple", "肉蛋鱼豆": "protein", "蛋白": "protein",
              "肉": "protein", "蔬菜": "veg", "水果": "fruit", "奶": "dairy",
              "油脂": "fat", "汤": "soup", "饮料": "drink", "点心": "snack"}

TEXTURE_LABEL = {"soft": "软烂", "normal": "普通", "dry": "干硬",
                 "sticky": "黏糯", "bony": "带骨刺", "whole": "整颗圆滑"}

# 名字就能认出来的质地。比模型稳：模型可能没注意到鱼刺。
NAME_TEXTURE = (
    (r"汤圆|年糕|粽子|糯米|八宝饭|麻薯|驴打滚", "sticky"),
    (r"鱼|排骨|鸡腿|鸡块|鸭|骨", "bony"),
    (r"葡萄|圣女果|小番茄|荔枝|龙眼|花生|汤圆|蛋黄", "whole"),
    (r"饼干|锅巴|馍|烧饼|坚果|瓜子|油条", "dry"),
    (r"粥|蒸蛋|蛋羹|豆腐|烂面|糊|羹", "soft"),
)

# 名字兜底分类。先主食后菜，别把「蛋炒饭」认成蛋白。
NAME_KIND = (
    (r"饭|面|粥|馒头|花卷|包|饺|馄饨|饼|粉|年糕|红薯|山药|玉米|土豆", "staple"),
    (r"鱼|肉|鸡|鸭|蛋|豆腐|豆浆|豆干|豆皮|腐竹|虾|蟹|牛|猪|羊|肝|血", "protein"),
    (r"青菜|白菜|菠菜|油菜|生菜|芹|茄|瓜|豆角|萝卜|西兰花|笋|菌|菇|木耳|海带|蔬|菜|青椒", "veg"),
    (r"苹果|香蕉|橙|梨|桃|葡萄|西瓜|草莓|蓝莓|火龙果|芒果|柚", "fruit"),
    (r"牛奶|酸奶|奶|芝士|乳酪", "dairy"),
    (r"汤|羹|粥水", "soup"),
    (r"可乐|雪碧|奶茶|果汁|咖啡|茶|豆浆|饮料", "drink"),
    (r"蛋糕|饼干|面包|酥|糖|点心|糕", "snack"),
)


def _bed(value):
    """床位号可能是 3、"3"、"3 床"、None。统一成 int，认不出来给 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value or None
    if isinstance(value, float):
        return int(value) or None
    hit = re.search(r"(\d+)", str(value or ""))
    return int(hit.group(1)) if hit else None


def _num(raw, key, default=0.0):
    """模型/前端给的值可能是数字、数字字符串、或者干脆没有。不抛异常。"""
    value = raw.get(key) if isinstance(raw, dict) else None
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _clamp(value, low, high):
    return max(low, min(high, value))


def kind_of(name, given=None):
    if given in KINDS:
        return given
    if given in KIND_ALIAS:
        return KIND_ALIAS[given]
    for pattern, kind in NAME_KIND:
        if re.search(pattern, name):
            return kind
    return "other"


def texture_of(name, given=None):
    """名字能认出来的优先，其次才采信模型的眼睛。"""
    for pattern, key in NAME_TEXTURE:
        if re.search(pattern, name):
            return key
    if given in TEXTURE_LABEL:
        return given
    return "normal"


def clean(raw_items):
    """一批菜 → 规范化的「每 100 克」。

    两种输入都吃：模型给的「这一份多少千卡」，或者前端传回来的「每 100 克」。
    一律夹范围——模型会给出 5000 千卡的一碗饭，前端也不可信。
    """
    out = []
    for raw in (raw_items or [])[:MAX_ITEMS]:
        if not isinstance(raw, dict):
            continue
        name = re.sub(r"\s+", " ", str(raw.get("name") or "")).strip()[:24]
        if not name:
            continue
        grams = int(round(_clamp(_num(raw, "grams", 100.0) or 100.0, 1, 3000)))

        if raw.get("kcal100") is not None:
            # 前端已经换算过，只夹一下
            kcal100 = int(round(_clamp(_num(raw, "kcal100"), 0, 900)))
            protein100 = round(_clamp(_num(raw, "protein100"), 0, 100), 1)
            carb100 = round(_clamp(_num(raw, "carb100"), 0, 100), 1)
            fat100 = round(_clamp(_num(raw, "fat100"), 0, 100), 1)
        else:
            protein = _num(raw, "protein")
            carb = _num(raw, "carb")
            fat = _num(raw, "fat")
            kcal = _num(raw, "kcal")
            # 只给了三大营养素时自己算热量：4/4/9 是食品标签的通行算法
            if kcal <= 0:
                kcal = protein * 4 + carb * 4 + fat * 9
            kcal100 = int(round(_clamp(kcal * 100.0 / grams, 0, 900)))
            protein100 = round(_clamp(protein * 100.0 / grams, 0, 100), 1)
            carb100 = round(_clamp(carb * 100.0 / grams, 0, 100), 1)
            fat100 = round(_clamp(fat * 100.0 / grams, 0, 100), 1)

        out.append({
            "name": name,
            "kind": kind_of(name, str(raw.get("kind") or "")),
            "grams": grams,
            "kcal100": kcal100,
            "protein100": protein100,
            "carb100": carb100,
            "fat100": fat100,
            "texture": texture_of(name, str(raw.get("texture") or "")),
        })
    return out


def totals(items, ratio=1.0):
    """这一餐实际吃进去的四个数。整数——少一位有效数字，少一分「看着很精确」的错觉。"""
    factor = _clamp(float(ratio or 0.0), 0.0, 1.0)
    kcal = sum(i["kcal100"] * i["grams"] / 100.0 for i in items) * factor
    protein = sum(i["protein100"] * i["grams"] / 100.0 for i in items) * factor
    carb = sum(i["carb100"] * i["grams"] / 100.0 for i in items) * factor
    fat = sum(i["fat100"] * i["grams"] / 100.0 for i in items) * factor
    return {"kcal": int(round(kcal)), "protein": int(round(protein)),
            "carb": int(round(carb)), "fat": int(round(fat))}


def structure(items):
    """这一餐的结构。只说有什么、缺什么，不打分、不下结论。"""
    if not items:
        return []
    kinds = [i["kind"] for i in items]
    kcal = sum(i["kcal100"] * i["grams"] / 100.0 for i in items)
    fat = sum(i["fat100"] * i["grams"] / 100.0 for i in items)
    staple = sum(i["kcal100"] * i["grams"] / 100.0 for i in items if i["kind"] == "staple")
    out = []
    if ("staple" in kinds or "protein" in kinds) and not ("veg" in kinds or "fruit" in kinds):
        out.append("缺蔬菜")
    if not ("protein" in kinds or "dairy" in kinds):
        out.append("没有优质蛋白")
    if kcal > 0 and fat * 9 / kcal > 0.4:
        out.append("油脂偏高")
    if any(i["kind"] == "drink" and re.search(r"可乐|雪碧|奶茶|果汁|甜|饮料", i["name"]) for i in items):
        out.append("含糖饮料")
    if kcal > 0 and staple / kcal > 0.65:
        out.append("主食为主")
    return out


def textures(items):
    """质地提示。中文标签，去重，去掉「普通」。"""
    seen, out = set(), []
    for item in items:
        key = item.get("texture") or "normal"
        if key == "normal" or key in seen:
            continue
        seen.add(key)
        out.append(TEXTURE_LABEL.get(key, key))
    return out


def summary(items):
    """一条能读完的菜单：米饭 200g、清炒时蔬 150g"""
    return "、".join("%s %dg" % (i["name"], i["grams"]) for i in items)


def today_rows(bed=None):
    """今天（班次日）记过的。给视图和智能体快照用。"""
    day = day_key()
    rows = [m for m in STATE.get("meals") or [] if m.get("day") == day]
    if bed is not None:
        target = _bed(bed)
        rows = [m for m in rows if m.get("bed") == target]
    return rows[-20:]


def record(bed, slot, eaten, items, note, who, engine="manual"):
    """落账。这是唯一写入口，由 state.apply 调。"""
    bed = _bed(bed)
    if not bed:
        raise ValueError("先选是哪一位")
    if not resident_name(bed):
        raise ValueError("名册里没有 %d 床" % bed)

    try:
        slot = int(slot)
    except (TypeError, ValueError):
        slot = 1
    slot = slot if 0 <= slot < len(SLOTS) else 1

    try:
        eaten = int(eaten)
    except (TypeError, ValueError):
        eaten = 1
    eaten = eaten if 0 <= eaten < len(EATEN) else 1

    items = clean(items)
    note = re.sub(r"\s+", " ", str(note or "")).strip()[:120]
    if not items and not note:
        raise ValueError("这一餐既没有菜也没有说明，写一句再记")

    ratio = EATEN[eaten][1]
    tot = totals(items, ratio)
    tags = structure(items)
    text = textures(items)
    who_name, who_id = person(who)

    row = {
        "bed": bed, "day": day_key(), "slot": slot, "slotLabel": SLOTS[slot],
        "at": stamp(), "atISO": stamp_iso(), "by": who_name, "byId": who_id,
        "eaten": eaten, "eatenLabel": EATEN[eaten][0], "ratio": ratio,
        "kcal": tot["kcal"], "protein": tot["protein"],
        "carb": tot["carb"], "fat": tot["fat"],
        "items": items, "tags": tags, "textures": text,
        "summary": summary(items), "note": note,
        "engine": engine if engine in ("vision", "manual") else "manual",
    }
    STATE.setdefault("meals", []).append(row)

    # 一条人能读的记录。家属端的时间线只从这里来，所以措辞要能直接看。
    head = row["summary"] or note
    how = "没吃" if eaten == 3 else "吃了%s" % EATEN[eaten][0]
    line = "%s：%s（%s%s）" % (
        row["slotLabel"], head, how,
        "，约 %d kcal · 蛋白 %d g" % (row["kcal"], row["protein"]) if items else "",
    )
    add_event("护理记录", line, "care:meal", bed=bed)
    add_audit(who_name, "进食记录 · %s %s" % (resident_label(bed), row["slotLabel"]),
              "", line, row["engine"], by_id=who_id)

    _flag_low_intake(bed, eaten)
    return row


def _flag_low_intake(bed, eaten):
    """吃得少要有人管。但只在两处动手，别把交班单塞满。"""
    if eaten < LOW_EATEN:
        return

    # ① 正在交这位 —— 直接进这一班的异常格
    slots = cur().get("slots") or {}
    if _bed(slots.get("bed")) == bed:
        anomalies = slots.setdefault("anomaly", [])
        if "进食偏少" not in anomalies:
            anomalies.append("进食偏少")

    # ② 连着两餐都少 —— 开一条未闭合事项，下一班得有人评估
    recent = [m for m in (STATE.get("meals") or []) if m.get("bed") == bed][-2:]
    if len(recent) == 2 and all(m.get("eaten", 0) >= LOW_EATEN for m in recent):
        from .handover import open_risk          # 局部 import：避免模块级环
        open_risk("%d 床 连续两餐进食偏少，需评估营养风险" % bed,
                  "营养", shift_info()["name"], kind="task")
