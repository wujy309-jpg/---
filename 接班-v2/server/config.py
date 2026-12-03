"""
环境变量与密钥的唯一入口。

规则只有一条：**除了这个文件，server/ 下任何模块都不许读 `os.environ`。**
`tests/test_architecture.py::test_env_is_read_only_in_config` 盯着它。

理由不是洁癖，是可运维性：
  - 轮换一个 key 只用改一处
  - 想知道这个进程到底依赖哪些外部变量，看这一个文件就是全部
  - 「有没有配 key」这件事只有一个答案，不会两个模块说法不一致

所有变量都有默认值，缺省时服务照常启动，只是相应能力关闭。
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def env(name, default=""):
    """取环境变量。空字符串视同未设置——这样 `.env` 里留空不会变成空值。"""
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value


def int_env(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def _first(*names):
    for name in names:
        value = env(name)
        if value:
            return value
    return ""


# ── 服务 ──
# 默认只监听本机：这是给现场演示用的，不该顺手暴露到局域网。
# 容器里由 Dockerfile 设成 0.0.0.0。
HOST = env("HOST", "127.0.0.1")
PORT = int_env("PORT", 8430)
LOG_MODE = env("JB_LOG").strip().lower()      # json | text | off，留空 = 按是否 TTY 决定
# 演示控制台的口令。它能看到全部真相源，所以必须和产品身份分开。
CONSOLE_TOKEN = env("CONSOLE_TOKEN", "console")

# 设备会话有效期（秒）。到期要重新用设备凭证换一次。
SESSION_TTL = int_env("SESSION_TTL", 12 * 3600)

# 生产里设备凭证由机构签发；这里允许整体替换默认的那几个演示凭证。
# 格式与 server/roles.py 的 DEFAULT_TOKENS 一致：{"token": {"role","name","title","app"}}
DEVICE_TOKENS = env("JB_TOKENS")

# ── 存储 ──
JB_DB = env("JB_DB")                       # 留空 = <repo>/data/memory.db
JB_DAY = env("JB_DAY")                     # 固定演示日期 YYYY-MM-DD
JB_CLOCK = env("JB_CLOCK")                 # 固定演示时刻 HH:MM 或完整 ISO；留空 = 用真实时间

# ── 模型（唯一客户端：domain/llm.py）──
LLM_BASE = (env("LLM_BASE_URL", "https://api.deepseek.com/v1")).rstrip("/")
LLM_KEY = _first("DEEPSEEK_API_KEY", "OPENAI_API_KEY")
LLM_MODEL = env("LLM_MODEL", "deepseek-chat")
LLM_TIMEOUT = int_env("LLM_TIMEOUT", 30)

# ── 通知通道（outbox.py）──
# console = 只记录、不发送（默认，演示与内网用）
# webhook = 把通知 POST 给一个中转地址，短信/服务号网关由那 20 行代码转接
OUTBOX_CHANNEL = env("OUTBOX_CHANNEL", "console").strip().lower()
OUTBOX_WEBHOOK = env("OUTBOX_WEBHOOK")
OUTBOX_WEBHOOK_TOKEN = env("OUTBOX_WEBHOOK_TOKEN")
OUTBOX_RETRIES = int_env("OUTBOX_RETRIES", 3)

# ── 语音（domain/asr.py）──
ASR_PROVIDER = env("ASR_PROVIDER", "auto").lower()   # auto | local | openai | off
ASR_BASE = (env("ASR_BASE_URL")).rstrip("/")
ASR_KEY = _first("ASR_API_KEY", "OPENAI_API_KEY")
ASR_MODEL = env("ASR_MODEL", "whisper-1")
WHISPER_BIN = env("WHISPER_BIN", "whisper-cli")
WHISPER_MODEL = env("WHISPER_MODEL") or os.path.join(ROOT, "models", "ggml-small.bin")
WHISPER_FW_DIR_RAW = env("WHISPER_FW_DIR")          # 显式指定时强制用它
WHISPER_FW_DIR = WHISPER_FW_DIR_RAW or os.path.join(ROOT, "models", "fw")


def describe():
    """启动日志用：说清楚哪些能力开着、哪些没配，不要猜。"""
    return {
        "llm": bool(LLM_KEY),
        "llmModel": LLM_MODEL if LLM_KEY else None,
        "asrProvider": ASR_PROVIDER,
        "asrKey": bool(ASR_KEY),
        "clock": "fixed:" + (JB_CLOCK or JB_DAY) if (JB_CLOCK or JB_DAY) else "real",
        "db": JB_DB or os.path.join(ROOT, "data", "memory.db"),
    }
