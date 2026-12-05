"""
机构名册的测试。

这些是「真实项目」和「演示装置」的分界线：
  1. 床位是业务主键，一个人一张床，占用的床不能再写一个人
  2. 转出不删档案（历史交接单还要对得上人），但会释放床位、解绑家属与设备
  3. 一家机构不能没有院长；最后一个院长不能停用或降级
  4. 管理操作全部留审计
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import auth      # noqa: E402
import fixture   # noqa: E402
import org       # noqa: E402


class OrgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.isolated_db(cls)
        org.init()
        auth.init()

    @classmethod
    def tearDownClass(cls):
        fixture.cleanup(cls)

    def setUp(self):
        fixture.wipe()
        self.org_id = org.create_org("金水阳光护理院", "阳光", "金水路 1 号", "0371-000")
        self.admin = org.create_staff(
            self.org_id, {"display_name": "张院长", "role": "admin", "username": "zhang"},
            auth.hash_password("jieban2026"), actor="张院长")

    # ── 机构 ──
    def test_only_one_organization(self):
        with self.assertRaises(ValueError):
            org.create_org("第二家", "二")
        self.assertEqual(org.current()["name"], "金水阳光护理院")

    def test_update_org(self):
        org.update_org(self.org_id, {"name": "金水阳光护理院（东区）", "phone": "0371-111"}, "张院长")
        self.assertEqual(org.current()["name"], "金水阳光护理院（东区）")
        self.assertTrue(org.audit(self.org_id))

    # ── 楼层 / 班组 / 床位 ──
    def test_bed_crud_and_unique_code(self):
        floor = org.create_floor(self.org_id, "一楼", "张院长")
        team = org.create_team(self.org_id, "甲班", floor, "张院长")
        bed = org.create_bed(self.org_id, 3, "103", floor, team, "张院长")
        self.assertEqual(org.beds(self.org_id)[0]["code"], 3)
        with self.assertRaises(ValueError):
            org.create_bed(self.org_id, 3, "103", floor, team, "张院长")
        org.update_bed(self.org_id, bed, {"code": 4, "room": "104"}, "张院长")
        self.assertEqual(org.beds(self.org_id)[0]["code"], 4)
        org.delete_bed(self.org_id, bed, "张院长")
        self.assertEqual(org.beds(self.org_id), [])

    def test_cannot_delete_floor_with_beds(self):
        floor = org.create_floor(self.org_id, "一楼", "张院长")
        org.create_bed(self.org_id, 3, "103", floor, None, "张院长")
        with self.assertRaises(ValueError):
            org.delete_floor(self.org_id, floor, "张院长")

    # ── 工作区（顶部栏那行说明）──
    def test_floor_area_counts_rooms(self):
        floor = org.create_floor(self.org_id, "2 楼", "张院长")
        area = org.set_floor_area(self.org_id, floor, "A1", 2, "A12001", "A12015", "张院长")
        self.assertEqual(area["building"], "A1")
        self.assertEqual(area["floorNo"], 2)
        self.assertEqual(area["rooms"], 15)
        self.assertIn("A12001–A12015", area["label"])
        self.assertIn("一层 15 间", area["label"])

    def test_floor_without_area_has_none(self):
        org.create_floor(self.org_id, "2 楼", "张院长")
        self.assertIsNone(org.floor_area(org.floors(self.org_id)[0]))

    def test_staff_area_follows_team(self):
        floor = org.create_floor(self.org_id, "2 楼", "张院长")
        team = org.create_team(self.org_id, "甲班", floor, "张院长")
        org.set_floor_area(self.org_id, floor, "A1", 2, "A12001", "A12015", "张院长")
        staff = org.create_staff(
            self.org_id, {"display_name": "李秀莲", "role": "nurse", "username": "lixiulian",
                          "team_id": team}, auth.hash_password("jieban2026"), actor="张院长")
        area = org.staff_area(self.org_id, staff)
        self.assertEqual(area["label"], "A1 号楼 2 楼 · A12001–A12015（一层 15 间）")
        stranger = org.create_staff(
            self.org_id, {"display_name": "小周", "role": "relief", "username": "xiaozhou"},
            auth.hash_password("jieban2026"), actor="张院长")
        self.assertEqual(org.staff_area(self.org_id, stranger)["building"], "A1")

    def test_cannot_delete_bed_with_resident(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        with self.assertRaises(ValueError):
            org.delete_bed(self.org_id, bed, "张院长")

    # ── 老人 ──
    def test_one_resident_per_bed(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        with self.assertRaises(ValueError):
            org.create_resident(self.org_id, {"name": "陈桂兰", "bed_id": bed}, "张院长")

    def test_move_resident_to_free_bed(self):
        a = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        b = org.create_bed(self.org_id, 4, "104", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": a}, "张院长")
        org.update_resident(self.org_id, rid, {"bed_id": b}, "张院长")
        self.assertEqual(org.resident(self.org_id, rid)["bed_code"], 4)
        self.assertEqual(org.counts(self.org_id)["residents"], 1)

    def test_discharge_frees_bed_and_revokes_family(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        link = org.invite_family(self.org_id, rid, {"name": "王芳", "relation": "女儿"},
                                 "code123456", org.now_plus(86400), "张院长")
        org.issue_pair_code(self.org_id, bed, "123456", org.now_plus(900), "张院长")
        org.discharge_resident(self.org_id, rid, "张院长")
        self.assertEqual(org.residents(self.org_id), [])
        self.assertEqual(org.residents(self.org_id, include_out=True)[0]["status"], "out")
        self.assertFalse(org.family_link(link)["active"])
        self.assertEqual(org.kiosks(self.org_id), [])
        self.assertEqual(org.beds(self.org_id)[0]["resident_id"], None, "床位应重新可选")

    # ── 员工 ──
    def test_last_admin_is_protected(self):
        with self.assertRaises(ValueError):
            org.update_staff(self.org_id, self.admin, {"active": False}, "系统")
        with self.assertRaises(ValueError):
            org.update_staff(self.org_id, self.admin, {"role": "nurse"}, "系统")
        org.create_staff(self.org_id, {"display_name": "李院长", "role": "admin", "username": "li2"},
                         auth.hash_password("jieban2026"), actor="系统")
        org.update_staff(self.org_id, self.admin, {"role": "nurse"}, "系统")
        self.assertEqual(org.staff(self.org_id)[0]["role"], "nurse")

    def test_username_rules(self):
        with self.assertRaises(ValueError):
            org.create_staff(self.org_id, {"display_name": "短账号", "role": "nurse", "username": "ab"},
                             auth.hash_password("jieban2026"), actor="系统")
        with self.assertRaises(ValueError):
            org.create_staff(self.org_id, {"display_name": "重复", "role": "nurse", "username": "zhang"},
                             auth.hash_password("jieban2026"), actor="系统")

    def test_staff_projection_never_includes_hash(self):
        for row in org.staff(self.org_id):
            self.assertNotIn("password_hash", row)

    # ── 家属与设备 ──
    def test_invite_reissue_and_revoke(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        link = org.invite_family(self.org_id, rid, {"name": "王芳", "relation": "女儿"},
                                 "oldcode123", org.now_plus(86400), "张院长")
        org.reissue_invite(self.org_id, link, "newcode456", org.now_plus(86400), "张院长")
        self.assertIsNone(org.family_by_invite("oldcode123"))
        self.assertIsNotNone(org.family_by_invite("newcode456"))
        org.revoke_family(self.org_id, link, "张院长")
        self.assertIsNone(org.family_by_invite("newcode456"))

    def test_invite_requires_a_bed(self):
        rid = org.create_resident(self.org_id, {"name": "还没分床"}, "张院长")
        with self.assertRaises(ValueError):
            org.invite_family(self.org_id, rid, {"name": "家属"}, "nobed12345",
                              org.now_plus(86400), "张院长")

    def test_removing_unknown_kiosk_is_an_error(self):
        with self.assertRaises(ValueError):
            org.remove_kiosk(self.org_id, 9999, "张院长")

    def test_contacts_follow_the_bed(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        org.invite_family(self.org_id, rid, {"name": "王芳", "relation": "女儿", "phone": "138"},
                          "famcode123", org.now_plus(86400), "张院长")
        contacts = org.contacts(self.org_id)
        self.assertEqual(contacts[3]["name"], "王芳")
        self.assertEqual(contacts[3]["relation"], "女儿")

    # ── 名册投影 ──
    def test_roster_projection(self):
        for code, name, visit in ((7, "孙尽忠", "周五下午"), (3, "王秀兰", "周三上午")):
            bed = org.create_bed(self.org_id, code, "10%d" % code, None, None, "张院长")
            org.create_resident(self.org_id, {"name": name, "bed_id": bed, "age": 80,
                                              "note": "别叫奶奶", "visit_slot": visit}, "张院长")
        roster = org.roster(self.org_id)
        self.assertEqual([r["bed"] for r in roster], [3, 7], "按床位号排序")
        self.assertEqual(roster[0]["visit"], "周三上午")
        self.assertEqual(roster[0]["note"], "别叫奶奶")
        self.assertEqual(org.ward_beds(self.org_id), 2)

    def test_counts(self):
        bed = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed}, "张院长")
        counts = org.counts(self.org_id)
        self.assertEqual(counts["beds"], 1)
        self.assertEqual(counts["staff"], 1)
        self.assertEqual(counts["residents"], 1)

    def test_every_write_is_audited(self):
        org.create_floor(self.org_id, "一楼", "张院长")
        actions = [row["action"] for row in org.audit(self.org_id)]
        self.assertIn("floor.create", actions)


if __name__ == "__main__":
    unittest.main()
