"""
环境变量与密钥的唯一入口。

规则只有一条：**除了这个文件，server/ 下任何模块都不许读 `os.environ`。**
`tests/test_architecture.py::test_env_is_read_only_in_config` 盯着它。

和上一版的区别：
  - 没有演示时钟（JB_CLOCK / JB_DAY）：时间是真实的，测试要控制时间就注入时钟，
    不是让线上进程靠一个环境变量假装几点了。
  - 没有设备凭证表（JB_TOKENS / CONSOLE_TOKEN）：身份来自机构的账号与绑定，
    不是一张写死的 token 表。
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


def bool_env(name, default=False):
    raw = env(name).strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _first(*names):
    for name in names:
        value = env(name)
        if value:
            return value
    return ""


# ── 服务 ──
# 默认只监听本机；机构内网部署时由部署方显式设成 0.0.0.0，并且必须挂在 TLS 后面。
HOST = env("HOST", "127.0.0.1")
PORT = int_env("PORT", 8430)
LOG_MODE = env("JB_LOG").strip().lower()      # json | text | off，留空 = 按是否 TTY 决定
# 局域网联调才用：手机浏览器只在安全上下文（https 或 localhost）里给麦克风。
# 两个都填才生效；证书由 server/devcert.py 生成，装到手机上信任一次即可。
# 正式部署应当由 nginx/caddy 终止 TLS，这两项留空。
TLS_CERT = env("TLS_CERT")
TLS_KEY = env("TLS_KEY")

# ── 会话与 Cookie ──
# 员工登录 8 小时；床边 kiosk 一年（设备是资产，不是一次登录）；家属 30 天。
SESSION_TTL = int_env("SESSION_TTL", 8 * 3600)
KIOSK_TTL = int_env("KIOSK_TTL", 365 * 24 * 3600)
FAMILY_TTL = int_env("FAMILY_TTL", 30 * 24 * 3600)
COOKIE_NAME = env("COOKIE_NAME", "jb_session")
# 生产必须开。挂在 HTTPS 后面的部署设 COOKIE_SECURE=1。
COOKIE_SECURE = bool_env("COOKIE_SECURE", False)

# 首次初始化口令。留空时只允许从本机（127.0.0.1）初始化；
# 内网部署想从另一台机器初始化，就设一个别人猜不到的值。
SETUP_CODE = env("SETUP_CODE")
# 容器/内网部署时，初始化请求来自另一台机器。显式允许，或者先设 SETUP_CODE。
SETUP_ALLOW_REMOTE = bool_env("SETUP_ALLOW_REMOTE", False)

# 开发/演示模式：登录页显示「演示账号」一键登录，数据由 scripts/seed_demo.py 生成。
# 正式部署保持 0；打开它等于把账号密码放在公开接口上。
DEMO_MODE = bool_env("DEMO_MODE", False)

# ── 存储 ──
JB_DB = env("JB_DB")                       # 留空 = <repo>/data/memory.db

# ── 模型（唯一客户端：domain/llm.py）──
LLM_BASE = (env("LLM_BASE_URL", "https://api.deepseek.com/v1")).rstrip("/")
LLM_KEY = _first("DEEPSEEK_API_KEY", "OPENAI_API_KEY")
LLM_MODEL = env("LLM_MODEL", "deepseek-chat")
LLM_TIMEOUT = int_env("LLM_TIMEOUT", 30)

# 看图是另一件事，另配一个模型。别为了识图把交班抽取的主力模型换掉：
# 那个跑得好好的，而能收图的模型未必擅长 function calling。
# 留空 = 没有视觉能力：拍照入口退化成手选/手填，不是报错。
LLM_VISION_BASE = (env("LLM_VISION_BASE_URL") or LLM_BASE).rstrip("/")
LLM_VISION_KEY = _first("LLM_VISION_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
LLM_VISION_MODEL = env("LLM_VISION_MODEL")
LLM_VISION_TIMEOUT = int_env("LLM_VISION_TIMEOUT", 60)

# 一餐一张图。前端会压到 1280 / JPEG 82（一般 150–250 KB），
# 4MB 是给「没压过的大图」留的余量，也是这个接口的硬上限。
MEAL_MAX_BYTES = int_env("MEAL_MAX_BYTES", 4 * 1024 * 1024)

# ── 通知通道（outbox.py）──
# console = 只记录、不发送（内网与联调用）；webhook = 交给短信/服务号中转。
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
        "db": JB_DB or os.path.join(ROOT, "data", "memory.db"),
        "cookieSecure": COOKIE_SECURE,
        "tls": bool(TLS_CERT and TLS_KEY),
        "sessionTtl": SESSION_TTL,
    }
