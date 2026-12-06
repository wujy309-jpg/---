"""
OpenAI 兼容的最小客户端。只用标准库，支持 function calling。

配置全部来自 server/config.py（环境变量），**不落任何源码文件**：
    DEEPSEEK_API_KEY   必填（或 OPENAI_API_KEY）
    LLM_BASE_URL       默认 https://api.deepseek.com/v1
    LLM_MODEL          默认 deepseek-chat

看图另配一路，**不复用主力模型**：
    LLM_VISION_MODEL   能收图的模型；留空 = 没有视觉能力（拍照入口退化成手填）
    LLM_VISION_BASE_URL / LLM_VISION_API_KEY   不填就沿用上面那组的地址与 key

这是全项目**唯一**的模型客户端。规则层（engine.py）不持有网络能力。
"""
import json
import urllib.error
import urllib.request

import config

BASE = config.LLM_BASE
KEY = config.LLM_KEY
MODEL = config.LLM_MODEL
TIMEOUT = config.LLM_TIMEOUT

# 看图是另一路：另一个模型、可能另一个服务商。留空就是没有视觉能力。
VISION_BASE = config.LLM_VISION_BASE
VISION_KEY = config.LLM_VISION_KEY
VISION_MODEL = config.LLM_VISION_MODEL
VISION_TIMEOUT = config.LLM_VISION_TIMEOUT


class LLMError(RuntimeError):
    pass


def available():
    return bool(BASE and KEY)


def vision_available():
    """有没有一个「确认能收图」的模型。没有就别让人点拍照。"""
    return bool(VISION_BASE and VISION_KEY and VISION_MODEL)


def _post(base, key, body, timeout):
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LLMError("HTTP %s: %s" % (exc.code, exc.read()[:200].decode("utf-8", "ignore")))
    except Exception as exc:
        raise LLMError(str(exc)[:200])


def chat(messages, tools=None, tool_choice=None, temperature=0.1, timeout=None):
    """返回 {"content": str|None, "tool_calls": [{"id","name","args"}]}"""
    if not available():
        raise LLMError("no key")
    body = {"model": MODEL, "messages": messages, "temperature": temperature}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    payload = _post(BASE, KEY, body, timeout or TIMEOUT)

    msg = payload["choices"][0]["message"]
    calls = []
    for c in (msg.get("tool_calls") or []):
        try:
            args = json.loads(c["function"].get("arguments") or "{}")
        except Exception:
            args = {}
        calls.append({"id": c.get("id"), "name": c["function"]["name"], "args": args})
    return {"content": msg.get("content"), "tool_calls": calls, "raw": msg}


def vision_chat(messages, temperature=0.1, timeout=None):
    """看一张图，回一段话。messages 里可以带 image_url（data URI）。

    刻意**不加** response_format：不是所有 OpenAI 兼容端点都收这个参数，
    多传一个不支持的字段会被 400 掉。JSON 由提示词约束、解析端自己剥代码块。
    同理不加 thinking 之类的厂商私有字段。
    """
    if not vision_available():
        raise LLMError("no vision model")
    body = {"model": VISION_MODEL, "messages": messages, "temperature": temperature,
            "max_tokens": 1200, "stream": False}
    payload = _post(VISION_BASE, VISION_KEY, body, timeout or VISION_TIMEOUT)
    msg = payload["choices"][0]["message"]
    return {"content": msg.get("content") or "", "raw": msg}
