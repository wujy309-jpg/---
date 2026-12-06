"""
进食记录：换算、分类、落账。

这一组守四条底线：

    1. 模型给的是「这一份多少千卡」，落库一律换成「每 100 克」——
       否则护理员每改一次克数都要反推，来回几次数字就漂了
    2. 「吃了多少」必须真的折算。照片证明不了盘里剩多少，所以档位由人选，
       但选了「少量」还按整盘算，这个功能就是骗人的
    3. 结构标签只说「这一餐缺什么」，不是营养评分；质地只是提示，
       吃了年糕不等于噎食——九防仍然只由 engine 的口述规则判定
    4. 吃得少要有人管：正在交这位就进异常格，连着两餐就开一条未闭合事项

不需要 key，不需要起服务：`python3 -m unittest discover -s tests -v`
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import fixture                                    # noqa: E402
from domain import agent, meal, state             # noqa: E402


class MealRulesTest(unittest.TestCase):
    """纯函数，不碰状态。"""

    def test_serving_becomes_per_100g(self):
        """232 千卡 / 200 克 → 116 千卡每百克；改克数只乘一次。"""
        got = meal.clean([{"name": "米饭", "grams": 200, "kcal": 232,
                           "protein": 5, "carb": 52, "fat": 1}])
        self.assertEqual(got[0]["kcal100"], 116)
        self.assertEqual(got[0]["protein100"], 2.5)
        self.assertEqual(got[0]["carb100"], 26.0)
        self.assertEqual(got[0]["fat100"], 0.5)
        # 换成 250 克，热量应该跟着走，而不是沿用 232
        bigger = dict(got[0], grams=250)
        self.assertEqual(meal.totals([bigger], 1.0)["kcal"], 290)

    def test_macros_fill_in_missing_kcal(self):
        """只给了三大营养素 → 按 4/4/9 算热量，不留一个 0 千卡的菜。"""
        got = meal.clean([{"name": "鸡蛋", "grams": 50,
                           "protein": 6, "carb": 0, "fat": 5}])
        # (6*4 + 5*9) = 69 千卡 / 50 克 → 138 每百克
        self.assertEqual(got[0]["kcal100"], 138)

    def test_numbers_are_clamped(self):
        """模型会给出 5000 千卡的一碗饭、负的克数。一律夹住。"""
        got = meal.clean([{"name": "怪东西", "grams": -5, "kcal": 5000,
                           "protein": -3, "carb": 9000, "fat": 999}])
        self.assertEqual(got[0]["grams"], 1)
        self.assertLessEqual(got[0]["kcal100"], 900)
        self.assertGreaterEqual(got[0]["protein100"], 0.0)
        self.assertLessEqual(got[0]["carb100"], 100.0)
        self.assertLessEqual(got[0]["fat100"], 100.0)

    def test_nameless_items_are_dropped(self):
        got = meal.clean([{"grams": 200}, {"name": "   "}, {"name": "米饭"}])
        self.assertEqual([i["name"] for i in got], ["米饭"])

    def test_eaten_ratio(self):
        items = meal.clean([{"name": "米饭", "grams": 200, "kcal": 232, "protein": 5, "carb": 52, "fat": 1}])
        self.assertEqual(meal.totals(items, meal.EATEN[0][1])["kcal"], 232)   # 全部
        self.assertEqual(meal.totals(items, meal.EATEN[1][1])["kcal"], 162)   # 大半
        self.assertEqual(meal.totals(items, meal.EATEN[2][1])["kcal"], 70)    # 少量
        self.assertEqual(meal.totals(items, meal.EATEN[3][1])["kcal"], 0)     # 没吃

    def test_structure_says_what_is_missing(self):
        rice = {"name": "米饭", "grams": 200, "kcal": 232, "protein": 5, "carb": 52, "fat": 1}
        fish = {"name": "清蒸鲈鱼", "grams": 120, "kcal": 140, "protein": 22, "carb": 0, "fat": 6}
        veg = {"name": "炒青菜", "grams": 150, "kcal": 90, "protein": 3, "carb": 6, "fat": 6}
        self.assertIn("缺蔬菜", meal.structure(meal.clean([rice])))
        self.assertIn("没有优质蛋白", meal.structure(meal.clean([rice])))
        self.assertEqual(meal.structure(meal.clean([rice, fish, veg])), [])
        self.assertIn("主食为主", meal.structure(meal.clean([rice])))

    def test_structure_flags_sugary_drink(self):
        cola = {"name": "可乐", "grams": 330, "kcal": 140, "protein": 0, "carb": 35, "fat": 0}
        rice = {"name": "米饭", "grams": 200, "kcal": 232, "protein": 5, "carb": 52, "fat": 1}
        self.assertIn("含糖饮料", meal.structure(meal.clean([rice, cola])))

    def test_texture_is_a_hint_not_a_verdict(self):
        """名字能认出来的质地优先于模型；认不出来就是「普通」。"""
        self.assertEqual(meal.texture_of("汤圆"), "sticky")
        self.assertEqual(meal.texture_of("清蒸鲈鱼"), "bony")
        self.assertEqual(meal.texture_of("小米粥"), "soft")
        self.assertEqual(meal.texture_of("苹果"), "normal")
        # 模型说软烂，但名字是鱼——名字更靠得住
        self.assertEqual(meal.texture_of("清蒸鲈鱼", "soft"), "bony")
        self.assertEqual(meal.textures(meal.clean([{"name": "汤圆", "grams": 100},
                                                   {"name": "苹果", "grams": 100}])), ["黏糯"])

    def test_kind_falls_back_to_name(self):
        self.assertEqual(meal.kind_of("蛋炒饭"), "staple")
        self.assertEqual(meal.kind_of("炒青菜"), "veg")
        self.assertEqual(meal.kind_of("可乐"), "drink")
        self.assertEqual(meal.kind_of("不认识的东西"), "other")
        # 模型给了就直接采信
        self.assertEqual(meal.kind_of("米饭", "protein"), "protein")


class MealRecordTest(unittest.TestCase):
    """落账、视图、以及「吃得少」之后该发生什么。"""

    @classmethod
    def setUpClass(cls):
        fixture.isolated_db(cls)
        fixture.boot()

    def setUp(self):
        state.reset()

    def who(self):
        return {"name": "李秀莲", "id": "HL-0731", "role": "nurse"}

    def eat(self, bed=3, eaten=1, items=None, note="", engine="manual"):
        state.apply("nurse", self.who(), "nurse.meal", {
            "bed": bed, "slot": 1, "eaten": eaten,
            "items": items if items is not None else [
                {"name": "米饭", "grams": 200, "kcal": 232, "protein": 5, "carb": 52, "fat": 1},
                {"name": "清蒸鲈鱼", "grams": 120, "kcal": 140, "protein": 22, "carb": 0, "fat": 6},
            ],
            "note": note, "engine": engine,
        })

    def test_records_three_layers(self):
        self.eat(eaten=1)
        rows = meal.today_rows(3)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["eatenLabel"], "大半")
        # (232 + 140) * 0.7 ≈ 260.4。落到 261 是因为中间存的是「每 100 克」并按整数取整：
        # 鱼的 116.67 存成 117，回来就多出零点几千卡。刻意不追这个精度——
        # 界面上本来也不显示小数。
        self.assertEqual(rows[0]["kcal"], 261)
        self.assertEqual(rows[0]["engine"], "manual")

        events = [e for e in state.STATE["events"] if e.get("tag") == "care:meal"]
        self.assertEqual(len(events), 1)
        self.assertIn("午餐", events[0]["text"])
        self.assertIn("吃了大半", events[0]["text"])

        audit = state.STATE["audit"][-1]
        self.assertIn("进食记录", audit["target"])
        self.assertEqual(audit["by_id"], "HL-0731")

    def test_family_sees_it_without_a_new_api(self):
        """家属端的时间线只读护理记录，所以拍一餐不用给家属端加接口。"""
        self.eat()
        view = state.view_for("family", "王芳", bed=3)
        line = [t["text"] for t in view["timeline"]]
        self.assertTrue(any("午餐" in text for text in line), line)

    def test_low_intake_lands_in_the_current_sheet(self):
        """正在交这一位 → 进这一班的异常格，护理员下一句就能带上。"""
        state.cur()["slots"]["bed"] = 3
        self.eat(eaten=2)
        self.assertIn("进食偏少", state.cur()["slots"]["anomaly"])

    def test_another_bed_does_not_pollute_the_sheet(self):
        state.cur()["slots"]["bed"] = 4
        self.eat(bed=3, eaten=2)
        self.assertNotIn("进食偏少", state.cur()["slots"]["anomaly"])

    def test_two_low_meals_open_a_task_once(self):
        self.eat(eaten=2)
        self.assertEqual([o for o in state.STATE["open"] if "进食偏少" in o["text"]], [])
        self.eat(eaten=3)
        opened = [o for o in state.STATE["open"] if "进食偏少" in o["text"]]
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0]["kind"], "task")
        # 第三餐不会再开一条
        self.eat(eaten=3)
        self.assertEqual(len([o for o in state.STATE["open"] if "进食偏少" in o["text"]]), 1)

    def test_normal_intake_does_not_open_anything(self):
        self.eat(eaten=0)
        self.eat(eaten=1)
        self.assertEqual([o for o in state.STATE["open"] if "进食偏少" in o["text"]], [])

    def test_text_only_meal_is_allowed(self):
        """没认出菜也能记一句：这才是「不编」的样子。"""
        state.apply("nurse", self.who(), "nurse.meal",
                    {"bed": 3, "slot": 2, "eaten": 3, "items": [], "note": "晚饭没吃"})
        row = meal.today_rows(3)[-1]
        self.assertEqual(row["kcal"], 0)
        self.assertEqual(row["summary"], "")
        self.assertIn("晚饭没吃", state.STATE["events"][-1]["text"])

    def test_refuses_empty_and_unknown_bed(self):
        with self.assertRaises(ValueError):
            state.apply("nurse", self.who(), "nurse.meal",
                        {"bed": 3, "slot": 1, "eaten": 1, "items": [], "note": ""})
        with self.assertRaises(ValueError):
            state.apply("nurse", self.who(), "nurse.meal",
                        {"bed": 99, "slot": 1, "eaten": 1, "items": [], "note": "x"})
        with self.assertRaises(ValueError):
            state.apply("nurse", self.who(), "nurse.meal",
                        {"bed": None, "slot": 1, "eaten": 1, "items": [], "note": "x"})

    def test_survives_a_restart(self):
        """meals 落自己的表，重启之后还在——不然「连续两餐」这类判断一重启就断。"""
        from domain import memory
        self.eat(eaten=2)
        memory.save(state.STATE)
        loaded = memory.load()
        self.assertEqual(len(loaded["meals"]), 1)
        self.assertEqual(loaded["meals"][0]["eatenLabel"], "少量")
        self.assertEqual(loaded["meals"][0]["items"][0]["name"], "米饭")


class MealVisionTest(unittest.TestCase):
    """模型这一侧只验「没有视觉能力时不许炸」和解析的容错。"""

    def test_without_vision_it_degrades_instead_of_raising(self):
        got = agent.meal_proposal(b"\xff\xd8\xff", )
        self.assertFalse(got["ok"])
        self.assertEqual(got["fallback"], "manual")
        self.assertIn("LLM_VISION_MODEL", got["error"])

    def test_empty_photo_is_a_kind_no(self):
        got = agent.meal_proposal(b"")
        self.assertFalse(got["ok"])

    def test_json_block_survives_markdown_fences(self):
        got = agent._json_block('好的：\n```json\n{"dishes":[{"name":"米饭"}]}\n```\n')
        self.assertEqual(got["dishes"][0]["name"], "米饭")
        self.assertIsNone(agent._json_block("模型今天不想说话"))

    def test_errors_are_translated(self):
        self.assertIn("看不了图", agent._vision_error('HTTP 400: {"error":"image_url unsupported"}'))
        self.assertIn("key", agent._vision_error("HTTP 401: unauthorized"))
        self.assertIn("429", agent._vision_error("HTTP 429: too many"))
        self.assertTrue(agent._vision_error("something weird"))


if __name__ == "__main__":
    unittest.main()
