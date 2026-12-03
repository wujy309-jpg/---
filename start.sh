#!/usr/bin/env bash
# 一键启动。零依赖，只要系统自带的 python3。
set -e
cd "$(dirname "$0")"
PORT="${PORT:-8430}"

python3 server/app.py &
PID=$!
trap 'kill $PID 2>/dev/null || true' INT TERM EXIT

for _ in $(seq 1 40); do
  curl -s "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1 && break
  sleep 0.15
done

echo
echo "打开：http://127.0.0.1:${PORT}/   （首次启动会先建机构）"
command -v open >/dev/null 2>&1 && open "http://127.0.0.1:${PORT}/"

wait $PID
