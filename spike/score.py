#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
「接班」Spike · ASR 关键词召回率评分器
------------------------------------------------
用途：把任意 ASR（云服务 / 浏览器 / 本地模型）的识别结果粘贴进来，
      算「关键槽位召回率」。这是决定走方案 A 还是方案 B 的唯一依据。

用法：
    python3 score.py                # 交互式，逐个粘贴 5 段识别结果
    python3 score.py --case T2      # 只测某一段
    python3 score.py --demo         # 看示例输出（用理想文本自测）

判定标准（写进项目说明书 6.2）：
    ≥ 90%  → A 通过，按原方案走（自由口述）
    70–90% → B 有条件通过，加「槽位确认」交互
    < 70%  → C 不通过，启动方案 B 为主形态
"""

import re
import sys
import argparse
import unicodedata

# ────────────────────────────────────────────────────────────
# 测试用例与答案键
# 每个槽位 = (给人看的名字, [可接受的表述列表])
# 命中任一表述即算召回
# ────────────────────────────────────────────────────────────
CASES = {
    "T1": {
        "name": "标准普通话（对照组 · 测上限）",
        "script": "三床王秀兰今天喝水比较少，晚上需要观察痰液情况。五床不吃香菜。",
        "note": "清晰、有停顿、无口音。这一段拿不到满分，说明链路本身有问题。",
        "slots": [
            ("床号 3",   ["三床", "3床"]),
            ("床号 5",   ["五床", "5床"]),
            ("姓名",     ["王秀兰"]),
            ("饮水少",   ["喝水比较少", "喝水少", "水少", "饮水少"]),
            ("痰",       ["痰液", "痰"]),
            ("忌口香菜", ["不吃香菜", "香菜"]),
        ],
    },
    "T2": {
        "name": "河南口音（核心场景 · 决定成败）",
        "script": "三床那个老太太今儿个水没咋喝，黑家你勤看着点，咳得有点黄。五床别给恁放香菜啊。",
        "note": "「今儿个」「没咋喝」「黑家（夜里）」「恁」——这一段的召回率最有决策价值。",
        "slots": [
            ("床号 3",   ["三床", "3床"]),
            ("床号 5",   ["五床", "5床"]),
            ("饮水少",   ["水没咋喝", "没咋喝", "水没喝", "没喝"]),
            ("咳/黄痰",  ["咳", "黄"]),
            ("时间夜里", ["黑家", "夜里", "晚上"]),
            ("忌口香菜", ["香菜"]),
        ],
    },
    "T3": {
        "name": "赶下班 · 快语速 · 无序（真实工作状态）",
        "script": "呃那个……三床今天有点闹，水也不咋喝，你晚上看着点啊，还有那个谁五床说不吃香菜别放，对了三床好像有点痰。",
        "note": "信息重复、顺序乱、有「那个谁」。测系统能不能在噪声里抓住主线。",
        "slots": [
            ("床号 3",   ["三床", "3床"]),
            ("床号 5",   ["五床", "5床"]),
            ("饮水少",   ["水也不咋喝", "水少", "不咋喝"]),
            ("痰",       ["痰"]),
            ("忌口香菜", ["香菜"]),
        ],
    },
    "T4": {
        "name": "老人语气（床边场景 · 测意图而非字面）",
        "script": "我……我妈……怎么还不来接我呀？",
        "note": "放慢、含糊、句尾拖音。这一段不测提取，测「能不能听懂意图」。",
        "slots": [
            ("意图：找母亲", ["我妈", "妈", "接我"]),
            ("情绪：等待/焦虑", ["还不来", "还不接", "什么时候"]),
        ],
    },
    "T5": {
        "name": "关键信息密集（测极限）",
        "script": "三床王秀兰喝水少夜间盯痰，五床李建国血糖高别给甜的，七床不吃香菜，八床下午三点要看儿子。",
        "note": "4 个床号 + 4 件事。测多实体、多属性时的准确率衰减。",
        "slots": [
            ("床号 3",   ["三床", "3床"]),
            ("床号 5",   ["五床", "5床"]),
            ("床号 7",   ["七床", "7床"]),
            ("床号 8",   ["八床", "8床"]),
            ("姓名",     ["王秀兰"]),
            ("饮水/痰",  ["喝水少", "水少", "痰"]),
            ("血糖忌甜", ["血糖", "甜的", "甜"]),
            ("忌口香菜", ["香菜"]),
            ("三点看儿子", ["三点", "儿子"]),
        ],
    },
}


# ────────────────────────────────────────────────────────────
# 归一化：全角转半角、去标点与空白、繁简不处理（保持简单可解释）
# ────────────────────────────────────────────────────────────
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\s，。！？、；：""''（）()\.,!?;:~…\-—]", "", text)
    return text


def score_case(case_id: str, recognized: str) -> dict:
    case = CASES[case_id]
    text = normalize(recognized)
    hits, misses = [], []
    for label, variants in case["slots"]:
        if any(normalize(v) in text for v in variants):
            hits.append(label)
        else:
            misses.append(label)
    total = len(case["slots"])
    return {
        "case_id": case_id,
        "name": case["name"],
        "total": total,
        "hit": len(hits),
        "recall": len(hits) / total if total else 0.0,
        "hits": hits,
        "misses": misses,
        "text_len": len(text),
    }


def bar(ratio: float, width: int = 20) -> str:
    filled = int(round(ratio * width))
    return "█" * filled + "·" * (width - filled)


def print_case_result(r: dict) -> None:
    print(f"\n  {r['case_id']} · {r['name']}")
    print(f"  {bar(r['recall'])}  {r['recall']*100:5.1f}%  ({r['hit']}/{r['total']})")
    if r["hits"]:
        print(f"  ✅ 命中：{'、'.join(r['hits'])}")
    if r["misses"]:
        print(f"  ❌ 漏掉：{'、'.join(r['misses'])}")


def verdict(overall: float) -> tuple:
    if overall >= 0.90:
        return ("A", "通过 —— 按原方案走：自由口述，系统自动抽取")
    if overall >= 0.70:
        return ("B", "有条件通过 —— 加「槽位确认」：系统把关键字段复述给护理员点头")
    return ("C", "不通过 —— 启动方案 B 为主形态：口述 + 槽位确认 + 结构化补全")


def main():
    ap = argparse.ArgumentParser(description="ASR 关键词召回率评分器")
    ap.add_argument("--case", help="只测某一段，如 T2")
    ap.add_argument("--demo", action="store_true", help="用理想文本自测（验证脚本本身没问题）")
    args = ap.parse_args()

    target = [args.case] if args.case else list(CASES.keys())
    for c in target:
        if c not in CASES:
            sys.exit(f"未知用例 {c}，可选：{', '.join(CASES)}")

    print("=" * 64)
    print("  「接班」Spike · ASR 关键词召回率")
    print("=" * 64)

    results = []
    for case_id in target:
        case = CASES[case_id]
        print(f"\n─── {case_id} · {case['name']} ───")
        print(f"  请照着念：")
        print(f"  「{case['script']}」")
        print(f"  ℹ️  {case['note']}")

        if args.demo:
            recognized = case["script"]
            print(f"\n  【demo 模式】用原文自测")
        else:
            print(f"\n  粘贴该段的 ASR 识别结果，回车结束：")
            try:
                recognized = input("  > ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n  已中断")
                break
            if not recognized:
                print("  （空，跳过）")
                continue

        print(f"\n  识别结果：{recognized}")
        r = score_case(case_id, recognized)
        results.append(r)
        print_case_result(r)

    if not results:
        print("\n没有有效结果")
        return

    # ── 汇总 ──
    total_slots = sum(r["total"] for r in results)
    total_hit = sum(r["hit"] for r in results)
    overall = total_hit / total_slots if total_slots else 0.0

    print("\n" + "=" * 64)
    print("  汇总")
    print("=" * 64)
    for r in results:
        print(f"  {r['case_id']}  {bar(r['recall'], 16)}  {r['recall']*100:5.1f}%")

    print(f"\n  总体召回率：{overall*100:.1f}%  ({total_hit}/{total_slots})")

    code, msg = verdict(overall)
    print(f"\n  ┌{'─'*58}┐")
    print(f"  │ 判定：方案 {code}")
    print(f"  │ {msg}")
    print(f"  └{'─'*58}┘")

    # ── 单独看 T2（河南口音）──────────────────────────────
    t2 = next((r for r in results if r["case_id"] == "T2"), None)
    if t2 and not args.case:
        print(f"\n  ⚠️  注意 T2（河南口音）单独召回率：{t2['recall']*100:.1f}%")
        if t2["recall"] < overall - 0.10:
            print("     明显低于平均 → 口音是主要瓶颈，方案 B 的槽位确认必须做")
        if t2["misses"]:
            print(f"     漏掉的是：{'、'.join(t2['misses'])}")

    print("\n  下一步：把总体召回率与 T2 结果填入项目说明书 6.2 节。\n")


if __name__ == "__main__":
    main()
