#!/usr/bin/env python3
"""
生成一套演示数据。只在开发/演示环境用，正式部署不要跑。

    DEMO_MODE=1 ./start.sh          # 启动时打开演示模式
    python3 scripts/seed_demo.py    # 再跑一次这个（可重复执行）

它做三件事：
  1. 没有机构就建「金水阳光护理院」；有就沿用。
  2. 补齐楼层、班组、6 张床位、6 位老人、3 个账号（院长/护理员/替班）。
  3. 把账号写进 data/demo.json，登录页据此显示「演示账号」一键登录。

data/demo.json 里有明文演示密码，所以它在 .gitignore 的 data/ 下，不进仓库。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import auth      # noqa: E402
import org       # noqa: E402

ORG_NAME = "金水阳光护理院"
ORG_SHORT = "阳光"
PASSWORD = "jieban2026"

RESIDENTS = [
    {"bed": 3, "name": "王秀兰", "gender": "女", "age": 86,
     "tag": "阿尔茨海默病中期", "note": "她叫王老师，别叫奶奶", "visit": "周三上午"},
    {"bed": 4, "name": "陈桂兰", "gender": "女", "age": 81, "tag": "高血压", "note": ""},
    {"bed": 5, "name": "刘秀英", "gender": "女", "age": 79, "tag": "2 型糖尿病", "note": ""},
    {"bed": 6, "name": "赵秀芝", "gender": "女", "age": 88, "tag": "长期卧床", "note": ""},
    {"bed": 7, "name": "孙尽忠", "gender": "男", "age": 84, "tag": "髋关节术后", "note": ""},
    {"bed": 8, "name": "周玉梅", "gender": "女", "age": 76, "tag": "轻度认知障碍", "note": ""},
]

STAFF = [
    {"username": "zhang", "name": "张院长", "role": "admin", "title": "院长",
     "staff_no": "YZ-001", "label": "院长 · 张院长"},
    {"username": "lixiulian", "name": "李秀莲", "role": "nurse", "title": "早班护理员",
     "staff_no": "HL-0731", "label": "护理员 · 李秀莲"},
    {"username": "xiaozhou", "name": "小周", "role": "relief", "title": "夜班替班",
     "staff_no": "HL-0812", "label": "替班 · 小周"},
]


def ensure_org():
    inst = org.current()
    if inst:
        print("机构已存在：%s" % inst["name"])
        return inst["id"]
    org_id = org.create_org(ORG_NAME, ORG_SHORT, actor="演示数据")
    print("已建机构：%s" % ORG_NAME)
    return org_id


def ensure_floor_team(org_id):
    floors = {f["name"]: f["id"] for f in org.floors(org_id)}
    floor_id = floors.get("2 楼") or floors.get("一楼")
    if not floor_id:
        floor_id = org.create_floor(org_id, "2 楼", "演示数据")
    if floors.get("一楼") and not floors.get("2 楼"):
        org.rename_floor(org_id, floor_id, "2 楼", "演示数据")
    # 工作区：A1 号楼 2 楼，A12001–A12015，一层 15 间
    org.set_floor_area(org_id, floor_id, "A1", 2, "A12001", "A12015", "演示数据")
    teams = {t["name"]: t["id"] for t in org.teams(org_id)}
    team_id = teams.get("甲班")
    if not team_id:
        team_id = org.create_team(org_id, "甲班", floor_id, "演示数据")
    return floor_id, team_id


def ensure_beds(org_id, floor_id, team_id):
    out = {}
    for row in org.beds(org_id, active_only=False):
        out[int(row["code"])] = row["id"]
    for r in RESIDENTS:
        code = r["bed"]
        if code in out:
            continue
        out[code] = org.create_bed(org_id, code, "A120%02d" % (code - 2), floor_id, team_id, "演示数据")
    return out


def ensure_residents(org_id, beds):
    existing = {}
    for row in org.residents(org_id):
        if row.get("bed_code"):
            existing[int(row["bed_code"])] = row
    for r in RESIDENTS:
        bed_id = beds[r["bed"]]
        if r["bed"] in existing:
            continue
        org.create_resident(org_id, {
            "name": r["name"], "gender": r["gender"], "age": r["age"],
            "tag": r["tag"], "note": r["note"], "visit_slot": r.get("visit") or "周三上午",
            "bed_id": bed_id,
        }, "演示数据")


def ensure_staff(org_id):
    password_hash = auth.hash_password(PASSWORD)
    accounts = []
    for s in STAFF:
        person = org.staff_by_username(s["username"])
        if person:
            org.update_staff(org_id, person["id"], {
                "display_name": s["name"], "role": s["role"], "title": s["title"],
                "staff_no": s.get("staff_no"),
                "active": True,
            }, "演示数据", password_hash)
            print("账号已存在，已重置密码：%s" % s["username"])
        else:
            org.create_staff(org_id, {
                "display_name": s["name"], "role": s["role"], "title": s["title"],
                "username": s["username"], "staff_no": s.get("staff_no"),
            }, password_hash, "演示数据")
            print("已建账号：%s / %s" % (s["username"], PASSWORD))
        accounts.append({
            "label": s["label"], "role": s["role"], "username": s["username"],
            "password": PASSWORD,
        })
    return accounts


def main():
    org.init()
    auth.init()
    org_id = ensure_org()
    floor_id, team_id = ensure_floor_team(org_id)
    beds = ensure_beds(org_id, floor_id, team_id)
    ensure_residents(org_id, beds)
    accounts = ensure_staff(org_id)

    data_dir = os.path.join(ROOT, "data")
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "demo.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"org": ORG_NAME, "accounts": accounts}, fh, ensure_ascii=False, indent=2)
    print("\n演示数据就绪：%d 位老人，%d 个账号" % (len(RESIDENTS), len(accounts)))
    print("登录页会显示「演示账号」；请用 DEMO_MODE=1 启动服务。")
    print("账号文件：%s" % path)


if __name__ == "__main__":
    main()
