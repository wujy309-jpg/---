"""
多住民交接的测试。

这一组守的是「一个班次里六个人都能被交到」：
  1. 交完一位能开下一位，六个人各出一张交接单
  2. 一段话提到两个人时，第二个人单独排队，不用护理员重说一遍
  3. 已经交过的人补充情况，追加进原单并留审计，不覆盖
  4. 家属只拿到自己那一位的记录
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

from domain import memory, state  # noqa: E402


class MultiResidentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        memory.DB_PATH = cls.tmp.name
        memory.init()
        state.prepare = lambda text: None

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls.tmp.name)
        except OSError:
            pass

    def setUp(self):
        state.reset()

    def say(self, text):
        state.apply("nurse", "李秀莲", "nurse.say", {"text": text})

    def close_one(self, bed, line, todo="今晚每两小时看一次", tail="都正常"):
        """把一位老人交完：口述 → 答追问 → 其余正常。三步，和真实对话一致。"""
        self.say(line)
        self.assertTrue(state.cur()["step"] <= 2)
        self.say(todo)
        self.say(tail)
        self.assertIn(str(bed), state.STATE["handovers"], "%d 床应当已生成交接单" % bed)

    def test_every_resident_can_be_handed_over(self):
        """六个人的班，能出六张交接单——不是交完一个就结束。"""
        lines = {
            3: "三床咳得厉害，痰有点黄",
            4: "四床今天不想吃饭，喝了半碗粥",
            5: "五床血糖有点高",
            6: "六床一直躺着，翻身时喊疼",
            7: "七床早上从床上摔下来了，扶起来了",
            8: "八床情绪烦躁，晚上不睡",
        }
        for bed, line in lines.items():
            self.close_one(bed, line)
        self.assertEqual(len(state.STATE["handovers"]), 6)
        self.assertEqual(sorted(h["bed"] for h in state.STATE["handovers"].values()),
                         [3, 4, 5, 6, 7, 8])
        self.assertEqual(len(state.queue_rows()), 0)
        for bed, h in state.STATE["handovers"].items():
            self.assertEqual(h["bed"], int(bed))
            self.assertIn("%d 床" % int(bed), h["bedLabel"])

    def test_second_person_in_one_sentence_is_queued_not_dropped(self):
        """「三床咳得厉害，四床不想吃饭」：4 床要能接着补完，而不是只留一句提示。"""
        self.say("三床咳得厉害，四床今天不想吃饭")
        self.assertEqual(state.active_bed(), 3)
        self.assertIn(4, [b["bed"] for b in state.pending_beds()])
        self.say("今晚每两小时看一次痰")
        self.say("都正常")
        self.assertIn("3", state.STATE["handovers"])
        self.assertNotIn("4", state.STATE["handovers"], "4 床还没补录，不该偷偷生成一张单")

        state.apply("nurse", "李秀莲", "nurse.next", {})
        n = state.cur()
        self.assertEqual(state.active_bed(), 4, "下一位应当是排队中的 4 床")
        self.assertIn("进食偏少", n["slots"]["anomaly"])
        self.assertTrue(n["dialog"][-1]["text"].endswith("今晚要盯什么？"), n["dialog"][-1])

        self.say("晚饭盯一下，吃太少就叫护士")
        self.say("都正常")
        self.assertIn("4", state.STATE["handovers"])
        self.assertEqual(len(state.STATE["handovers"]), 2)

    def test_amending_a_finished_sheet_keeps_the_record(self):
        """已经交过的人又说了一句：追加进原单，不覆盖、不丢、留审计。"""
        self.close_one(3, "三床咳得厉害，痰有点黄")
        before = [state.item_text(i) for i in state.STATE["handover"]["items3"]]
        self.say("三床说头疼，晚上睡不着")
        after = [state.item_text(i) for i in state.STATE["handover"]["items3"]]
        self.assertGreater(len(after), len(before), "新情况要追加进去：%s → %s" % (before, after))
        self.assertTrue(any("主诉疼痛" in x for x in after))
        self.assertTrue(any("交接单补充" in e["type"] for e in state.STATE["events"]))
        self.assertTrue(state.STATE["audit"], "补充也要进审计")

    def test_family_sees_only_their_resident(self):
        """家属端只拿到自己那一位的护理记录。"""
        self.say("四床今天不想吃饭")
        self.say("都正常")
        family = state.view_for("family", "女儿", bed=3)
        texts = " ".join(x["text"] for x in family["timeline"])
        self.assertNotIn("四床", texts)
        self.assertNotIn("不想吃饭", texts)

    def test_next_with_nothing_left_is_an_error(self):
        for bed, line in {3: "三床咳得厉害", 4: "四床今天不想吃饭", 5: "五床血糖有点高",
                          6: "六床翻身时喊疼", 7: "七床从床上摔下来了", 8: "八床晚上不睡"}.items():
            self.close_one(bed, line)
        self.assertEqual(len(state.queue_rows()), 0)
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "nurse.next", {})

    def test_legacy_single_resident_state_migrates(self):
        """上一版的一个 nurse + 一张 handover，能在原库上升级成按床的集合。"""
        state.reset()
        legacy = {"slots": {"bed": "7 床 · 孙尽忠", "anomaly": ["跌倒 / 坠床"], "done": "扶起来了",
                            "todo": "今晚盯着别让他下床"},
                  "step": 2, "dialog": [], "sheet": True, "tag": None, "side": [], "skipped": False,
                  "confirmed": "16:35", "confirmedAt": "2026-12-03T16:35:00+08:00",
                  "confirmedBy": "小周", "seenItems": 2, "by": "李秀莲"}
        handover = {"bed": 7, "bedLabel": "7 床 · 孙尽忠", "by": "李秀莲", "at": "16:42",
                    "items3": [{"t": "跌倒 / 坠床", "k": "anomaly", "src": "nurse"}],
                    "items5": [], "ok": 0, "okNames": [], "todoMissing": False}
        state.STATE["nurse"] = legacy
        state.STATE["handover"] = handover
        state.STATE.pop("sessions", None)
        state._migrate_shape()
        state._rebind()
        self.assertEqual(list(state.STATE["sessions"]), ["7"])
        self.assertEqual(state.cur()["slots"]["bed"], "7 床 · 孙尽忠")
        self.assertEqual(state.STATE["handovers"]["7"]["bed"], 7)
        self.assertEqual(state.STATE["confirmed"]["by"], "小周")

    def test_queue_orders_drafts_first(self):
        self.say("三床咳得厉害，八床情绪烦躁")
        self.say("今晚每两小时看一次痰")
        self.say("都正常")
        queue = state.queue_rows()
        self.assertEqual(queue[0]["bed"], 8, "已经提到过的人排在最前面")
        self.assertTrue(queue[0]["draft"])
        self.assertIn("待补录", queue[0]["status"])


if __name__ == "__main__":
    unittest.main()
