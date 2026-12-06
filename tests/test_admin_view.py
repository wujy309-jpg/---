"""
院长端视图的回归测试。

这一套盯的是「院长看到的数字必须对得上」：
    覆盖三段相加等于在院人数、回执差额只算她签过的那几张单、
    改过的条目里不混补录、明细条数和数字同源、列表按时间排。

    cd repo
    python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import fixture                                  # noqa: E402
from domain import memory, state                # noqa: E402

NURSE = {"id": 2, "role": "nurse", "name": "李秀莲", "staffNo": "HL-0731"}
RELIEF = {"id": 3, "role": "relief", "name": "小周", "staffNo": "HL-0812"}


class AdminViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.isolated_db(cls)
        fixture.boot()

    def setUp(self):
        state.reset()

    # ── 小工具 ──
    def say(self, text, who=None):
        state.apply("nurse", who or NURSE, "nurse.say", {"text": text})

    def one_shift(self, bed_text="三床咳得厉害", todo="两小时看一次"):
        self.say(bed_text)
        self.say(todo)
        self.say("都正常")

    def confirm(self):
        state.apply("relief", RELIEF, "nurse.confirm", {})

    def admin(self):
        return state.view_for("admin", "院长")

    # ── 1. 覆盖三段相加必须等于在院人数 ──
    def test_coverage_marks_whether_a_sheet_exists(self):
        """没交班时 started=False：那几位不算「没提到」，只是还没开始。"""
        c = self.admin()["coverage"]
        self.assertFalse(c["started"])
        self.assertEqual(c["total"], len(fixture.ROSTER))
        self.one_shift()
        self.assertTrue(self.admin()["coverage"]["started"])

    def test_yesterdays_sheet_is_not_todays(self):
        """跨天不换单：昨天那张不能算进今天，今天第一次开口要开新单。

        以前 handovers 只按床位做 key，今天说的话会追回到两天前那张单上，
        时间戳也停在两天前；院长端按今天筛，于是院长端 5 条、护理端 6 条。
        """
        import datetime
        from domain import clock
        self.one_shift()
        bed = sorted(state.STATE["handovers"])[0]
        old = clock.now() - datetime.timedelta(days=2)
        state.STATE["handovers"][bed]["atISO"] = old.isoformat(timespec="seconds")
        state.STATE["handovers"][bed]["at"] = old.strftime("%H:%M")
        # 班次日一起往回拨：老单本来就没有 dateKey，这里模拟「两天前生成的那张」
        state.STATE["handovers"][bed]["dateKey"] = old.date().isoformat()

        a = self.admin()
        self.assertEqual(len(a["handovers"]), 0, "昨天那张不能算进今天的看板")
        self.assertEqual(a["stats"]["count"], 0)
        self.assertFalse(a["coverage"]["started"])

        # 换天后重新交这一位：两张单必须不是同一个对象，时间戳要跟着今天走
        self.say("%d 床今天说腿疼，扶了一把" % int(bed))
        self.say("今晚盯着别让他下床")
        self.say("都正常")
        h = state.STATE["handovers"][bed]
        self.assertNotEqual(h["atISO"], old.isoformat(timespec="seconds"), "不能原地改写旧单")
        self.assertTrue(state.today_handovers(), "今天应当有一张新单")

    def test_sheet_after_midnight_belongs_to_last_nights_shift(self):
        """01:30 交出来的单属于前一天夜班，零点一过不能从看板上消失。

        以前「今天」按挂钟日算（atISO[:10]），夜里一过 0 点，前一晚交的单突然
        不是今天的：看板数字掉回 0，往期里正在长的那一份也被当成旧口径藏掉。
        README 写的是「凌晨 01:30 属于前一天的夜班」，day_key() 也是这么算的。
        """
        # 把「现在」钉在凌晨 01:30（clock_dt 先读 STATE["clock"]，不碰系统时钟）
        state.STATE["clock"] = "2026-12-06T01:30:00+08:00"
        self.assertEqual(state.day_key(), "2026-12-05", "凌晨属于前一天的班次日")

        # 前一晚 23:40 交的单：按班次属于 12-05，仍然是「今天」的账
        self.assertTrue(state._is_today({"atISO": "2026-12-05T23:40:00+08:00"}),
                        "夜班跨零点后，前一晚那张单不能消失")
        # 12-04 那张就不是今天的了
        self.assertFalse(state._is_today({"atISO": "2026-12-04T23:40:00+08:00"}))
        # 显式带班次日时以它为准（生成时记下来的那个日期）
        self.assertTrue(state._is_today({"dateKey": "2026-12-05"}))
        self.assertFalse(state._is_today({"dateKey": "2026-12-04"}))

    def test_coverage_adds_up_to_headcount(self):
        self.one_shift()
        c = self.admin()["coverage"]
        self.assertEqual(c["named"] + c["blanket"] + c["unmentioned"], c["total"], c)

    def test_coverage_stays_balanced_after_a_resident_leaves(self):
        """3 床交完班就转出：`named` 不能还把它算进去，数字要加得平。"""
        self.one_shift()
        state.sync_roster([r for r in fixture.ROSTER if r["bed"] != 3], fixture.WARD, {})
        c = self.admin()["coverage"]
        self.assertEqual(c["total"], len(fixture.ROSTER) - 1, c)
        self.assertEqual(c["named"] + c["blanket"] + c["unmentioned"], c["total"], c)
        self.assertEqual(c["namedBeds"], [], "转出的床不算具名交接")
        self.assertEqual(c["goneBeds"], [3], "有单但已不在名册，要单列出来")
        self.assertEqual(c["gone"], 1)

    def test_changed_list_drops_people_who_left(self):
        """「有变化的人」不能出现「3 床 · 空名字」。"""
        self.say("三床咳得厉害")
        self.assertEqual([r["bed"] for r in self.admin()["changedList"]], [3])
        state.sync_roster([r for r in fixture.ROSTER if r["bed"] != 3], fixture.WARD, {})
        v = self.admin()
        self.assertEqual(v["changedList"], [])
        self.assertEqual(v["ward"]["changed"], 0)

    # ── 2. 回执差额：只算她签过的那几张单 ──
    def test_receipt_diff_ignores_sheets_made_after_signing(self):
        self.one_shift()
        self.confirm()
        first = self.admin()["confirm"]
        self.assertEqual(first["addedAfter"], 0)
        self.assertEqual(first["newBeds"], 0)

        # 确认之后又交了下一位：这是新的一张单，不是「补进她看过的单里」
        state.apply("nurse", NURSE, "nurse.next", {})
        self.one_shift("四床血压高，头有点晕", "每四小时量一次血压")
        after = self.admin()["confirm"]
        self.assertEqual(after["newBeds"], 1, after)
        self.assertEqual(after["addedAfter"], 0, after)

    def test_receipt_diff_counts_items_added_to_seen_sheets(self):
        self.one_shift()
        self.confirm()
        self.say("三床还咳，痰更黄了")          # 补进她看过的那张单
        c = self.admin()["confirm"]
        self.assertEqual(c["addedAfter"], 1, c)
        self.assertEqual(c["newBeds"], 0)

    # ── 3. 改过的条目里不许混进补录 ──
    def test_revisions_exclude_amendments(self):
        self.one_shift()
        self.say("三床还咳，痰更黄了")                    # 补录 → 审计 target 是「交接单补充：…」
        state.apply("nurse", NURSE, "nurse.edit", {"index": 0, "text": "咳嗽比昨天多"})
        revs = self.admin()["revisions"]
        self.assertEqual(len(revs), 1, [r["target"] for r in revs])
        self.assertTrue(revs[0]["target"].startswith("交接单："), revs[0]["target"])
        self.assertEqual(revs[0]["after"], "咳嗽比昨天多")

    def test_doers_call_amendment_what_it_is(self):
        self.one_shift()
        self.say("三床还咳，痰更黄了")
        acts = [a for d in self.admin()["doers"] for a in d["acts"]]
        self.assertTrue(any(a.startswith("补录了交接单") for a in acts), acts)

    # ── 4. 明细条数与数字同源 ──
    def test_care_list_and_counter_come_from_the_same_source(self):
        for i in range(80):
            state.apply("nurse", NURSE, "nurse.note",
                        {"bed": 3, "text": "第 %d 条" % i, "kind": "meal"})
        v = self.admin()
        self.assertEqual(v["ward"]["records"], 80)
        self.assertEqual(v["careTotal"], 80)
        self.assertEqual(v["careShown"], len(v["careList"]))
        self.assertEqual(v["careShown"], 60, "只发最近 60 条，但数字要说清总数")

    # ── 5. 列表顺序 ──
    def test_open_items_newest_first(self):
        state.apply("elder", "王秀兰", "elder.call", {}, bed=3)
        state.apply("elder", "陈桂兰", "elder.call", {}, bed=4)
        state.apply("elder", "刘秀英", "elder.call", {}, bed=5)
        beds = [o["text"].split(" 床")[0] for o in self.admin()["open"]]
        self.assertEqual(beds, ["5", "4", "3"], beds)

    def test_closed_items_newest_first(self):
        for bed in (3, 4, 5):
            state.apply("elder", "王秀兰", "elder.call", {}, bed=bed)
        opened = self.admin()["open"]
        # opened 是新的在前：[5, 4, 3]；按 3 → 5 → 4 的次序关闭
        for o in (opened[2], opened[0], opened[1]):
            state.apply("relief", RELIEF, "open.close", {"id": o["id"], "note": "已处理"})
        texts = [c["text"].split(" 床")[0] for c in self.admin()["closed"]]
        self.assertEqual(texts, ["4", "5", "3"], texts)
        self.assertEqual(self.admin()["open"], [])

    # ── 6. 存档带着回执与覆盖 ──
    def test_archive_snapshot_carries_receipt_and_coverage(self):
        self.one_shift()
        self.confirm()
        snap = self.admin()["archive"][0]
        for key in ("stats", "coverage", "confirm", "closed", "doers", "shifts", "handovers"):
            self.assertIn(key, snap, key)
        self.assertEqual(snap["coverage"]["total"], len(fixture.ROSTER))
        self.assertTrue(snap["confirm"]["by"])

    def test_stale_todays_snapshot_is_not_shown(self):
        """旧口径写下的「今天」不能拿来跟看板打架。

        跨天换单修好之前写的那一份，里面装着两天前那张单；修好之后看板 0 张、
        往期说 5 项。这种快照不展示（也不删，下一个动作会按新口径重写它），
        而不属于今天的存档一概不动——历史是冻结的。
        """
        import datetime
        from domain import clock
        self.one_shift()
        # 「今天」按班次日算（day_key），不是挂钟日：凌晨 0–7 点两者差一天。
        today = state.day_key()
        old = (clock.now() - datetime.timedelta(days=2)).date().isoformat()

        # 手工造一份「旧口径的今天」：今天的 key，里头却是两天前的单
        stale = dict(self.admin()["archive"][0])
        stale["handovers"] = [dict(stale["handovers"][0], atISO=old + "T08:56:00+08:00",
                                   dateKey=old)]
        state.STATE["archive"] = {today: stale, old: dict(stale, dateKey=old)}

        days = [d["dateKey"] for d in self.admin()["archive"]]
        self.assertNotIn(today, days, "旧口径的今天不该出现在往期里")
        self.assertIn(old, days, "过去的那一天照旧冻结展示")

        # 再动一下就按新口径重写今天这一份
        self.say("四床今天多喝了点水")
        days = [d["dateKey"] for d in self.admin()["archive"]]
        self.assertIn(today, days, "重写之后今天这一份要回来")

    # ── 7. 「交接项」只数今天说的，长期事实单列 ──

    def test_item_count_excludes_long_term_facts(self):
        """4 项里混着 1 条「她叫王老师」——那是档案里带的，不是今天交的班。"""
        self.one_shift()
        v = self.admin()
        sheet = v["handovers"][0]
        oral = len([i for i in sheet["items"] if i["k"] != "fact"])
        facts = len([i for i in sheet["items"] if i["k"] == "fact"])
        self.assertEqual(v["stats"]["count"], oral, "交接项只数口述")
        self.assertEqual(v["stats"]["facts"], facts)
        self.assertEqual(sheet["oral"], oral)
        self.assertEqual(v["stats"]["count"] + v["stats"]["facts"], len(sheet["items"]))

    def test_confirm_receipt_counts_oral_items_only(self):
        self.one_shift()
        self.confirm()
        c = self.admin()["confirm"]
        self.assertEqual(c["seenItems"], self.admin()["stats"]["count"])
        self.assertEqual(c["count"], self.admin()["stats"]["count"])

    def test_dead_fields_are_gone(self):
        """没人用的字段不留：留着只会让下一个人以为界面在用。"""
        self.one_shift()
        v = self.admin()
        self.assertNotIn("handover", v, "顶层 handover 没人读")
        self.assertNotIn("shiftsTotal", v["stats"])
        self.assertNotIn("shiftsConfirmed", v["stats"])
        self.assertNotIn("handoverItems", v["ward"])
        self.assertNotIn("done", v["ward"])
        self.assertNotIn("occupied", v["ward"])
        self.assertNotIn("shift", v["handovers"][0])


if __name__ == "__main__":
    unittest.main()
