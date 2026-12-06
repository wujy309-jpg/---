"""
领域层回归测试。不需要起服务、不需要 API key。

    cd 接班-v2
    python3 -m unittest discover -s tests -v

这套测试守的是四条底线（都是上一版实际踩过的坑）：
    1. 交接单不许编造，也不许丢护理员说过的话
    2. 没有床号就不能凭空指定床位
    3. 九防命中必须落成未闭合事项；关闭必须写处理结果
    4. 四个端的视图里不许出现「系统没做过的事」
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import roles                      # noqa: E402
import fixture
from domain import memory, state  # noqa: E402


class DomainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.isolated_db(cls)
        fixture.boot()

    def setUp(self):
        state.reset()

    # ── 小工具 ──
    def say(self, text):
        state.apply("nurse", "李秀莲", "nurse.say", {"text": text})

    def finish(self, affirm="都正常"):
        self.say(affirm)

    def texts(self):
        return [state.item_text(i) for i in state.STATE["handover"]["items3"]]

    # ── 1. 交接单不编造 / 不丢 ──
    def test_skip_followup_keeps_what_nurse_said(self):
        self.say("三床咳得厉害，痰黄，扶着坐起来了")
        state.apply("nurse", "李秀莲", "nurse.skip", {})
        self.finish()
        t = self.texts()
        self.assertTrue(any("咳" in x for x in t), t)
        self.assertTrue(any("痰" in x for x in t), t)
        # 上一版会在这里塞一条谁都没说过的「饮水偏少」
        self.assertFalse(any(x == "饮水偏少" for x in t), t)
        self.assertTrue(state.STATE["handover"]["todoMissing"])

    def test_todo_answer_is_not_truncated(self):
        self.say("三床咳得厉害，痰黄")
        self.say("夜里每两小时看一次痰，更黄就叫护士")
        self.assertEqual(state.STATE["nurse"]["slots"]["todo"],
                         "夜里每两小时看一次痰，更黄就叫护士")

    def test_empty_utterance_is_rejected_not_fabricated(self):
        """以前空输入会让状态机替护理员说一句写好的台词。那不是兜底，是伪造记录。"""
        with self.assertRaises(ValueError):
            self.say("")
        self.assertEqual(state.STATE["nurse"]["dialog"], [])
        self.assertFalse(state.STATE["nurse"]["slots"]["bed"])

    def test_roster_comes_from_the_institution(self):
        """名册从数据库投影进来；领域层不认具体某家机构。"""
        self.assertTrue(state.STATE["residents"])
        state.sync_roster([{"bed": 9, "name": "测试老人", "age": 90, "tag": "测试",
                            "visit": "周三上午"}], 9, {})
        self.assertEqual(state.resident_name(9), "测试老人")
        self.assertIsNone(state.resident_name(3))

    def test_handover_keeps_all_anomalies(self):
        self.say("三床今天闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来了")
        self.say("两小时看一次")
        self.finish()
        t = self.texts()
        for want in ("情绪烦躁", "饮水偏少", "咳较昨日增多", "痰偏黄"):
            self.assertIn(want, t)

    def test_system_advice_is_labelled(self):
        self.say("三床痰黄咳得厉害")
        self.say("两小时看一次")
        self.finish()
        adv = [i for i in state.STATE["handover"]["items3"] if i.get("src") == "system"]
        self.assertTrue(adv, "行为级建议要带来源")
        self.assertTrue(all(i["k"] == "advice" for i in adv))

    # ── 2. 床号不编造 ──
    def test_model_bed_rejected_when_text_has_none(self):
        self.say("今天一切都好，没什么事")
        self.assertIsNone(state.STATE["nurse"]["slots"]["bed"])
        ag = {"slots": {"bed": 1, "anomaly": ["无异常"]}, "tag": None,
              "trace": [], "facts": []}
        state.reset()
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "今天一切都好"}, pre=ag)
        self.assertIsNone(state.STATE["nurse"]["slots"]["bed"])

    def test_bed_not_in_roster_is_ignored(self):
        self.say("九床从床上摔下来了")
        self.assertIsNone(state.STATE["nurse"]["slots"]["bed"])
        self.assertFalse([o for o in state.STATE["open"] if "9 床" in o["text"]])

    def test_multi_bed_keeps_first_as_subject(self):
        """一句话说到两个人：先交第一个，另一个单独排队，信息不丢。"""
        self.say("三床咳得厉害，四床今天不想吃饭")
        self.assertEqual(state.bed_num(state.cur()["slots"]["bed"]), 3)
        other = state.session_for(4)
        self.assertIsNotNone(other, "4 床应当被排进队列")
        self.assertTrue(other["draft"])
        self.assertIn("进食偏少", other["slots"]["anomaly"])
        self.assertIn("4 床", state.STATE["nurse"]["multi"])

    def test_diet_note_is_not_flagged_as_multi_subject(self):
        self.say("三床咳得厉害，五床别放香菜")
        self.assertEqual(state.STATE["nurse"]["multi"], [])
        self.assertTrue(any(s.startswith("5 床") for s in state.STATE["nurse"]["side"]))

    # ── 3. 九防闭环 / 关闭要留痕 ──
    def test_nine_risk_becomes_open_item(self):
        self.say("七床早上从床上摔下来了，扶起来了，没破皮")
        risks = [o for o in state.STATE["open"] if o["kind"] == "risk"]
        self.assertEqual(len(risks), 1)
        self.assertIn("跌倒", risks[0]["text"])

    def test_plain_cough_is_an_anomaly_not_a_choking_incident(self):
        """普通咳嗽/痰黄先记四格，不能一咳就升九防。"""
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "三床今天咳嗽，痰偏黄"})
        self.assertFalse([o for o in state.STATE["open"] if "噎食" in (o.get("text") or "")])
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "四床咳得厉害，痰黏堵住了"})
        self.assertTrue([o for o in state.STATE["open"] if "噎食" in (o.get("text") or "")])

    def test_close_risk_requires_resolution(self):
        self.say("三床痰黄咳得厉害")
        rid = [o for o in state.STATE["open"] if o["kind"] == "risk"][0]["id"]
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "open.close", {"id": rid, "note": ""})
        state.apply("nurse", "李秀莲", "open.close", {"id": rid, "note": "已看过，痰色转浅"})
        item = [o for o in state.STATE["open"] if o["id"] == rid][0]
        self.assertTrue(item["closed"])
        self.assertEqual(item["resolution"], "已看过，痰色转浅")

    def test_elder_timing_question_follows_corrected_visit(self):
        """问「女儿什么时候来」要按更正后的时间答，不能被「女儿」分支吞掉。"""
        state.set_visit(3, "周五下午")
        state.mark_visit_changed(3)
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿什么时候来接我？"}, bed=3)
        self.assertIn("周五下午", state.view_for("elder", "王秀兰", bed=3)["say"])
        # 「今天来接我吗」是冲突陈述/疑问，仍进待确认，不承诺
        before = len(state.STATE["pending"])
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿今天来接我吗？"}, bed=3)
        self.assertGreater(len(state.STATE["pending"]), before)

    def test_visit_facts_are_unique_per_bed(self):
        """两位老人各有一条探视事实；主键不能都叫 visit。"""
        state.ensure_visit_fact(3)
        state.ensure_visit_fact(4)
        ids = [f["id"] for f in state.STATE["facts"] if f.get("dyn")]
        self.assertEqual(len(ids), len(set(ids)), ids)
        memory.save(state.STATE)      # 真写一次 SQLite，主键冲突会在这里炸

    def test_relief_correction_remembers_the_last_bed(self):
        """刚问过 3 床，下一句「不对，她女儿周五来」不该再问床号。"""
        state.relief_ask("3 床晚上怎么盯？", "小周", "x")
        state.relief_ask("不对，她女儿是周五下午来。", "小周", "x")
        self.assertEqual(state.visit_of(3), "周五下午")
        chat = state.relief_state("x")["chat"]
        self.assertFalse(any(m.get("askBed") for m in chat), chat)

    def test_elder_catchall_creates_task(self):
        state.apply("elder", "王秀兰", "elder.say", {"text": "我想上厕所"}, bed=3)
        self.assertTrue([o for o in state.STATE["open"]
                         if "需要人到床边" in o["text"] and not o["closed"]])

    # ── 4. 视图不许替用户说话 ──
    def test_family_view_never_contains_medical_data(self):
        v = state.view_for("family", "女儿", bed=3)
        for banned in ("用药", "audit", "events", "facts", "pendingCount"):
            self.assertNotIn(banned, v)
        self.assertEqual(v["resident"]["bed"], 3)

    def test_family_summary_is_empty_without_records(self):
        state.STATE["events"] = []
        v = state.view_for("family", "女儿", bed=3)
        self.assertIsNone(v["today"])
        self.assertIsNone(v["watch"])
        self.assertEqual(v["timeline"], [])

    def test_no_handover_means_no_fake_watch(self):
        v = state.view_for("family", "女儿", bed=3)
        self.assertIsNone(v["watch"])
        self.assertIsNone(v["handoverAt"])

    def test_admin_changed_counts_people_not_sheets(self):
        self.say("三床咳得厉害，痰黄")
        a = state.view_for("admin", "院长")
        self.assertEqual(a["ward"]["changed"], 1)
        self.assertEqual(a["stats"]["count"], 0)      # 交接单还没生成
        self.say("两小时看一次")
        self.finish()
        self.assertEqual(state.view_for("admin", "院长")["ward"]["changed"], 1)

    def test_admin_items_carry_bed_number(self):
        self.say("七床从床上摔下来了，扶起来了")
        self.say("今晚盯着别让他下床")
        self.finish()
        a = state.view_for("admin", "院长")
        self.assertTrue(a["handovers"])
        self.assertEqual(a["handovers"][0]["bed"], 7)
        self.assertTrue(a["handovers"][0]["items"])

    def test_relief_sees_nine_risk_tag(self):
        self.say("三床痰黄咳得厉害")
        self.assertEqual(state.view_for("relief", "小周")["tag"], "噎食 / 误食（误吸风险）")

    def test_sheet_header_follows_the_bed(self):
        self.say("七床从床上摔下来了，扶起来了")
        self.say("今晚盯着别让他下床")
        self.finish()
        h = state.STATE["handover"]
        self.assertEqual(h["bed"], 7)
        self.assertIn("7 床", h["bedLabel"])
        self.assertNotIn("王秀兰", h["bedLabel"])

    # ── 5. 确认权 / 修订 ──
    def test_confirm_belongs_to_receiver(self):
        self.assertFalse(roles.may("nurse", "nurse.confirm"))
        self.assertTrue(roles.may("relief", "nurse.confirm"))
        self.say("三床咳得厉害")
        self.say("两小时看一次")
        self.finish()
        state.apply("relief", "小周", "nurse.confirm", {})
        self.assertEqual(state.STATE["confirmed"]["by"], "小周")
        self.assertEqual(state.STATE["confirmed"]["seenItems"], state.handover_count())

    def test_handover_is_editable(self):
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("nurse", "李秀莲", "nurse.edit", {"index": 0, "text": "咳嗽比昨天多"})
        self.assertIn("咳嗽比昨天多", self.texts())
        state.apply("nurse", "李秀莲", "nurse.edit", {"index": 0, "text": ""})
        self.assertNotIn("咳嗽比昨天多", self.texts())
        self.assertTrue(state.STATE["audit"])

    def test_false_rule_conflict_is_not_logged(self):
        ag = {"slots": {"bed": 3, "anomaly": ["痰偏黄"]},
              "tag": "噎食/误食（误吸）", "trace": [], "facts": []}
        self.say("三床痰黄")
        n_before = len([e for e in state.STATE["events"] if e["type"] == "规则优先"])
        state.apply("nurse", "李秀莲", "nurse.say",
                    {"text": "三床痰黄"}, pre=ag)
        n_after = len([e for e in state.STATE["events"] if e["type"] == "规则优先"])
        self.assertEqual(n_before, n_after, "仅空格不同不该记成规则冲突")

    def test_permissions_matrix(self):
        self.assertTrue(roles.may("nurse", "nurse.edit"))
        self.assertFalse(roles.may("nurse", "nurse.confirm"))
        self.assertFalse(roles.may("elder", "nurse.say"))
        self.assertFalse(roles.may("family", "open.close"))
        self.assertFalse(roles.may("admin", "nurse.say"))
        self.assertTrue(roles.can_manage("admin"))
        self.assertFalse(roles.can_manage("nurse"))
        self.assertTrue(roles.may("family", "family.undo"))

    def test_views_build_for_every_role(self):
        for role, who, bed in (("nurse", "李秀莲", None), ("relief", "小周", None),
                               ("elder", "王秀兰", 3), ("family", "女儿", 3),
                               ("admin", "院长", None)):
            v = state.view_for(role, who, bed=bed)
            self.assertEqual(v["role"], role)

    # ── 6. 工号：名字给人看，工号给系统认人 ──
    def test_staff_id_is_recorded_next_to_the_name(self):
        """一层楼两个「李秀莲」不稀奇：记录里必须同时有姓名和工号。"""
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        b = {"id": "HL-0901", "role": "relief", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        state.apply("relief", b, "nurse.confirm", {})

        h = state.STATE["handovers"]["3"]
        self.assertEqual(h["by"], "李秀莲")
        self.assertEqual(h["byId"], "HL-0731", "交班的是 A，不能因为同名算到 B 头上")
        self.assertEqual(state.STATE["confirmed"]["byId"], "HL-0901")

        v = state.view_for("admin", "院长")
        self.assertEqual(v["stats"]["confirmedById"], "HL-0901")
        self.assertEqual(v["handovers"][0]["byId"], "HL-0731")
        self.assertEqual(state.shift_block()["confirmedById"], "HL-0901")

    def test_person_never_guesses_an_id_from_a_name(self):
        """只有姓名时工号留空：空着比认错人强。"""
        self.assertEqual(state.person("李秀莲"), ("李秀莲", ""))
        self.assertEqual(state.person({"name": "李秀莲"}), ("李秀莲", ""))
        self.assertEqual(state.person({"id": "HL-0731", "name": "李秀莲"}), ("李秀莲", "HL-0731"))

    def test_same_person_prefers_the_staff_id(self):
        self.assertTrue(state.same_person({"id": "HL-0731", "name": "李秀莲"}, "李秀莲", "HL-0731"))
        self.assertFalse(state.same_person({"id": "HL-0901", "name": "李秀莲"}, "李秀莲", "HL-0731"))
        # 老记录没有工号时退回比姓名，是兼容路径，不是主路径
        self.assertTrue(state.same_person({"id": "HL-0731", "name": "李秀莲"}, "李秀莲", None))

    def test_staff_id_survives_a_restart(self):
        """工号要落库：重启之后两个李秀莲还得能分开。"""
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        oid = None
        for o in state.STATE["open"]:
            if not o["closed"]:
                oid = o["id"]
                break
        state.apply("relief", {"id": "HL-0901", "name": "李秀莲"},
                    "open.close", {"id": oid, "note": "已处理"})

        memory.save(state.STATE)
        again = memory.load()
        closed = [o for o in again["open"] if o["closed"]]
        self.assertTrue(closed)
        self.assertEqual(closed[0]["by_id"], "HL-0901")
        self.assertEqual([a for a in again["audit"] if a["by_id"]][0]["by_id"], "HL-0901")
    # ── 7. 往期：按日期存档 + 查哪一天 ──
    def test_archive_is_written_by_actions_not_by_reading(self):
        self.assertEqual(state.view_for("admin", "院长")["archive"], [])
        self.say("三床咳得厉害")
        days = state.view_for("admin", "院长")["archive"]
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["dateKey"], state.day_key())
        self.assertFalse(days[0]["frozen"], "今天这一份还在长，不能标成已定稿")
        self.assertEqual(days[0]["stats"]["count"], 0)      # 交接单还没生成

    def test_todays_archive_follows_the_state(self):
        self.say("三床咳得厉害")
        self.say("两小时看一次")
        self.finish()
        a = state.view_for("admin", "院长")
        snap = a["archive"][0]
        self.assertEqual(snap["stats"]["count"], a["stats"]["count"])
        self.assertEqual(len(snap["open"]), len(a["open"]))

        oid = a["open"][0]["id"]
        state.apply("relief", "小周", "open.close", {"id": oid, "note": "已处理"})
        b = state.view_for("admin", "院长")
        self.assertEqual(b["archive"][0]["stats"]["open"], snap["stats"]["open"] - 1)
        self.assertEqual(len(b["archive"][0]["closed"]), 1)
        self.assertEqual(b["archive"][0]["closed"][0]["resolution"], "已处理")

    def test_old_days_are_frozen_today_is_not(self):
        self.say("三床咳得厉害")
        today = state.day_key()
        state.STATE["archive"]["2020-01-01"] = {
            "dateKey": "2020-01-01", "date": "2020 年 1 月 1 日", "clock": "09:00",
            "stats": {}, "shifts": [], "handovers": [], "handover": None,
            "open": [], "ward": {}, "closed": []}
        days = state.view_for("admin", "院长")["archive"]
        by_key = {d["dateKey"]: d for d in days}
        self.assertTrue(by_key["2020-01-01"]["frozen"])
        self.assertFalse(by_key[today]["frozen"])
        self.assertEqual(days[0]["dateKey"], today, "按日期倒序：最近的在前")

    def test_lookup_day_reads_plain_chinese(self):
        """查账是纯规则：听懂哪一天就打开哪天，规则之外的说法一律不认。"""
        today = "2026-12-03"                                  # 星期四
        cases = {
            "今天": "2026-12-03", "昨天": "2026-12-02", "前天": "2026-12-01",
            "12/12": "2026-12-12", "12-12": "2026-12-12", "12 月 12 日": "2026-12-12",
            "2026-11-30": "2026-11-30", "２０２６年１２月１２日": "2026-12-12",
            "１２／１２": "2026-12-12",
            "周三": "2026-12-02", "上周三": "2026-11-25", "上上周三": "2026-11-18",
            "礼拜天": "2026-11-29",
        }
        for text, want in cases.items():
            self.assertEqual(state.parse_day(text, today), want, text)

    def test_lookup_day_admits_it_does_not_understand(self):
        today = "2026-12-03"
        for text in ("", "   ", "上次那事", "你说呢", "上个月"):
            self.assertIsNone(state.parse_day(text, today), text)

    # ── 8. 明细带出处：交班时说的，还是事后补的 ──
    def test_amend_marks_who_added_it_and_when(self):
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        # 交班之后又补了一句：这条要能说出是谁、几点补的
        state.apply("nurse", a, "nurse.say", {"text": "三床还咳，痰更黄了"})
        items = state.view_for("admin", "院长")["handovers"][0]["items"]
        pool = [i for i in items if i.get("src") == "补录"]
        self.assertTrue(pool, items)
        self.assertEqual(pool[0]["by"], "李秀莲")
        self.assertEqual(pool[0]["byId"], "HL-0731")
        self.assertTrue(pool[0]["at"])

    def test_doers_lists_evidence_not_headcount(self):
        """没有排班表就不编在岗人数：只写谁动过手、做了什么。"""
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        b = {"id": "HL-0901", "role": "relief", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        state.apply("relief", b, "nurse.confirm", {})

        doers = state.view_for("admin", "院长")["doers"]
        by_id = {d["id"]: d for d in doers}
        self.assertIn("HL-0731", by_id, doers)
        self.assertIn("HL-0901", by_id, doers)
        self.assertTrue(any("交班" in x for x in by_id["HL-0731"]["acts"]))
        self.assertTrue(any("确认接班" in x for x in by_id["HL-0901"]["acts"]))
        # 两个同名的人分成两行，没有并成一条
        self.assertEqual(len(doers), 2, doers)
    # ── 9. 院长的四个数字背后得有行 ──
    def test_coverage_splits_into_three_and_adds_up(self):
        self.say("三床咳得厉害")
        self.say("两小时看一次")
        self.finish()
        v = state.view_for("admin", "院长")
        c = v["coverage"]
        self.assertEqual(c["total"], len(state.residents()))
        self.assertEqual(c["named"], 1)
        self.assertEqual(c["namedBeds"], [3])
        self.assertEqual(c["named"] + c["blanket"] + c["unmentioned"], c["total"])
        # 「其余几位都正常」是那句承诺，算一句带过；不能算成逐个交过
        self.assertGreater(c["blanket"], 0)
        self.assertEqual(c["blanketBeds"], sorted(c["blanketBeds"]))
        self.assertNotIn(3, c["blanketBeds"])
        self.assertEqual(c["unmentioned"], 0, c)

    def test_coverage_flags_people_nobody_mentioned(self):
        """没有交接单时，谁都不能算「已交」：这几位必须露出来。"""
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual(c["named"], 0)
        self.assertEqual(c["blanket"], 0)
        self.assertEqual(c["unmentioned"], c["total"])
        self.assertEqual(c["unmentionedBeds"], sorted(r["bed"] for r in state.residents()))

    def test_urgent_counts_calls_and_meds(self):
        self.assertEqual(state.view_for("admin", "院长")["urgent"]["call"], 0)
        state.apply("elder", "王秀兰", "elder.call", {}, bed=3)
        self.assertEqual(state.view_for("admin", "院长")["urgent"]["call"], 1)

    def test_closed_items_stay_on_the_ledger_with_how_they_were_closed(self):
        self.say("三床咳得厉害")
        self.say("两小时看一次")
        self.finish()
        v = state.view_for("admin", "院长")
        oid = v["open"][0]["id"]
        state.apply("relief", {"id": "HL-0901", "name": "小周"}, "open.close",
                    {"id": oid, "note": "已到床边看过，痰吸出来了"})
        v2 = state.view_for("admin", "院长")
        self.assertEqual(len(v2["open"]), len(v["open"]) - 1)
        self.assertTrue(v2["closed"], "关掉的事不能从院长端消失")
        row = v2["closed"][0]
        self.assertEqual(row["resolution"], "已到床边看过，痰吸出来了")
        self.assertEqual(row["by"], "小周")
        self.assertEqual(row["byId"], "HL-0901")
        self.assertTrue(row["atLabel"])

    def test_number_cards_have_rows_behind_them(self):
        self.say("三床咳得厉害")
        state.apply("nurse", "李秀莲", "nurse.note", {"bed": 3, "text": "早饭吃了一碗粥", "kind": "meal"})
        v = state.view_for("admin", "院长")
        self.assertEqual(len(v["changedList"]), v["ward"]["changed"])
        self.assertEqual(len(v["careList"]), v["ward"]["records"])
        self.assertEqual(len(v["pendingList"]), v["ward"]["pending"])
        # 待核实只给冲突点，不给老人原话——原话在隔离区，不在院长端转述
        for p in v["pendingList"]:
            self.assertNotIn("text", p)
    # ── 10. 重启之后，谁的事还认得是谁的 ──
    def test_events_and_pending_keep_their_bed_across_a_restart(self):
        """bed 必须落库：不然重启后家属端会看到全院记录、院长端待核实没了床号。"""
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿今天来接我吗"}, bed=3)
        state.apply("nurse", "李秀莲", "nurse.note",
                    {"bed": 4, "text": "4 床说腿疼", "kind": "act"})
        self.assertTrue(state.STATE["pending"], "这句话和档案冲突，应该进隔离区")

        memory.save(state.STATE)
        again = memory.load()
        self.assertEqual(again["pending"][0]["bed"], 3)
        self.assertEqual([e["bed"] for e in again["events"] if e["type"] == "护理记录"], [4])

        # 把读回来的状态装上：家属端只该看到自己那一位的记录
        state.STATE["events"] = again["events"]
        state.STATE["pending"] = again["pending"]
        fam = state.view_for("family", "女儿", bed=3)
        self.assertFalse(any("腿疼" in e["text"] for e in fam["timeline"]),
                         "重启后 4 床的记录串到 3 床家属的时间线里了")
        # 院长端待核实明细还写着床号
        v = state.view_for("admin", "院长")
        self.assertEqual(v["pendingList"][0]["bed"], 3)
    # ── 11. 回执差额 / 修订痕迹 / 班次归属 ──
    def test_receipt_says_what_was_added_after_signing(self):
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        state.apply("relief", {"id": "HL-0800", "name": "小周"}, "nurse.confirm", {})
        c = state.view_for("admin", "院长")["confirm"]
        self.assertEqual(c["seenItems"], c["count"])
        self.assertEqual(c["addedAfter"], 0)

        # 签字之后又补了一条：差额要能算出来，而且要说明不在她签字看到的那份里
        state.apply("nurse", a, "nurse.say", {"text": "三床还咳，痰更黄了"})
        c2 = state.view_for("admin", "院长")["confirm"]
        self.assertEqual(c2["count"], c2["seenItems"] + 1)
        self.assertEqual(c2["addedAfter"], 1)

    def test_edits_leave_a_readable_trace(self):
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        state.apply("nurse", a, "nurse.edit", {"index": 0, "text": "咳嗽比昨天多"})

        revs = state.view_for("admin", "院长")["revisions"]
        self.assertTrue(revs, "改过交接单，账上就该有一行")
        self.assertEqual(revs[-1]["who"], "李秀莲")
        self.assertEqual(revs[-1]["byId"], "HL-0731")
        self.assertEqual(revs[-1]["after"], "咳嗽比昨天多")
        self.assertTrue(revs[-1]["before"])

    def test_shift_rows_carry_the_actions_inside_their_window(self):
        a = {"id": "HL-0731", "role": "nurse", "name": "李秀莲"}
        state.apply("nurse", a, "nurse.say", {"text": "三床咳得厉害"})
        state.apply("nurse", a, "nurse.say", {"text": "两小时看一次"})
        state.apply("nurse", a, "nurse.say", {"text": "都正常"})
        state.apply("relief", {"id": "HL-0800", "name": "小周"}, "nurse.confirm", {})

        rows = state.view_for("admin", "院长")["shifts"]
        self.assertEqual(len(rows), 2)
        current = rows[0]["members"]
        ids = [m["id"] for m in current]
        self.assertIn("HL-0731", ids)
        self.assertTrue(any("交班" in a for m in current if m["id"] == "HL-0731" for a in m["acts"]))
        # 下一个班还没开始：它的窗口里不该出现这一班的动作
        self.assertEqual(rows[1]["members"], [], rows[1])
    # ── 12. 没听出床号也不能崩 ──
    def test_followup_answer_without_a_bed_does_not_crash(self):
        """护理员先说了症状但没提床号，接着回答追问——这里以前会 500。"""
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "痰偏黄，咳得厉害"})
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "晚上每两小时看一次"})
        self.assertTrue(state.STATE["nurse"]["slots"]["todo"])
        self.assertIn("每两小时", state.STATE["nurse"]["slots"]["todo"])
    # ── 12. 没听出床号也不能崩 ──
    def test_followup_answer_without_a_bed_does_not_crash(self):
        """护理员先说了症状但没提床号，接着回答追问——这里以前会 500。"""
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "痰偏黄，咳得厉害"})
        state.apply("nurse", "李秀莲", "nurse.say", {"text": "晚上每两小时看一次"})
        self.assertTrue(state.STATE["nurse"]["slots"]["todo"])
        self.assertIn("每两小时", state.STATE["nurse"]["slots"]["todo"])

    def test_staff_number_is_used_not_the_database_id(self):
        """账本上写工号；数据库自增 id 只是行号，不能冒充工号。"""
        self.assertEqual(state.person({"id": 2, "name": "李秀莲"}), ("李秀莲", ""))
        self.assertEqual(state.person({"id": 2, "name": "李秀莲", "staffNo": "HL-0731"}),
                         ("李秀莲", "HL-0731"))
        self.assertEqual(state.person({"id": "HL-0731", "name": "李秀莲"}),
                         ("李秀莲", "HL-0731"))


if __name__ == "__main__":
    unittest.main()
