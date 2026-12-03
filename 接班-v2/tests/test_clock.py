"""
时钟与班次的测试。

这一组守的是「时间是真的」：
  1. 凌晨 01:30 属于前一天的夜班，不是今天的早班
  2. 所有时刻都带 offset，能被机器解析（不是给人看的 16:30）
  3. 真实模式下 bump() 不能把时钟推快
  4. 事件、审计、交接单都同时有显示时刻和 ISO 时刻
"""
import datetime
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

from domain import clock, memory, state  # noqa: E402


class ClockTest(unittest.TestCase):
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

    def at(self, text):
        return clock.parse(text)

    def test_shift_boundaries(self):
        self.assertEqual(clock.shift_of(self.at("2026-12-03T06:59:00+08:00"))["name"], "夜班")
        self.assertEqual(clock.shift_of(self.at("2026-12-03T07:00:00+08:00"))["name"], "早班")
        # 16:00–16:30 是交班窗口，仍算早班；16:30 之后才是夜班
        self.assertEqual(clock.shift_of(self.at("2026-12-03T15:59:00+08:00"))["name"], "早班")
        self.assertEqual(clock.shift_of(self.at("2026-12-03T16:20:00+08:00"))["name"], "早班")
        self.assertEqual(clock.shift_of(self.at("2026-12-03T16:30:00+08:00"))["name"], "夜班")
        self.assertEqual(clock.shift_of(self.at("2026-12-03T23:59:00+08:00"))["name"], "夜班")

    def test_midnight_belongs_to_previous_night_shift(self):
        """01:30 是「12 月 2 日夜班」的延续，不是 12 月 3 日的班。"""
        late = clock.shift_of(self.at("2026-12-03T01:30:00+08:00"))
        prev = clock.shift_of(self.at("2026-12-02T22:00:00+08:00"))
        self.assertEqual(late["name"], "夜班")
        self.assertEqual(late["date"], prev["date"])
        self.assertEqual(late["date"], "12/2")
        self.assertEqual(clock.shift_of(self.at("2026-12-03T16:20:00+08:00"))["handoverAt"], "16:30")

    def test_shift_is_parseable_and_carries_offset(self):
        for text in ("2026-12-03T01:30:00+08:00", "2026-12-03T14:09:37+08:00"):
            s = clock.shift_of(self.at(text))
            for key in ("startsAt", "endsAt"):
                parsed = clock.parse(s[key])
                self.assertIsNotNone(parsed, "%s 不是合法 ISO：%r" % (key, s[key]))
                self.assertIsNotNone(parsed.tzinfo, "%s 没有 offset" % key)
            self.assertLess(clock.parse(s["startsAt"]), clock.parse(s["endsAt"]))

    def test_next_shift_is_the_other_end_of_the_chain(self):
        cur = clock.shift_of(self.at("2026-12-03T14:00:00+08:00"))
        nxt = clock.next_shift_of(self.at("2026-12-03T14:00:00+08:00"))
        self.assertEqual(cur["handoverTo"], nxt["name"])
        self.assertEqual(clock.parse(cur["endsAt"]), clock.parse(nxt["startsAt"]))

    def test_bump_cannot_accelerate_real_clock(self):
        if clock.demo():
            self.skipTest("当前是演示模式，bump 本来就该生效")
        before = state.clock_dt()
        state.bump("23:59")
        self.assertEqual(before, state.clock_dt(), "真实模式下 bump 不该改变时钟")

    def test_events_audit_handover_carry_iso_time(self):
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "三床咳得厉害，痰有点黄"})
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "夜里每两小时看一次痰"})
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "都正常"})
        ev = state.STATE["events"][0]
        self.assertIsNotNone(clock.parse(ev["at"]), "事件没有 ISO 时刻")
        self.assertRegex(ev["t"], r"^\d{2}:\d{2}$")
        h = state.STATE["handover"]
        self.assertIsNotNone(clock.parse(h["atISO"]), "交接单没有 ISO 时刻")
        self.assertRegex(h["at"], r"^\d{2}:\d{2}$")
        self.assertEqual(h["by"], "李秀莲", "交接单要记是谁交的")
        # 接班的确认也要留 ISO 时刻
        state.apply("relief", "小周", "nurse.confirm", {})
        self.assertIsNotNone(clock.parse(state.STATE["confirmed"]["atISO"]))

    def test_handover_author_follows_the_actor(self):
        """谁在交班，交接单上就是谁。不是写死的人名。"""
        state.apply("nurse", "张护士", "nurse.say", {"text": "七床摔了一跤，扶起来了"})
        state.apply("nurse", "张护士", "nurse.say", {"text": "今晚盯着别让他下床"})
        state.apply("nurse", "张护士", "nurse.say", {"text": "都正常"})
        self.assertEqual(state.STATE["handover"]["by"], "张护士")


if __name__ == "__main__":
    unittest.main()
