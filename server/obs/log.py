"""
结构化日志。一行一条，默认 JSON 到 stderr。

为什么不用 print：
  - 出事时要能 grep「谁在第几秒做了什么、结果是 200 还是 500」
  - 日志里**不出现** URL query（token 以前就在那里面）

人类在看终端时（TTY）自动切成 `事件 字段=值` 的单行格式，演示时不刺眼；
重定向或容器里一律 JSON，方便采集。`JB_LOG=json|text|off` 可以强制。
"""
import json
import sys
import threading
import time
import uuid

import config

_LOCK = threading.Lock()
_MODE = config.LOG_MODE


def _json_mode():
    if _MODE == "json":
        return True
    if _MODE in ("text", "off"):
        return False
    return not sys.stderr.isatty()


def _write(level, event, fields):
    if _MODE == "off":
        return
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    with _LOCK:
        if _json_mode():
            row = {"ts": ts, "level": level, "event": event}
            row.update(fields)
            sys.stderr.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        else:
            parts = ["%s=%s" % (k, v) for k, v in fields.items()]
            sys.stderr.write("%s %-5s %s %s\n" % (ts, level, event, "  ".join(parts)))
        sys.stderr.flush()


def info(event, **fields):
    _write("info", event, fields)


def warn(event, **fields):
    _write("warn", event, fields)


def error(event, **fields):
    _write("error", event, fields)


def request_id():
    """短 id。日志里前后一串能对上就够，不需要 UUID 全量。"""
    return uuid.uuid4().hex[:12]
