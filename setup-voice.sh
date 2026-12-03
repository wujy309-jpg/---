#!/usr/bin/env bash
# 一次性把本地语音装好。可以在任何目录下调用：它会自己 cd 到项目根。
#   ./setup-voice.sh          默认装 base（约 145MB，最快跑通）
#   ./setup-voice.sh small    装 small（约 484MB，中文明显更好，推荐演示用）
set -u
cd "$(dirname "$0")" || exit 1

SIZE="${1:-base}"
case "$SIZE" in
  tiny|base|small|medium) ;;
  *) echo "用法：./setup-voice.sh [tiny|base|small|medium]"; exit 1 ;;
esac

echo "项目目录：$(pwd)"
echo "模型：faster-whisper-$SIZE"
echo

# ── 1. 依赖 ───────────────────────────────────────────────
if PYTHONPATH=./vendor python3 -c "import faster_whisper" >/dev/null 2>&1; then
  echo "[1/2] 依赖已就绪（vendor/）"
else
  echo "[1/2] 安装 faster-whisper 到 vendor/ ……"
  python3 -m pip install --target ./vendor -q \
    -i https://pypi.tuna.tsinghua.edu.cn/simple faster-whisper || {
      echo "安装失败。检查网络，或换源重试。"; exit 1; }
fi

# ── 2. 模型（断点续传） ────────────────────────────────────
DIR="models/fw-$SIZE"
mkdir -p "$DIR"
BASE="https://hf-mirror.com/Systran/faster-whisper-$SIZE/resolve/main"

echo "[2/2] 下载模型到 $DIR ……"
for f in config.json tokenizer.json vocabulary.txt; do
  [ -s "$DIR/$f" ] || curl -sL -m 180 -o "$DIR/$f" "$BASE/$f"
done

WANT=$(curl -sIL "$BASE/model.bin" 2>/dev/null | tr -d '\r' | awk 'tolower($1)=="content-length:"{v=$2} END{print v+0}')
[ "$WANT" -gt 0 ] 2>/dev/null || WANT=0
echo "      目标 ${WANT:-未知} 字节；断了会自动续，最多试 200 次"

PART="$DIR/model.bin.part"
for i in $(seq 1 200); do
  curl -sL --max-time 40 -C - -o "$PART" "$BASE/model.bin" 2>/dev/null
  GOT=$(stat -f%z "$PART" 2>/dev/null || stat -c%s "$PART" 2>/dev/null || echo 0)
  if [ "$WANT" -gt 0 ] && [ "$GOT" -ge "$WANT" ]; then
    mv "$PART" "$DIR/model.bin"
    echo "      ✓ 完成：$GOT 字节（$i 次续传）"
    break
  fi
  if [ $((i % 5)) -eq 0 ]; then echo "      … 第 $i 次，已下 $GOT / ${WANT:-?}"; fi
  sleep 1
done

GOT=$(stat -f%z "$DIR/model.bin" 2>/dev/null || echo 0)
if [ "$WANT" -gt 0 ] && [ "$GOT" -lt "$WANT" ]; then
  echo
  echo "⚠ 没下完（$GOT / $WANT）。直接再跑一次本脚本，会从断点继续。"
  exit 2
fi

echo
echo "装好了。启动后看这一行确认："
echo "  curl -s http://127.0.0.1:8430/api/health"
echo "  应该出现  \"asr\": {\"provider\": \"local\", \"ready\": true, \"model\": \"faster-whisper/fw-$SIZE\"}"
echo
echo "然后：./start.sh"
