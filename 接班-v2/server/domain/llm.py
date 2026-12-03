"""
OpenAI 兼容的最小客户端。只用标准库，支持 function calling。

配置全部走环境变量，**不落任何源码文件**：
    DEEPSEEK_API_KEY   必填（或 OPENAI_API_KEY）
    LLM_BASE_URL       默认 https://api.deepseek.com/v1
    LLM_MODEL          默认 deepseek-chat
"""
import json
import os
import urllib.error
import urllib.request

BASE = (os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com/v1").rstrip("/")
KEY = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
MODEL = os.environ.get("LLM_MODEL", "deepseek-chat")


class LLMError(RuntimeError):
    pass


def available():
    return bool(BASE and KEY)


def chat(messages, tools=None, tool_choice=None, temperature=0.1, timeout=30):
    """返回 {"content": str|None, "tool_calls": [{"id","name","args"}]}"""
    if not available():
        raise LLMError("no key")
    body = {"model": MODEL, "messages": messages, "temperature": temperature}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    req = urllib.request.Request(
        BASE + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LLMError("HTTP %s: %s" % (exc.code, exc.read()[:200].decode("utf-8", "ignore")))
    except Exception as exc:
        raise LLMError(str(exc)[:200])

    msg = payload["choices"][0]["message"]
    calls = []
    for c in (msg.get("tool_calls") or []):
        try:
            args = json.loads(c["function"].get("arguments") or "{}")
        except Exception:
            args = {}
        calls.append({"id": c.get("id"), "name": c["function"]["name"], "args": args})
    return {"content": msg.get("content"), "tool_calls": calls, "raw": msg}
