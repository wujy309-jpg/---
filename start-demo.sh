#!/usr/bin/env bash
# 一键起演示：没有数据就先造演示数据，然后以 DEMO_MODE 启动。
# 评委/验收人只需要跑这一个脚本。
set -e
cd "$(dirname "$0")"

if [ ! -f data/memory.db ]; then
  echo "第一次启动：生成演示数据……"
  python3 scripts/seed_demo.py
fi

echo
echo "演示模式启动：登录页会出现「演示账号」"
echo "  http://127.0.0.1:${PORT:-8430}/"
echo
DEMO_MODE=1 exec python3 server/app.py
