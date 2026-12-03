"""
家属通知的测试。

守四件事：
  1. 通知只发给「这一位」的家属，不会把别人家的事推过去
  2. 只在值得打扰的时候发（交接单、待确认、探视改动、呼叫处理）
  3. 游标只增，重复拉不会重复打扰
  4. 通知和事件一样带 ISO 时刻，能追溯
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

from domain import clock, memory, state  # noqa: E402


class NotifyTest(unittest.TestCase):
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

    def hand_over(self, bed, line):
        self.say(line)
        self.say("今晚每两小时看一次")
        self.say("都正常")
        return bed

    def test_handover_notifies_only_that_resident(self):
        self.hand_over(3, "三床咳得厉害，痰有点黄")
        mine = state.notify_for(3)
        self.assertTrue(mine)
        self.assertEqual(mine[0]["kind"], "handover")
        self.assertTrue(all(n["bed"] == 3 for n in mine))
        self.assertEqual(state.notify_for(4), [], "4 床家属不该收到 3 床的通知")

    def test_each_resident_gets_their_own(self):
        self.hand_over(3, "三床咳得厉害")
        self.hand_over(4, "四床今天不想吃饭")
        n3 = [n for n in state.notify_for(3) if n["kind"] == "handover"]
        n4 = [n for n in state.notify_for(4) if n["kind"] == "handover"]
        self.assertEqual(len(n3), 1)
        self.assertEqual(len(n4), 1)
        self.assertIn("3 床", n3[0]["title"])
        self.assertIn("4 床", n4[0]["title"])

    def test_cursor_is_monotonic_and_no_duplicates(self):
        self.hand_over(3, "三床咳得厉害")
        first = state.notify_for(3, after=0)
        self.assertTrue(first)
        cursor = first[-1]["id"]
        self.assertEqual(state.notify_for(3, after=cursor), [])
        self.say("三床说头疼")
        later = state.notify_for(3, after=cursor)
        self.assertTrue(later)
        self.assertTrue(all(n["id"] > cursor for n in later))

    def test_elder_self_report_asks_family_to_confirm(self):
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿今天来接我"})
        pending = [n for n in state.notify_for(3) if n["kind"] == "pending"]
        self.assertTrue(pending, "和档案冲突的自述要请家属确认")

    def test_call_closure_tells_family_someone_came(self):
        state.apply("elder", "王秀兰", "elder.call", {})
        call = [o for o in state.STATE["open"] if o["kind"] == "call"][0]
        state.apply("nurse", "李秀莲", "open.close",
                    {"id": call["id"], "note": "已到床边，扶起来了"})
        done = [n for n in state.notify_for(3) if n["kind"] == "call"]
        self.assertTrue(done)
        self.assertIn("已到床边", done[-1]["body"])

    def test_notification_has_parseable_time(self):
        self.hand_over(3, "三床咳得厉害")
        n = state.notify_for(3)[0]
        self.assertIsNotNone(clock.parse(n["atISO"]))
        self.assertRegex(n["at"], r"^\d{2}:\d{2}$")

    def test_quiet_when_nothing_happens(self):
        self.assertEqual(state.notify_for(3), [])
        self.assertEqual(state.notify_for(4), [])


if __name__ == "__main__":
    unittest.main()
