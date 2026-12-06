#!/usr/bin/env python3
"""给日历铺几天历史记录：12/1–12/5 的护理记录，全部走护理端真流程。

    # 先停掉服务（同一个 memory.db 别两头写），再跑：
    python scripts/seed_calendar_history.py

做法：把 domain.clock.now 临时换成那一天那一刻，然后调 handover.note_care /
open_risk / close_open —— 业务代码并不知道自己在「过去」，所以写进去的
护理记录、审计、未闭合记录，和服务端上手动记的完全一样（时间戳也是真的过去）。
跑完把时钟换回来、落库。
"""
import datetime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def find_repo(start):
    """脚本在项目根 脚本/ 下，代码在 接班/ 里；两种层级都认。"""
    seen = []
    cur = start
    for _ in range(4):
        seen.append(cur)
        for cand in [cur] + [os.path.join(cur, name) for name in os.listdir(cur)
                             if os.path.isdir(os.path.join(cur, name))]:
            if os.path.isfile(os.path.join(cand, "server", "domain", "state.py")):
                return cand
        cur = os.path.dirname(cur)
    raise SystemExit("找不到 server/domain/state.py，确认脚本放在项目里；找过：%s" % seen)


ROOT = find_repo(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

from domain import clock, core, handover, memory, state  # noqa: E402
import org  # noqa: E402

WHO = {"role": "nurse", "name": "李秀莲", "id": "HL-0731", "bed": None}
REAL_NOW = clock.now
TZ = datetime.datetime.now().astimezone().tzinfo

# (日, 时, 分, 床, 类型, 原话)
RECORDS = [
    # 12/1 周二
    (1, 7, 40, 3, "meal", "早饭喝了半碗小米粥，说不想吃鸡蛋"),
    (1, 9, 10, 4, "vital", "血压 142/84，起床后吃了降压药"),
    (1, 10, 20, 7, "act", "扶着助行器在床边站了三分钟，说伤口有点酸"),
    (1, 14, 30, 5, "vital", "午饭后血糖 9.1，比昨天高一点"),
    (1, 15, 10, 8, "act", "下午在活动室叠毛巾，叠得挺整齐"),
    (1, 15, 40, 6, "rest", "午睡两小时，醒了要喝水"),
    # 12/2 周三
    (2, 8, 5, 3, "meal", "早饭吃了两个小包子，情绪不错"),
    (2, 9, 30, 5, "meal", "早饭只喝了豆浆，说没胃口"),
    (2, 10, 15, 6, "act", "擦身换衣，背部皮肤完好，没有发红"),
    (2, 11, 0, 7, "act", "自己扶着床栏坐起来，没叫人"),
    (2, 15, 20, 4, "talk", "女儿来电话，聊了十分钟，挂了以后笑了"),
    (2, 16, 0, 8, "act", "在走廊来回走了两趟，认得回房间的路"),
    # 12/3 周四
    (3, 7, 50, 3, "meal", "早饭呛了一口水，咳了两声，停下来缓了一会儿"),
    (3, 9, 20, 4, "vital", "血压 150/88，头有点晕，让她躺着歇了半小时"),
    (3, 11, 10, 5, "talk", "更正：昨天记的血糖 9.1 是对的，今天复测 8.9"),
    (3, 14, 0, 6, "rest", "午睡后翻身两次，骶尾部皮肤完好"),
    (3, 15, 0, 7, "act", "在助行器帮助下走了十步，说腿沉"),
    (3, 15, 40, 8, "talk", "跟同屋聊了半小时，说起年轻时在纺织厂"),
    # 12/4 周五
    (4, 7, 45, 3, "meal", "早饭吃了小半碗粥，问她女儿叫什么，说不上来"),
    (4, 9, 5, 5, "vital", "空腹血糖 7.2，饭前打了胰岛素"),
    (4, 10, 30, 4, "act", "在阳台晒了二十分钟太阳，说暖和"),
    (4, 14, 20, 6, "rest", "午睡一小时，醒来说想孙子"),
    (4, 15, 10, 7, "act", "扶着墙走到门口，护士扶着回床，没摔"),
    (4, 15, 50, 8, "meal", "晚饭前吃了半块桃酥，说甜的"),
    # 12/5 周六
    (5, 8, 10, 3, "talk", "早上说屋里有人，带她到活动室坐了一会儿，安静了"),
    (5, 9, 40, 4, "vital", "血压 138/82，比昨天稳"),
    (5, 11, 20, 5, "meal", "午饭吃了半碗米饭，菜有点咸，让她多喝水"),
    (5, 13, 40, 6, "act", "上午听收音机，跟着哼了两句"),
    (5, 14, 30, 7, "act", "走了十几步，说比昨天轻松"),
    (5, 15, 30, 8, "meal", "下午加餐吃了半个苹果"),
]

# 一条当天开了、当天关掉的九防：用来验证「关闭要写处理结果」这条流程
RISK_DAY = (4, 7, 55, "3 床 · 九防：噎食", "早饭呛了一口，停下来缓了一会儿")
RISK_CLOSE = (4, 8, 40, "停了固体，改半流质，观察半小时没再呛")


def sync_roster():
    """服务端启动时做的两件事：boot() 起状态，sync_roster() 把名册投影进来。"""
    inst = org.current()
    if not inst:
        raise SystemExit("还没有机构：先跑 scripts/seed_demo.py")
    roster = org.roster(inst["id"])
    state.boot(roster, org.ward_beds(inst["id"]), org.contacts(inst["id"]))
    with state.LOCK:
        state.sync_roster(roster, org.ward_beds(inst["id"]), org.contacts(inst["id"]))
        memory.save(state.STATE)


def at(day, hh, mm):
    """把业务时钟摆到 2026-12-<day> <hh>:<mm>。"""
    moment = datetime.datetime(2026, 12, day, hh, mm, tzinfo=TZ)
    clock.now = lambda: moment


def main():
    sync_roster()
    if not state.residents():
        raise SystemExit("名册是空的：先跑 scripts/seed_demo.py")

    days = {}
    for day, hh, mm, bed, kind, text in RECORDS:
        at(day, hh, mm)
        handover.note_care(bed, text, kind, WHO)
        days.setdefault(day, 0)
        days[day] += 1

    day, hh, mm, text, reason = RISK_DAY
    at(day, hh, mm)
    handover.open_risk(text, reason, clock.shift_of(clock.now())["name"], kind="risk")
    oid = [o["id"] for o in state.STATE["open"] if o["text"] == text and not o["closed"]][0]
    day2, hh2, mm2, note = RISK_CLOSE
    at(day2, hh2, mm2)
    handover.close_open(oid, WHO, note)

    # 时钟换回来，落库
    clock.now = REAL_NOW
    core.tick()
    with state.LOCK:
        memory.save(state.STATE)

    print("每天写了几条：", dict(sorted(days.items())))
    print("事件总数：", len(state.STATE["events"]))
    print("未闭合：", [o["text"] for o in state.STATE["open"] if not o.get("closed")])
    print("已关闭：", [(o["text"], o.get("resolution")) for o in state.STATE["open"] if o.get("closed")])


if __name__ == "__main__":
    main()
