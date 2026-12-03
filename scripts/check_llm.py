#!/usr/bin/env python3
"""赛前 30 秒检查大模型接口通不通。

    DEEPSEEK_API_KEY=sk-... python3 scripts/check_llm.py
    LLM_BASE_URL=https://... LLM_MODEL=... python3 scripts/check_llm.py

只发一条最小请求，不碰业务状态。返回“收到”就说明 key / base_url / model 都对。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

from domain import llm  # noqa: E402


def main():
    if not llm.available():
        print("没有配置模型：")
        print("  export DEEPSEEK_API_KEY=...")
        print("  export LLM_BASE_URL=https://api.deepseek.com/v1   # 可选")
        print("  export LLM_MODEL=deepseek-chat                   # 可选")
        return 2
    print("base_url =", llm.BASE)
    print("model    =", llm.MODEL)
    try:
        got = llm.chat([{"role": "user", "content": "只回复两个字：收到"}], timeout=20)
    except Exception as exc:
        print("失败：", exc)
        print("检查 key 是否有效、base_url 是否带 /v1、模型名是否存在。")
        return 1
    text = (got.get("content") or "").strip()
    print("返回：", text or "(空)")
    if "收到" in text:
        print("OK：接口可用。")
        return 0
    print("接口通了，但返回不符合预期；演示前再看一眼模型名。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
