"""
家属通知的投递层：发件箱 + 可插拔通道。

分两层，是因为它们失败的方式完全不同：

  状态机（state.notify）只回答「该通知谁、说什么」，落一条 outbox 记录就返回。
  发送在这里异步做——短信网关慢、会超时、会欠费，不能让一次交班等它。

通道是一个接口。默认 `console`（名字沿用：只记录、不出去），`webhook` 是通用出口：
短信服务商、微信服务号、企业微信机器人，都能用一个二十行的中转接上，
服务端不用为每家厂商改代码。

    OUTBOX_CHANNEL=webhook
    OUTBOX_WEBHOOK=https://your-gateway.example/send
    OUTBOX_WEBHOOK_TOKEN=...

发件箱在院长端「审计」页下半部分能看到每一条：收件人、渠道、状态、失败原因、重试次数；
失败可以点重发。
"""
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import config
from obs import log
from domain import state


class Channel(object):
    name = "base"

    def send(self, item):
        raise NotImplementedError


class ConsoleChannel(Channel):
    """只留在发件箱里，不出去。演示、内网、以及「先看清发了什么」时用。"""

    name = "console"

    def send(self, item):
        return True, None


class WebhookChannel(Channel):
    """把通知 POST 给一个中转地址，由它转成短信/服务号消息。"""

    name = "webhook"

    def __init__(self, url, token=""):
        self.url = url
        self.token = token or ""

    def send(self, item):
        payload = {
            "to": item.get("to"),
            "title": item.get("title"),
            "body": item.get("body"),
            "kind": item.get("kind"),
            "bed": item.get("bed"),
            "id": item.get("id"),
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                if 200 <= resp.status < 300:
                    return True, None
                return False, "HTTP %s" % resp.status
        except urllib.error.HTTPError as exc:
            return False, "HTTP %s: %s" % (exc.code, exc.read()[:120].decode("utf-8", "ignore"))
        except Exception as exc:  # 网络、DNS、超时
            return False, str(exc)[:160]


def channel_from_config():
    if config.OUTBOX_CHANNEL == "webhook":
        if config.OUTBOX_WEBHOOK:
            return WebhookChannel(config.OUTBOX_WEBHOOK, config.OUTBOX_WEBHOOK_TOKEN)
        log.warn("outbox.webhook_missing", note="OUTBOX_CHANNEL=webhook 但没给 OUTBOX_WEBHOOK，退回 console")
    elif config.OUTBOX_CHANNEL != "console":
        log.warn("outbox.unknown_channel", channel=config.OUTBOX_CHANNEL, note="退回 console")
    return ConsoleChannel()


_STOP = threading.Event()
_THREAD = None
_CHANNEL = None


def start():
    """起投递线程。只在服务入口调用一次；测试里直接调 process_once()。"""
    global _THREAD, _CHANNEL
    if _THREAD is not None:
        return
    _CHANNEL = channel_from_config()
    log.info("outbox.start", channel=_CHANNEL.name, retries=config.OUTBOX_RETRIES)
    _THREAD = threading.Thread(target=_loop, name="outbox", daemon=True)
    _THREAD.start()


def stop():
    _STOP.set()


def _take_next():
    with state.LOCK:
        for item in state.STATE.get("outbox") or []:
            if item.get("status") == "queued" and int(item.get("attempts") or 0) < config.OUTBOX_RETRIES:
                return dict(item)
    return None


def process_once(channel=None):
    """取一条待发的发出去。返回投递后的记录；没有待发返回 None。"""
    ch = channel or _CHANNEL or channel_from_config()
    item = _take_next()
    if item is None:
        return None
    try:
        ok, error = ch.send(item)
    except Exception as exc:  # 通道自己炸了也不能把线程带走
        ok, error = False, str(exc)[:160]

    with state.LOCK:
        row = None
        for candidate in state.STATE.get("outbox") or []:
            if candidate.get("id") == item.get("id"):
                row = candidate
                break
        if row is None:
            return None
        row["attempts"] = int(row.get("attempts") or 0) + 1
        row["channel"] = ch.name
        if ok:
            row["status"] = "sent"
            row["error"] = None
            row["sentAt"] = state.stamp_iso()
            row["sentLabel"] = state.stamp()
        else:
            row["error"] = error
            if row["attempts"] >= config.OUTBOX_RETRIES:
                row["status"] = "failed"
            else:
                row["status"] = "queued"
        result = dict(row)
    state.bump_rev()
    return result


def _loop():
    backoff = 1.0
    while not _STOP.is_set():
        try:
            row = process_once()
        except Exception as exc:
            log.error("outbox.worker", error=str(exc)[:160])
            row = None
        if row is None:
            _STOP.wait(0.6)
            backoff = 1.0
            continue
        if row.get("status") == "sent":
            log.info("outbox.sent", id=row.get("id"), to=row.get("to"), channel=row.get("channel"))
            _STOP.wait(0.1)
        else:
            log.warn("outbox.retry", id=row.get("id"), attempts=row.get("attempts"),
                     error=row.get("error"))
            _STOP.wait(backoff)
            backoff = min(backoff * 2, 30.0)


def retry(item_id):
    """院长端点「重发」：把一条失败/已发送的记录重新排队。"""
    with state.LOCK:
        for row in state.STATE.get("outbox") or []:
            if row.get("id") == item_id:
                row["status"] = "queued"
                row["attempts"] = 0
                row["error"] = None
                break
        else:
            raise ValueError("没有这条投递记录")
    state.bump_rev()


def describe():
    rows = state.STATE.get("outbox") or []
    target = ""
    if config.OUTBOX_CHANNEL == "webhook" and config.OUTBOX_WEBHOOK:
        # 只显示主机名：院长端要能核对「挂的是哪个中转」，但别把带令牌的完整地址摊在页面上
        try:
            target = urllib.parse.urlparse(config.OUTBOX_WEBHOOK).netloc
        except Exception:
            target = ""
    return {
        "channel": (_CHANNEL.name if _CHANNEL else config.OUTBOX_CHANNEL),
        "target": target,
        "queued": sum(1 for r in rows if r.get("status") == "queued"),
        "sent": sum(1 for r in rows if r.get("status") == "sent"),
        "failed": sum(1 for r in rows if r.get("status") == "failed"),
    }
