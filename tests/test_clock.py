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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import fixture  # noqa: E402
from domain import clock, memory, state  # noqa: E402


class ClockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.isolated_db(cls)
        fixture.boot()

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

    def test_clock_is_real_time_with_offset(self):
        now = clock.now()
        self.assertIsNotNone(now.tzinfo, "业务时钟必须带时区")
        self.assertIsNotNone(state.clock_dt().tzinfo)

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

    def test_shift_chain_follows_the_handover_moment(self):
        """16:20 交出来的班是早班——交接链记的是「这张单谁交的」。"""
        state.apply("nurse", "李秀莲", "nurse.say",
                    {"text": "3 床痰黄，晚上每两小时看一次"})
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "都正常"})
        self.assertTrue(state.STATE["handovers"])
        key = next(iter(state.STATE["handovers"]))
        # 钉在「今天这个班次日」的 16:20：挂钟日跟班次日不是一回事（凌晨差一天），
        # 用 clock.now().date() 会在夜班时段把单写到明天，两边口径就分叉了。
        state.STATE["handovers"][key]["atISO"] = state.day_key() + "T16:20:00+08:00"
        rows = state._shift_rows()
        self.assertEqual(rows[0]["name"], "早班", rows)
        self.assertEqual(rows[0]["range"], "07:00–16:30")
        self.assertEqual(rows[1]["name"], "夜班")
        self.assertEqual(rows[1]["state"], "待确认")

    def test_shift_block_follows_the_wall_clock(self):
        """班次条讲「现在是谁的班」：交完班到了夜里，就得换成夜班。"""
        today = state.day_key()
        with mock.patch("domain.views.clock_dt",
                        return_value=clock.parse(today + "T21:00:00+08:00")):
            bar = state.shift_block()
        self.assertEqual(bar["name"], "夜班", bar)
        self.assertEqual(bar["from"], "16:30")
        self.assertEqual(bar["to"], "07:00")
        self.assertEqual(bar["handoverTo"], "早班")
        self.assertEqual(bar["nextName"], "早班")
        self.assertEqual(bar["nextFrom"], "07:00")
        self.assertEqual(bar["nextTo"], "16:30")

        with mock.patch("domain.views.clock_dt",
                        return_value=clock.parse(today + "T09:00:00+08:00")):
            bar = state.shift_block()
        self.assertEqual(bar["name"], "早班", bar)
        self.assertEqual(bar["nextName"], "夜班")
        self.assertEqual(bar["nextFrom"], "16:30")
        self.assertEqual(bar["nextTo"], "07:00")

    def test_handover_author_follows_the_actor(self):
        """谁在交班，交接单上就是谁。不是写死的人名。"""
        state.apply("nurse", "张护士", "nurse.say", {"text": "七床摔了一跤，扶起来了"})
        state.apply("nurse", "张护士", "nurse.say", {"text": "今晚盯着别让他下床"})
        state.apply("nurse", "张护士", "nurse.say", {"text": "都正常"})
        self.assertEqual(state.STATE["handover"]["by"], "张护士")


if __name__ == "__main__":
    unittest.main()
