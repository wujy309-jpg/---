"""
交班打卡的回归测试。

守三件事：
    1. 打卡只记一笔事件 + 一条审计，**不动交接单**——确认接班仍然是接班的人的事
    2. 记录里带工号：谁打的卡查得回去
    3. 岗位白名单：护理员和替班能打卡，家属和床边不能
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import fixture  # noqa: E402
import roles  # noqa: E402
from domain import state  # noqa: E402


class ShiftOutTest(unittest.TestCase):
    def setUp(self):
        fixture.isolated_db(self)
        fixture.boot()
        self.who = {"id": "HL-0731", "role": "nurse", "name": "李秀莲", "title": "早班护理员"}

    def tearDown(self):
        fixture.cleanup(self)

    def test_clock_out_records_event_and_audit(self):
        before = len(state.STATE["events"])
        state.apply("nurse", self.who, "shift.out", {})
        self.assertEqual(len(state.STATE["events"]), before + 1)
        event = state.STATE["events"][-1]
        self.assertEqual(event["type"], "交班打卡")
        self.assertIn("李秀莲", event["text"])
        audit = state.STATE["audit"][-1]
        self.assertEqual(audit["target"], "交班打卡")
        self.assertEqual(audit["by_id"], "HL-0731")

    def test_clock_out_does_not_touch_handover(self):
        state.apply("nurse", self.who, "shift.out", {})
        self.assertEqual(state.STATE["handovers"], {})
        self.assertFalse(state.STATE["nurse"].get("confirmed"))

    def test_only_staff_can_clock_out(self):
        self.assertTrue(roles.may("nurse", "shift.out"))
        self.assertTrue(roles.may("relief", "shift.out"))
        self.assertFalse(roles.may("elder", "shift.out"))
        self.assertFalse(roles.may("family", "shift.out"))
        self.assertFalse(roles.may("admin", "shift.out"))


if __name__ == "__main__":
    unittest.main()
