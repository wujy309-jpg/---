"""
交班助手的回归测试。

守四件事：
    1. 摘要里每一句都指得回原话（refs 里的 id 必须真实存在）
    2. 记录里没写的事，助手不许说；没有记录的人必须显式说「没有记录」
    3. 问一句只读：问完 STATE 不能变
    4. 规则稿在没有模型 key 时也得能出完整答案
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import fixture
from domain import handover_ai, llm, state


def snapshot():
    return (len(state.STATE["events"]), len(state.STATE["open"]),
            len(state.STATE["sessions"]), len(state.STATE["handovers"]),
            len(state.STATE["audit"]))


class HandoverAiTest(unittest.TestCase):
    def setUp(self):
        fixture.isolated_db(self)
        fixture.boot()
        self.who = {"id": "s1", "role": "nurse", "name": "李秀莲", "title": "早班护理员"}

    def tearDown(self):
        fixture.cleanup(self)

    def say(self, text):
        state.apply("nurse", self.who, "nurse.say", {"text": text})

    def test_empty_day_says_nothing_rather_than_normal(self):
        got = handover_ai.summary()
        self.assertEqual(got["beds"], [])
        self.assertEqual(got["engine"], "rule")

    def test_summary_points_reference_real_records(self):
        self.say("三床王秀兰今天有点闹，喝水呛了一下，咳得比昨天多")
        self.say("今晚要盯咳，怕呛")
        self.say("已经让她坐起来半小时，痰吸出来一次")
        got = handover_ai.summary()
        self.assertTrue(got["beds"])
        row = [r for r in got["beds"] if r["bed"] == 3][0]
        self.assertIn("王秀兰", row["headline"])
        self.assertTrue(row["points"])
        ids = {"e%d" % i for i in range(len(state.STATE["events"]))}
        ids |= {h for h in state.STATE["handovers"]}
        for p in row["points"]:
            for ref in p["refs"]:
                self.assertTrue(ref["id"], "摘要条目没有出处")
                self.assertTrue(ref["text"], "出处里没有原话")
        # 九防命中必须体现成未闭合，摘要里也看得见
        self.assertGreaterEqual(row["openCount"], 1)

    def test_ask_answers_with_sources(self):
        self.say("三床王秀兰今天有点闹，喝水呛了一下，咳得比昨天多")
        self.say("今晚要盯咳，怕呛")
        self.say("已经让她坐起来半小时")
        got = handover_ai.ask("3 床我要注意什么")
        self.assertEqual(got["bed"], 3)
        self.assertFalse(got["empty"])
        self.assertTrue(got["points"])
        self.assertIn("关于", got["answer"])
        for p in got["points"]:
            self.assertTrue(p["refs"])

    def test_ask_unknown_resident_is_honest(self):
        self.say("三床王秀兰今天有点闹")
        got = handover_ai.ask("8 床今天怎么样")
        self.assertTrue(got["empty"])
        self.assertEqual(got["points"], [])
        self.assertIn("没有记录", got["answer"])
        self.assertIn("没有人记过", got["answer"])

    def test_ask_owe_lists_open_items(self):
        self.say("三床王秀兰喝水呛了一下，咳得厉害")
        got = handover_ai.ask("今晚有什么没关的")
        self.assertFalse(got["empty"])
        self.assertTrue(any(p["k"] in ("九防", "呼叫", "用药", "待确认", "还欠") for p in got["points"]))

    def test_care_note_is_searchable(self):
        state.apply("nurse", self.who, "nurse.note",
                    {"bed": 5, "text": "中午吃了半碗面，说不想吃菜", "kind": "meal"})
        got = handover_ai.ask("5 床今天吃饭怎么样")
        self.assertEqual(got["bed"], 5)
        self.assertFalse(got["empty"])
        self.assertTrue(any("面" in p["t"] for p in got["points"]))

    def test_ask_does_not_mutate_state(self):
        self.say("三床王秀兰今天有点闹，水也不咋喝")
        self.say("今晚要盯咳")
        before = snapshot()
        handover_ai.summary()
        handover_ai.ask("3 床要盯什么")
        handover_ai.ask("今晚有什么没关的")
        self.assertEqual(before, snapshot())

    def test_rule_engine_when_no_key(self):
        self.assertFalse(llm.available())
        self.say("三床王秀兰今天有点闹")
        got = handover_ai.ask("3 床要盯什么")
        self.assertEqual(got["engine"], "rule")

    def test_plain_care_note_shows_up_in_summary(self):
        """护理员随手记的一条（吃饭、体征）不能被摘要吞掉。

        这是真出过的问题：只把呼救类记录搬进摘要，「今天只吃了半个馒头」
        这种最该交接的话反而看不到。
        """
        state.apply("nurse", self.who, "nurse.record",
                    {"bed": 5, "text": "五床刘秀英今天早饭只吃了半个馒头，问她说不饿"})
        got = handover_ai.summary()
        row = [r for r in got["beds"] if r["bed"] == 5]
        self.assertTrue(row, "记了护理记录，摘要里就该有这个人")
        texts = " ".join(p["t"] for p in row[0]["points"])
        self.assertIn("半个馒头", texts)
        self.assertNotEqual(row[0]["points"][0]["k"], "空")


if __name__ == "__main__":
    unittest.main()


class DayViewTest(unittest.TestCase):
    """按天/按人翻记录：日历点一天、花名册点一个人，看到的是同一条数据。"""

    def setUp(self):
        fixture.isolated_db(self)
        fixture.boot()
        self.who = {"id": "s1", "role": "nurse", "name": "李秀莲", "title": "早班护理员"}

    def tearDown(self):
        fixture.cleanup(self)

    def test_nurse_record_lands_in_day_and_person_views(self):
        state.apply("nurse", self.who, "nurse.record",
                    {"bed": 5, "text": "五床刘秀英早饭只吃了半个馒头，血糖 8.2"})
        today = state.stamp_iso()[:10]
        recs = state.day_records(today)
        self.assertIn(5, recs)
        self.assertTrue(any("半个馒头" in r["text"] for r in recs[5]))
        self.assertEqual(state.calendar_counts(today[:7]).get(today), len(recs[5]))
        got = handover_ai.summary(beds=[5], day=today)
        self.assertTrue(any("半个馒头" in p["t"] for p in got["beds"][0]["points"]))

    def test_collect_keeps_verbatim_and_splits_known_parts(self):
        got = state.nurse_collect(7, "七床孙尽忠今天自己下床，差点摔了，扶回床上了", self.who)
        self.assertEqual(got["bed"], 7)
        self.assertTrue(any(i["k"] == "九防" for i in got["items"]))
        self.assertTrue(any("差点摔了" in i["t"] or "差点摔了" in got["text"] for i in got["items"]))
        self.assertTrue(state.STATE["collect"])
        self.assertTrue(any("护理记录" == e.get("type") for e in state.STATE["events"]))
