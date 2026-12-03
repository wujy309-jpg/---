"""
语音转写。**不用浏览器内置 ASR**——那个走 Google，在中国大陆连不上，
`spike/asr-test.html` 跑不通大概率就是这个原因。

两条后端：

    local   whisper.cpp，离线。录音压根不出这台机器。
            这正好是产品里那句「语音不出院」的落地方式，也是最抗现场风险的。
    openai  任意 OpenAI 兼容的 /audio/transcriptions（云服务）

都没配就返回 None，前端提示「语音未配置」，键盘照常能用——演示不能因为没配 ASR 就卡住。

环境变量：
    ASR_PROVIDER   auto | local | openai | off   默认 auto
    WHISPER_BIN    whisper-cli 可执行文件        默认 whisper-cli
    WHISPER_MODEL  ggml 模型路径                 默认 models/ggml-small.bin
    WHISPER_FW_DIR faster-whisper 模型目录（离线备选，纯 Python，不需要 brew）
    ASR_BASE_URL / ASR_API_KEY / ASR_MODEL       openai 后端用
"""
import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import sys
import urllib.request
import uuid

import config
from obs import log

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# faster-whisper 装在本目录的 vendor/ 里（不需要 sudo、不污染系统 Python）
VENDOR = os.path.join(ROOT, "vendor")
if os.path.isdir(VENDOR) and VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

PROVIDER = config.ASR_PROVIDER
WHISPER_BIN = config.WHISPER_BIN
WHISPER_MODEL = config.WHISPER_MODEL
ASR_BASE = config.ASR_BASE
ASR_KEY = config.ASR_KEY
ASR_MODEL = config.ASR_MODEL
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FW_DIR = config.WHISPER_FW_DIR
_FW_FORCED = config.WHISPER_FW_DIR_RAW
_fw_cache = {"model": None}

MAX_SECONDS = 60


def _cpp_ready():
    return bool(shutil.which(WHISPER_BIN) and os.path.isfile(WHISPER_MODEL))


MIN_MODEL_BYTES = 20 * 1024 * 1024   # 半个模型比没有模型更糟：会让 /api/health 撒谎


def _fw_dir():
    """自动挑模型：谁最完整、最大，就用谁。

    所以 ./setup-voice.sh medium 装完之后不用改任何配置，它自己会切过去。
    正在下载的目录里有 .part，直接跳过——半个模型比没有模型更糟。
    """
    # 显式指定就强制用它（方便做 A/B 对比，也方便临时换模型）
    forced = _FW_FORCED
    if forced and os.path.isdir(forced) and not any(f.endswith(".part") for f in os.listdir(forced)):
        return forced

    cands = []
    env = forced
    if env:
        cands.append(env)
    cands.append(os.path.join(ROOT, "models", "fw"))
    md = os.path.join(ROOT, "models")
    if os.path.isdir(md):
        for d in sorted(os.listdir(md)):
            if d.startswith("fw"):
                cands.append(os.path.join(md, d))

    best, best_size = None, 0
    for d in cands:
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        if any(f.endswith(".part") for f in entries):
            continue
        bins = [os.path.join(d, f) for f in entries if f.endswith(".bin")]
        if not bins:
            continue
        size = max(os.path.getsize(b) for b in bins)
        if size < MIN_MODEL_BYTES:
            continue
        if size > best_size:
            best, best_size = d, size
    return best


def _fw_ready():
    d = _fw_dir()
    if not d:
        return False
    try:
        if max(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d) if f.endswith(".bin")) < MIN_MODEL_BYTES:
            return False
    except ValueError:
        return False
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def _local_ready():
    return _cpp_ready() or _fw_ready()


def backend():
    """返回实际会用的后端名，没有就 None。"""
    if PROVIDER == "off":
        return None
    if PROVIDER == "openai":
        return "openai" if (ASR_BASE and ASR_KEY) else None
    if PROVIDER == "local":
        return "local" if _local_ready() else None
    if _local_ready():
        return "local"
    if ASR_BASE and ASR_KEY:
        return "openai"
    return None


def describe():
    b = backend()
    return {
        "provider": b,
        "ready": bool(b),
        "hint": (None if b else
                 "未配置语音。设置 WHISPER_MODEL 指向 ggml 模型（离线），"
                 "或 ASR_BASE_URL + ASR_API_KEY（云服务）。"),
        "model": ((os.path.basename(WHISPER_MODEL) if _cpp_ready() else ("faster-whisper/" + os.path.basename(_fw_dir() or "?")))
                  if b == "local" else (ASR_MODEL if b == "openai" else None)),
    }


