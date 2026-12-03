"""
会话层测试。

守三件事：
  1. 只有有效的设备凭证能换到会话
  2. 会话会过期、能注销，过期后一律不认
  3. 接口不再接受 URL 上的凭证（这条在 e2e 里验，这里验会话本身）
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import session  # noqa: E402
from domain import memory  # noqa: E402


class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        memory.DB_PATH = cls.tmp.name
        memory.init()
        session.init()

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls.tmp.name)
        except OSError:
            pass

    def test_issue_resolve_roundtrip(self):
        sid, expires_at = session.issue("nurse-li")
        self.assertTrue(sid)
        self.assertNotIn("nurse-li", sid, "会话 id 不能是可猜的凭证")
        self.assertEqual(session.resolve(sid), "nurse-li")
        self.assertTrue(expires_at)

    def test_unknown_device_token_is_refused(self):
        with self.assertRaises(ValueError):
            session.issue("nurse-li-2")
        self.assertIsNone(session.resolve("whatever"))

    def test_expired_session_is_not_accepted(self):
        sid, _ = session.issue("nurse-li", ttl_seconds=1)
        # 直接把过期时间改到过去，不 sleep
        conn = memory.connect()
        conn.execute("UPDATE device_sessions SET expires_at=? WHERE sid=?",
                     ("2000-01-01T00:00:00+00:00", sid))
        conn.commit()
        conn.close()
        self.assertIsNone(session.resolve(sid))

    def test_revoke(self):
        sid, _ = session.issue("boss")
        session.revoke(sid)
        self.assertIsNone(session.resolve(sid))

    def test_sessions_are_per_device_not_per_role(self):
        a, _ = session.issue("nurse-li")
        b, _ = session.issue("relief-zhou")
        self.assertNotEqual(a, b)
        self.assertEqual(session.resolve(a), "nurse-li")
        self.assertEqual(session.resolve(b), "relief-zhou")


if __name__ == "__main__":
    unittest.main()
