"""
账号与会话的测试。

守的是这次改造最要紧的一条边界：
  1. 密码只存哈希，同样的密码两次入库也不同（盐）
  2. 会话是不透明随机串，可过期、可注销
  3. 角色是查出来的：停用账号 / 解除绑定，会话立刻失效
  4. 三种主体各自绑定到真实对象（员工账号 / 床位 / 老人）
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


class PasswordTest(unittest.TestCase):
    def test_policy(self):
        with self.assertRaises(ValueError):
            auth.check_password_policy("short1")
        with self.assertRaises(ValueError):
            auth.check_password_policy("onlyletters")
        self.assertEqual(auth.check_password_policy("jieban2026"), "jieban2026")

    def test_hash_and_verify(self):
        stored = auth.hash_password("jieban2026")
        self.assertNotIn("jieban2026", stored)
        self.assertTrue(auth.verify_password(stored, "jieban2026"))
        self.assertFalse(auth.verify_password(stored, "jieban2027"))
        self.assertFalse(auth.verify_password("garbage", "jieban2026"))
        self.assertFalse(auth.verify_password(stored, ""))

    def test_salt_makes_each_hash_unique(self):
        a = auth.hash_password("jieban2026")
        b = auth.hash_password("jieban2026")
        self.assertNotEqual(a, b)
        self.assertTrue(auth.verify_password(a, "jieban2026"))
        self.assertTrue(auth.verify_password(b, "jieban2026"))


class SessionTest(unittest.TestCase):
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
        self.org_id = org.create_org("金水阳光护理院", "阳光")
        self.admin_id = org.create_staff(
            self.org_id, {"display_name": "张院长", "role": "admin", "username": "zhang"},
            auth.hash_password("jieban2026"), actor="张院长")

    def test_login_issues_session_and_principal(self):
        got = auth.login("zhang", "jieban2026")
        self.assertIsNotNone(got)
        self.assertTrue(got["sid"])
        who = auth.principal(auth.resolve(got["sid"]))
        self.assertEqual(who["role"], "admin")
        self.assertEqual(who["name"], "张院长")
        self.assertEqual(who["orgId"], self.org_id)
        self.assertEqual(who["home"], "/admin")
        self.assertTrue(who["csrf"])

    def test_wrong_password_or_unknown_user(self):
        self.assertIsNone(auth.login("zhang", "wrong2026"))
        self.assertIsNone(auth.login("nobody", "jieban2026"))

    def test_logout_revokes(self):
        got = auth.login("zhang", "jieban2026")
        auth.revoke(got["sid"])
        self.assertIsNone(auth.resolve(got["sid"]))
        self.assertIsNone(auth.principal(auth.resolve(got["sid"])))

    def test_deactivated_account_loses_access(self):
        org.create_staff(self.org_id, {"display_name": "李院长", "role": "admin", "username": "li2"},
                         auth.hash_password("jieban2026"), actor="系统")
        got = auth.login("zhang", "jieban2026")
        org.update_staff(self.org_id, self.admin_id, {"active": False}, "系统")
        self.assertIsNone(auth.principal(auth.resolve(got["sid"])), "停用之后旧会话必须失效")

    def test_ttl_depends_on_subject(self):
        self.assertGreater(auth._ttl("kiosk"), auth._ttl("staff"))
        self.assertGreater(auth._ttl("family"), auth._ttl("staff"))

    def test_kiosk_pairing_binds_a_bed(self):
        bed_id = org.create_bed(self.org_id, 3, "103", None, None, "张院长")
        self.assertGreater(org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed_id}, "张院长"), 0)
        org.issue_pair_code(self.org_id, bed_id, "123456", org.now_plus(900), "张院长")
        got = auth.start_kiosk("123456")
        self.assertIsNotNone(got)
        who = auth.principal(auth.resolve(got["sid"]))
        self.assertEqual(who["role"], "elder")
        self.assertEqual(who["bed"], 3)
        self.assertEqual(who["residentName"], "王秀兰")
        self.assertIsNone(auth.start_kiosk("123456"), "配对码用过一次就作废")

    def test_expired_pair_code_is_rejected(self):
        bed_id = org.create_bed(self.org_id, 4, "104", None, None, "张院长")
        org.issue_pair_code(self.org_id, bed_id, "654321", org.now_plus(-10), "张院长")
        self.assertIsNone(auth.start_kiosk("654321"))

    def test_family_join_binds_the_resident(self):
        bed_id = org.create_bed(self.org_id, 5, "105", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "陈桂兰", "bed_id": bed_id}, "张院长")
        org.invite_family(self.org_id, rid, {"name": "陈强", "relation": "儿子"},
                          "invite1234", org.now_plus(7 * 86400), "张院长")
        got = auth.join_family("invite1234")
        self.assertIsNotNone(got)
        who = auth.principal(auth.resolve(got["sid"]))
        self.assertEqual(who["role"], "family")
        self.assertEqual(who["bed"], 5)
        self.assertEqual(who["residentId"], rid)
        self.assertIsNone(auth.join_family("invite1234"), "邀请码用过就作废")

    def test_elder_code_join_asks_for_profile_then_binds(self):
        bed_id = org.create_bed(self.org_id, 7, "107", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "王秀兰", "bed_id": bed_id}, "张院长")
        org.issue_elder_code(self.org_id, rid, "eb_auth123", org.now_plus(300), 2, "张院长")

        got = auth.join_family("eb_auth123")
        self.assertTrue(got and got.get("needsProfile"), "扫码先问身份，不直接发会话")
        self.assertNotIn("sid", got)
        self.assertEqual(got["bed"], 7)
        self.assertEqual(got["residentName"], "王秀兰")
        self.assertEqual(org.elder_code("eb_auth123")["uses"], 0, "只问身份不消耗绑定码")

        got = auth.join_family("eb_auth123", name="王芳", relation="女儿", phone="13800000000")
        self.assertIsNotNone(got)
        who = auth.principal(auth.resolve(got["sid"]))
        self.assertEqual(who["role"], "family")
        self.assertEqual(who["bed"], 7)
        self.assertEqual(who["residentId"], rid)
        self.assertEqual(who["title"], "女儿")
        self.assertEqual(who["name"], "王芳")

        got2 = auth.join_family("eb_auth123", name="王强", relation="儿子")
        self.assertIsNotNone(got2)
        who2 = auth.principal(auth.resolve(got2["sid"]))
        self.assertEqual(who2["bed"], 7)
        self.assertNotEqual(got["sid"], got2["sid"])

        self.assertIsNone(auth.join_family("eb_auth123", name="第三位"),
                          "次数用完的码不能再绑定")

    def test_expired_elder_code_is_rejected(self):
        bed_id = org.create_bed(self.org_id, 8, "108", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "刘秀英", "bed_id": bed_id}, "张院长")
        org.issue_elder_code(self.org_id, rid, "eb_expired", org.now_plus(-10), 5, "张院长")
        self.assertIsNone(auth.join_family("eb_expired"))
        self.assertIsNone(auth.join_family("eb_expired", name="王芳"))

    def test_revoked_family_loses_access(self):
        bed_id = org.create_bed(self.org_id, 6, "106", None, None, "张院长")
        rid = org.create_resident(self.org_id, {"name": "刘秀英", "bed_id": bed_id}, "张院长")
        link = org.invite_family(self.org_id, rid, {"name": "刘敏"}, "invite5678",
                                 org.now_plus(86400), "张院长")
        got = auth.join_family("invite5678")
        org.revoke_family(self.org_id, link, "张院长")
        self.assertIsNone(auth.principal(auth.resolve(got["sid"])))

    def test_two_sessions_have_different_csrf(self):
        a = auth.login("zhang", "jieban2026")
        b = auth.login("zhang", "jieban2026")
        self.assertNotEqual(a["csrf"], b["csrf"])


if __name__ == "__main__":
    unittest.main()
