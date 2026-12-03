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
from domain import memory, state  # noqa: E402


class DomainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        memory.DB_PATH = cls.tmp.name
        memory.init()
        # 测试里绝不真的去调模型
        state.prepare = lambda text: None

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls.tmp.name)
        except OSError:
            pass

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
        self.say("三床咳得厉害，四床今天不想吃饭")
        self.assertEqual(state.bed_num(state.STATE["nurse"]["slots"]["bed"]), 3)
        self.assertTrue(any(s.startswith("4 床") for s in state.STATE["nurse"]["side"]))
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

    def test_close_risk_requires_resolution(self):
        self.say("三床痰黄咳得厉害")
        rid = [o for o in state.STATE["open"] if o["kind"] == "risk"][0]["id"]
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "open.close", {"id": rid, "note": ""})
        state.apply("nurse", "李秀莲", "open.close", {"id": rid, "note": "已看过，痰色转浅"})
        item = [o for o in state.STATE["open"] if o["id"] == rid][0]
        self.assertTrue(item["closed"])
        self.assertEqual(item["resolution"], "已看过，痰色转浅")

    def test_elder_catchall_creates_task(self):
        state.apply("elder", "王秀兰", "elder.say", {"text": "我想上厕所"})
        self.assertTrue([o for o in state.STATE["open"]
                         if "需要人到床边" in o["text"] and not o["closed"]])

    # ── 4. 视图不许替用户说话 ──
    def test_family_view_never_contains_medical_data(self):
        v = state.view_for("family", "女儿")
        for banned in ("用药", "audit", "events", "facts", "pendingCount"):
            self.assertNotIn(banned, v)
        self.assertEqual(v["resident"]["bed"], 3)

    def test_family_summary_is_empty_without_records(self):
        state.STATE["events"] = []
        v = state.view_for("family", "女儿")
        self.assertIsNone(v["today"])
        self.assertIsNone(v["watch"])
        self.assertEqual(v["timeline"], [])

    def test_no_handover_means_no_fake_watch(self):
        v = state.view_for("family", "女儿")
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
        self.assertTrue(a["handover"]["items"])
        self.assertTrue(all(i["bed"] == 7 for i in a["handover"]["items"]))

    # ── 按日期存档：每天的账本冻结一份，出问题按日期翻回来 ──
    def test_archive_freezes_the_day(self):
        a = state.view_for("admin", "院长")
        self.assertEqual(len(a["archive"]), 0)        # 还没有任何动作，就没有存档
        self.say("三床咳得厉害，痰黄，扶着坐起来了")
        self.assertEqual(len(state.view_for("admin", "院长")["archive"]), 1)
        self.say("两小时看一次，更黄叫护士")
        self.finish()
        state.apply("relief", "小周", "nurse.confirm", {})
        a = state.view_for("admin", "院长")
        snap = a["archive"][0]
        self.assertEqual(snap["date_key"], a["today_key"])
        self.assertEqual(snap["stats"]["confirmedBy"], "小周")
        self.assertEqual(snap["stats"]["count"], a["stats"]["count"])
        self.assertEqual(len(snap["open"]), len(a["open"]))
        # 存档跟着状态走：关掉一件，当天的存档也跟着少一件
        target = snap["open"][0]
        state.apply("nurse", "李秀莲", "open.close", {"id": target["id"], "note": "做完了"})
        snap2 = state.view_for("admin", "院长")["archive"][0]
        self.assertEqual(snap2["stats"]["open"], snap["stats"]["open"] - 1)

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
        self.assertEqual(state.STATE["nurse"]["confirmedBy"], "小周")
        self.assertEqual(state.STATE["nurse"]["seenItems"], state.brief_count())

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
        self.assertTrue(roles.may("nurse", "nurse.check"))
        self.assertTrue(roles.may("nurse", "nurse.note"))
        self.assertFalse(roles.may("nurse", "nurse.confirm"))
        self.assertFalse(roles.may("elder", "nurse.say"))
        self.assertFalse(roles.may("family", "open.close"))
        self.assertFalse(roles.may("admin", "reset"))
        self.assertTrue(roles.may("family", "family.undo"))

    def test_views_build_for_every_role(self):
        for role, who in (("nurse", "李秀莲"), ("relief", "小周"), ("elder", "王秀兰"),
                          ("family", "女儿"), ("admin", "院长")):
            v = state.view_for(role, who)
            self.assertEqual(v["role"], role)

    # ── 6. 按验收脚本走查时补的五条（2026-12-03）──
    def test_one_segment_can_carry_two_anomalies(self):
        """「咳得厉害痰黄」是一个分句里的两件事，不能只留第一件。"""
        self.say("三床咳得厉害痰黄")
        sl = state.STATE["nurse"]["slots"]
        self.assertIn("咳嗽", sl["anomaly"])
        self.assertIn("痰偏黄", sl["anomaly"])

    def test_elder_question_does_not_move_the_clock(self):
        """老人问一句「我妈什么时候来接我」，不该把全院时钟推到 23:40。"""
        state.apply("family", "女儿", "family.change", {"raw": "我这周改周五下午了"})
        before = state.STATE["clock"]
        state.apply("elder", "王秀兰", "elder.say", {"text": "我妈什么时候来接我？"})
        self.assertEqual(state.STATE["clock"], before)
        self.assertIn("周五下午", state.STATE["elder"]["say"])

    def test_relief_answers_what_is_still_open(self):
        """界面上摆着「今晚有什么没关掉的？」，就得真回答，而不是回一份 3 床画像。"""
        self.say("三床痰黄咳得厉害")
        state.apply("relief", "小周", "relief.ask", {"text": "今晚有什么没关掉的？"})
        last = state.STATE["relief"]["chat"][-1]
        self.assertNotIn("profile", last)
        self.assertIn("没关掉", last["text"])
        self.assertIn("九防", last["text"])

    def test_no_bed_handover_says_ward_not_others(self):
        """没说床号时，交接单不能说「其余 N 位」——没有「主」就没有「其余」。"""
        self.say("今天一切都好，没什么事")
        self.say("不用特别盯")
        self.finish()
        h = state.STATE["handover"]
        self.assertIsNone(h["bed"])
        self.assertTrue(h["okLabel"].startswith("本班"), h["okLabel"])

    def test_elder_script_order_matches_the_demo(self):
        """没配语音时老人端按 ELDER_SCRIPT 顺序说，第 4 句必须是最后一幕要用的那句。"""
        self.assertEqual(state.ELDER_SCRIPT[0], "我妈怎么还不来接我？")
        self.assertEqual(state.ELDER_SCRIPT[2], "我今天能吃两片吗？")
        self.assertEqual(state.ELDER_SCRIPT[3], "我妈什么时候来接我？")

    # ── 7. 院长端口径（2026-12-03）──
    def test_admin_pending_counts_only_unverified(self):
        """「待核实」只数还没核实的：家属核实完，这个数要掉下去。"""
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿今天来接我"})
        self.assertEqual(state.view_for("admin", "院长")["ward"]["pending"], 1)
        state.apply("family", "女儿", "family.resolve", {"index": 0, "accept": False})
        self.assertEqual(state.view_for("admin", "院长")["ward"]["pending"], 0)

    def test_admin_open_sorted_by_urgency(self):
        """未闭合按「谁在等」排：呼叫 > 用药 > … > 交班遗留。"""
        self.say("三床痰黄咳得厉害")
        state.apply("elder", "王秀兰", "elder.call", {})
        state.apply("elder", "王秀兰", "elder.say", {"text": "我今天能吃两片吗？"})
        a = state.view_for("admin", "院长")
        kinds = [o["kind"] for o in a["open"]]
        self.assertEqual(kinds[:2], ["call", "med"])
        self.assertLess(kinds.index("call"), kinds.index("task"))
        self.assertEqual(a["urgent"], {"n": 2, "call": 1, "med": 1})

    def test_admin_coverage_splits_named_blanket_side(self):
        """6 位 = 1 位具名交接 + 4 位「其余都正常」+ 1 位只记了忌口，且 0 位没提到。"""
        self.say("三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。")
        self.say("更黄就叫护士")
        self.finish()
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual(c["total"], 6)
        self.assertEqual((c["named"], c["namedBeds"]), (1, [3]))
        self.assertEqual((c["blanket"], c["blanketBeds"]), (4, [4, 6, 7, 8]))
        self.assertEqual((c["sideOnly"], c["sideOnlyBeds"]), (1, [5]))
        self.assertEqual(c["unmentioned"], 0)

    def test_admin_coverage_flags_unmentioned_when_confirmation_missing(self):
        """老库没有「其余 N 位无异常」这条确认时，没被提到的人必须露出来，不能当成交过了。"""
        self.say("三床痰黄咳得厉害")
        self.say("两小时看一次")
        self.finish()
        state.STATE["handover"]["okNames"] = []
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual(c["unmentioned"], 5)
        self.assertEqual(c["unmentionedBeds"], [4, 5, 6, 7, 8])

    def test_admin_keeps_closed_with_resolution(self):
        """账本里「已关闭」要带处理结果——院长看的不是关了，是怎么关的。"""
        self.say("三床痰黄咳得厉害")
        rid = [o for o in state.STATE["open"] if o["kind"] == "risk"][0]["id"]
        state.apply("relief", "小周", "open.close", {"id": rid, "note": "夜里查了两次，痰转淡"})
        a = state.view_for("admin", "院长")
        self.assertEqual(len(a["closed"]), 1)
        self.assertEqual(a["closed"][0]["resolution"], "夜里查了两次，痰转淡")
        self.assertEqual(a["closed"][0]["by"], "小周")

    # ── 8. 多住民：逐个核对 + 补录（2026-12-03）──
    def _demo_handover(self):
        self.say("三床那个老太太今儿个有点闹，水也不咋喝，咳得比昨天多，痰有点黄，已经让她坐起来半小时了。五床别给她放香菜啊。")
        self.say("更黄就叫护士")
        self.finish()

    def test_individual_check_upgrades_coverage(self):
        """「一句都正常」和「逐个核对过」是两回事：点过核对，绿色那一段要落到核对里。"""
        self._demo_handover()
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual((c["blanket"], c["verified"]), (4, 0))
        state.apply("nurse", "李秀莲", "nurse.check", {"bed": 4})
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual((c["blanket"], c["verified"]), (3, 1))
        self.assertEqual(c["verifiedBeds"], [4])
        for b in (6, 7, 8):
            state.apply("nurse", "李秀莲", "nurse.check", {"bed": b})
        c = state.view_for("admin", "院长")["coverage"]
        self.assertEqual((c["blanket"], c["verified"]), (0, 4))
        self.assertEqual(c["unmentioned"], 0)

    def test_extra_note_counts_as_named(self):
        """交班后补录的住民，要算「具名交接」，并进院长端的交接项。"""
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("nurse", "李秀莲", "nurse.note", {"bed": 7, "text": "下午说腿疼，扶了一把"})
        a = state.view_for("admin", "院长")
        self.assertEqual(a["coverage"]["namedBeds"], [3, 7])
        self.assertIn(7, [i["bed"] for i in a["handover"]["items"]])
        self.assertTrue(any(i["k"] == "note" for i in a["handover"]["items"]))

    def test_check_and_note_need_a_sheet_first(self):
        """没有交接单就不能核对/补录；替班的人也不能替交班的人核对。"""
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "nurse.check", {"bed": 4})
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "nurse.note", {"bed": 4, "text": "x"})
        self.assertFalse(roles.may("relief", "nurse.check"))
        self.assertFalse(roles.may("relief", "nurse.note"))

    def test_extra_note_reaches_the_receiver(self):
        """补录要送到接班的人手上，也要算进她签字时说「看到几条」。

        以前 seenItems 只数 handover_count()（不含补录），于是院长端
        「看到 7 项」对着一本 8 条的账；替班的「今晚要看什么」更是压根看不到补录。
        """
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("nurse", "李秀莲", "nurse.note", {"bed": 6, "text": "六床便秘三天了"})

        r = state.view_for("relief", "小周")
        self.assertTrue(any("便秘" in i["t"] for i in r["brief"]["items"]),
                        "补录没送到接班人的『今晚要看什么』里")
        self.assertEqual(r["confirm"]["count"], len(r["brief"]["items"]))

        state.apply("relief", "小周", "nurse.confirm", {})
        a = state.view_for("admin", "院长")
        self.assertEqual(a["stats"]["seenItems"], a["stats"]["count"])   # 确认那一刻已经看全

        # 确认之后再补一条：回执的「看到」不动，账本多一条，差额要能被算出来
        state.apply("nurse", "李秀莲", "nurse.note", {"bed": 7, "text": "七床晚上说腿疼"})
        a = state.view_for("admin", "院长")
        self.assertEqual(a["stats"]["seenItems"], a["stats"]["count"] - 1)

    def test_ledger_keeps_revision_trace(self):
        """交接单被改过，账本上要留得住「原来是怎么写的」。"""
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("nurse", "李秀莲", "nurse.edit", {"index": 0, "text": "咳嗽比昨天多"})
        a = state.view_for("admin", "院长")
        rev = a["revisions"]
        self.assertEqual(len(rev), 1)
        self.assertTrue(rev[0]["before"], "改前那一句必须留着")
        self.assertIn("咳嗽比昨天多", rev[0]["after"])
        self.assertEqual(rev[0]["by_id"], "HL-0731")
        self.assertEqual(len(a["archive"][0]["revisions"]), 1, "存档里也要带上")

    def test_archive_marks_today_as_unfrozen(self):
        """今天那份还在长（frozen=False），换天之后才定稿（frozen=True）。"""
        import datetime
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        a = state.view_for("admin", "院长")
        self.assertEqual(len(a["archive"]), 1)
        self.assertFalse(a["archive"][0]["frozen"])

        old = state.TODAY
        try:
            state.TODAY = old + datetime.timedelta(days=1)
            state.apply("nurse", "李秀莲", "nurse.say", {"text": "四床今天挺精神"})
            a2 = state.view_for("admin", "院长")
            by = {x["date_key"]: x for x in a2["archive"]}
            self.assertTrue(by[old.isoformat()]["frozen"], "昨天那份要定稿")
            self.assertFalse(by[state.TODAY.isoformat()]["frozen"])
        finally:
            state.TODAY = old

    def test_shift_lists_everyone_on_duty(self):
        """一个班不止一个人：班次里要列出这一班在岗的每一位，动作只数记录里有的。"""
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("relief", "小周", "nurse.confirm", {})
        shifts = state.view_for("admin", "院长")["shifts"]
        day, night = shifts[0], shifts[1]
        self.assertEqual(day["onDuty"], len(day["members"]))
        self.assertGreaterEqual(day["onDuty"], 2)          # 一个班不止一个人
        self.assertEqual(night["onDuty"], len(night["members"]))

        li = [m for m in day["members"] if m["name"] == "李秀莲"][0]
        self.assertTrue(any("交班" in a for a in li["acts"]))
        zhou = [m for m in night["members"] if m["name"] == "小周"][0]
        self.assertTrue(any("确认接班" in a for a in zhou["acts"]))

        # 没有账号的人留空——系统不认识她，不替她编一条动作
        anon = [m for m in day["members"] if not m["account"]]
        self.assertTrue(anon)
        self.assertTrue(all(m["acts"] == [] for m in anon))

    def test_ward_numbers_have_details_behind_them(self):
        """本班四个数字都能点开：有变化的人、待核实、护理记录，各自带明细。

        「待核实」只给床号/时间/冲突点，不给老人原话——未经核实的话不复述。
        """
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("elder", "王秀兰", "elder.say", {"text": "我女儿今天来接我"})
        w = state.view_for("admin", "院长")["ward"]
        self.assertEqual(len(w["changedList"]), w["changed"])
        self.assertEqual(len(w["pendingList"]), w["pending"])
        self.assertEqual(len(w["recordList"]), w["records"])
        self.assertTrue(w["changedList"][0]["name"])
        self.assertTrue(w["pendingList"])
        self.assertNotIn("text", w["pendingList"][0])       # 不给原话
        self.assertIn("档案", w["pendingList"][0]["conflict"])

    def test_same_name_is_told_apart_by_staff_id(self):
        """同名不串人：姓名一样，靠工号分开记。

        以前记录里只有姓名，一层楼两个「李秀莲」就会在账本上并成一个人；
        现在每条动作都带 by_id，班次里各自只算自己的，反查不出就留空、不猜。
        """
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()                                  # 这份交接单是 HL-0731 交的
        dup = {"id": "HL-0901", "name": "李秀莲", "role": "护理员"}
        state.STAFF["夜班"].append(dup)
        try:
            # 同名时反查不出工号：宁可返回 None，也不张冠李戴
            self.assertIsNone(state.staff_id("李秀莲"))
            a = {"role": "nurse", "name": "李秀莲", "id": "HL-0731"}
            b = {"role": "nurse", "name": "李秀莲", "id": "HL-0901"}
            state.apply("nurse", a, "nurse.check", {"bed": 4})
            state.apply("nurse", b, "nurse.check", {"bed": 5})

            v = state.view_for("admin", "院长")
            self.assertEqual([c["by_id"] for c in v["verified"]], ["HL-0731", "HL-0901"])

            day = [m for m in v["shifts"][0]["members"] if m["id"] == "HL-0731"][0]
            night = [m for m in v["shifts"][1]["members"] if m["id"] == "HL-0901"][0]
            self.assertTrue(any(x.startswith("交班") for x in day["acts"]))
            self.assertIn("逐个核对 1 位（4 床）", day["acts"])
            self.assertEqual(night["acts"], ["逐个核对 1 位（5 床）"])
            # 交班是 A 交的，不能因为同名就算到 B 头上
            self.assertEqual(v["handover"]["by_id"], "HL-0731")
        finally:
            state.STAFF["夜班"].remove(dup)

    def test_checked_bed_is_not_counted_twice(self):
        """补录过的人算「具名交接」，不能再算一次「逐个核对」。

        否则色带说 1 位核对过，账本第二节却列出 2 行——又是数字和明细对不上。
        """
        self.say("三床咳得厉害，痰黄")
        self.say("两小时看一次")
        self.finish()
        state.apply("nurse", "李秀莲", "nurse.note", {"bed": 6, "text": "六床便秘三天了"})
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "nurse.check", {"bed": 6})
        state.apply("nurse", "李秀莲", "nurse.check", {"bed": 4})
        a = state.view_for("admin", "院长")
        self.assertEqual([c["bed"] for c in a["verified"]], [4])
        self.assertEqual(a["coverage"]["verified"], 1)
        self.assertEqual(a["coverage"]["namedBeds"], [3, 6])

    def test_call_close_requires_resolution(self):
        """呼叫和用药、九防一样，关掉时必须写一句怎么处理的。"""
        state.apply("elder", "王秀兰", "elder.call", {})
        cid = [o for o in state.STATE["open"] if o["kind"] == "call"][0]["id"]
        with self.assertRaises(ValueError):
            state.apply("nurse", "李秀莲", "open.close", {"id": cid, "note": ""})
        state.apply("nurse", "李秀莲", "open.close", {"id": cid, "note": "已到床边，扶她上了厕所"})
        item = [o for o in state.STATE["open"] if o["id"] == cid][0]
        self.assertTrue(item["closed"])
        self.assertIn("上了厕所", item["resolution"])


if __name__ == "__main__":
    unittest.main()
