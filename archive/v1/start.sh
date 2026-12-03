#!/usr/bin/env bash
# 一键启动。零依赖：只用系统自带的 python3，不需要 pip install。
set -e
cd "$(dirname "$0")"
PORT="${PORT:-8420}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "找不到 python3。装一个，或者改用 python start.py"; exit 1
fi

echo "接班 v1 → http://127.0.0.1:${PORT}"
echo "（Ctrl-C 停止）"
echo

python3 server/app.py &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' INT TERM EXIT

# 等端口起来再开浏览器，避免白屏
for _ in $(seq 1 40); do
  if curl -s "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then break; fi
  sleep 0.15
done

if command -v open >/dev/null 2>&1; then open "http://127.0.0.1:${PORT}"      # macOS
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:${PORT}"; fi

wait $SERVER_PID