# ───────────────────────── local: whisper.cpp ─────────────────────────
def _to_wav(src_bytes, suffix):
    """whisper.cpp 只吃 16k 单声道 PCM。浏览器录的是 webm/ogg，先用 ffmpeg 转。"""
    tmp_in = os.path.join(tempfile.gettempdir(), "jb_%s%s" % (uuid.uuid4().hex, suffix or ".webm"))
    tmp_out = tmp_in + ".wav"
    with open(tmp_in, "wb") as fh:
        fh.write(src_bytes)
    try:
        subprocess.run([FFMPEG, "-y", "-i", tmp_in, "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", tmp_out],
                       capture_output=True, timeout=40, check=True)
        with open(tmp_out, "rb") as fh:
            return fh.read()
    finally:
        for p in (tmp_in, tmp_out):
            try:
                os.remove(p)
            except OSError:
                pass


def _faster(src_bytes, suffix):
    """纯 Python 的离线后备。比 whisper.cpp 慢，但不需要 brew / 不需要编译。"""
    from faster_whisper import WhisperModel
    wav = _to_wav(src_bytes, suffix)
    tmp = os.path.join(tempfile.gettempdir(), "jb_%s.wav" % uuid.uuid4().hex)
    with open(tmp, "wb") as fh:
        fh.write(wav)
    try:
        if _fw_cache["model"] is None:
            _fw_cache["model"] = WhisperModel(_fw_dir(), device="cpu", compute_type="int8")
        # 交接班是封闭词表：床位号 + 九防 + 常用护理动作。把词表作为 initial_prompt
        # 喂给模型，比让它从通用中文里猜「痰偏黄」「每两小时」准得多。
        # 注意：这里给的是领域词，不是把某句话写进去——不能拿提示词去「对答案」。
        segments, _info = _fw_cache["model"].transcribe(
            tmp, language="zh", beam_size=5, vad_filter=True,
            condition_on_previous_text=False, temperature=0,
            initial_prompt=(
                "养老院早班交接班。三床、四床、五床、六床、七床、八床。"
                "护理员说：咳嗽、痰偏黄、痰黏、每两小时看一次、翻身、拍背、"
                "坠床、噎食、误吸、血压、血糖、吃药、叫护士。"))
        return "".join(seg.text for seg in segments).strip()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _local(src_bytes, suffix):
    if not _cpp_ready() and _fw_ready():
        return _faster(src_bytes, suffix)
    wav = _to_wav(src_bytes, suffix)
    tmp = os.path.join(tempfile.gettempdir(), "jb_%s.wav" % uuid.uuid4().hex)
    with open(tmp, "wb") as fh:
        fh.write(wav)
    try:
        out = subprocess.run(
            [WHISPER_BIN, "-m", WHISPER_MODEL, "-f", tmp, "-l", "zh",
             "-nt", "-np", "--no-prints"],
            capture_output=True, timeout=120)
        text = out.stdout.decode("utf-8", "ignore")
        if not text.strip():
            text = out.stderr.decode("utf-8", "ignore")
        return " ".join(text.split())
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ──────────────────────── openai: /audio/transcriptions ────────────────────────
def _openai(src_bytes, suffix, ctype):
    boundary = "----jb%s" % uuid.uuid4().hex
    parts = []
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n%s\r\n"
                  % (boundary, ASR_MODEL)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nzh\r\n"
                  % boundary).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a%s\"\r\n"
                  "Content-Type: %s\r\n\r\n" % (boundary, suffix or ".webm", ctype)).encode())
    parts.append(src_bytes)
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    body = b"".join(parts)
    req = urllib.request.Request(
        ASR_BASE + "/audio/transcriptions", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                 "Authorization": "Bearer " + ASR_KEY})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("text") or "").strip()
    except urllib.error.HTTPError as exc:
        raise RuntimeError("ASR HTTP %s: %s" % (exc.code, exc.read()[:160].decode("utf-8", "ignore")))
    except Exception as exc:
        raise RuntimeError(str(exc)[:160])


def transcribe(src_bytes, content_type="", filename=""):
    b = backend()
    if not b:
        raise RuntimeError("语音未配置")
    suffix = os.path.splitext(filename or "")[1] or (
        ".webm" if "webm" in content_type else (".wav" if "wav" in content_type else ".webm"))
    text = _local(src_bytes, suffix) if b == "local" else _openai(src_bytes, suffix, content_type or "audio/webm")
    return {"text": text, "provider": b}
