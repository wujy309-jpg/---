"""
发件箱与通道的测试。

守四件事：
  1. 通知落一条投递记录，但发送是异步的（状态机不等网关）
  2. 通道是可插拔的：成功、失败、重试都走同一套状态机
  3. webhook 通道真的会发出一条 JSON（用本地桩服务器验，不连外网）
  4. 失败到上限标 failed，人工重发能回到 queued
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import outbox  # noqa: E402
from domain import memory, state  # noqa: E402


class OkChannel(outbox.Channel):
    name = "test-ok"

    def send(self, item):
        return True, None


class FailChannel(outbox.Channel):
    name = "test-fail"

    def send(self, item):
        return False, "网关 502"


class StubHandler(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        StubHandler.received.append(json.loads(body.decode("utf-8")))
        if self.path == "/fail":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"boom")
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):
        return


class OutboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        memory.DB_PATH = cls.tmp.name
        memory.init()
        state.prepare = lambda text: None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        try:
            os.unlink(cls.tmp.name)
        except OSError:
            pass

    def setUp(self):
        state.reset()
        StubHandler.received = []

    def hand_over(self):
        for text in ("三床咳得厉害", "今晚每两小时看一次", "都正常"):
            state.apply("nurse", "李秀莲", "nurse.say", {"text": text})

    def test_notify_queues_without_sending(self):
        self.hand_over()
        rows = state.STATE["outbox"]
        self.assertTrue(rows)
        self.assertEqual(rows[0]["status"], "queued")
        self.assertEqual(rows[0]["to"], "女儿 138****6721")
        self.assertEqual(rows[0]["attempts"], 0)

    def test_console_channel_marks_sent(self):
        self.hand_over()
        row = outbox.process_once(OkChannel())
        self.assertEqual(row["status"], "sent")
        self.assertIsNotNone(row["sentAt"])
        self.assertEqual(state.STATE["outbox"][0]["status"], "sent")

    def test_failure_retries_then_fails(self):
        self.hand_over()
        first = outbox.process_once(FailChannel())
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["attempts"], 1)
        self.assertIn("502", first["error"])
        for _ in range(10):
            row = outbox.process_once(FailChannel())
            if row["status"] == "failed":
                break
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 3)

    def test_retry_requeues(self):
        self.hand_over()
        for _ in range(10):
            row = outbox.process_once(FailChannel())
            if row["status"] == "failed":
                break
        outbox.retry(row["id"])
        again = state.STATE["outbox"][0]
        self.assertEqual(again["status"], "queued")
        self.assertEqual(again["attempts"], 0)
        self.assertIsNone(again["error"])

    def test_webhook_channel_sends_json(self):
        channel = outbox.WebhookChannel("http://127.0.0.1:%d/send" % self.port, "t0ken")
        self.hand_over()
        row = outbox.process_once(channel)
        self.assertEqual(row["status"], "sent")
        self.assertEqual(len(StubHandler.received), 1)
        sent = StubHandler.received[0]
        self.assertEqual(sent["bed"], 3)
        self.assertIn("交接单", sent["title"])
        self.assertEqual(sent["to"], "女儿 138****6721")

    def test_webhook_failure_is_recorded(self):
        channel = outbox.WebhookChannel("http://127.0.0.1:%d/fail" % self.port)
        self.hand_over()
        row = outbox.process_once(channel)
        self.assertFalse(row["status"] == "sent")
        self.assertIn("500", row["error"])

    def test_describe_counts(self):
        self.hand_over()
        outbox.process_once(OkChannel())
        summary = outbox.describe()
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(summary["queued"], 0)
        self.assertEqual(summary["failed"], 0)


if __name__ == "__main__":
    unittest.main()
