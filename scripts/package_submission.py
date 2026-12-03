#!/usr/bin/env python3
"""
打预赛提交包。默认只带代码 + 文档（约 1MB）；--with-voice 追加离线语音。

    python3 scripts/package_submission.py
    python3 scripts/package_submission.py --with-voice
    python3 scripts/package_submission.py --prefix "XX大学-队伍名-接班"

产物：
    dist/<prefix>-作品包.zip           代码 + 文档 + 运行说明
    dist/<prefix>-作品包-含语音.zip     追加 vendor/ 与 models/fw-base（约 350MB）

赛道二限制：总量 ≤500MB、单文件 ≤200MB。含语音包用 fw-base，
不要带 fw-small（484MB，会超限）。
"""
import argparse
import os
import shutil
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 代码与文档：提交包的主体
INCLUDE = [
    "server", "web", "scripts", "tests", "android",
    "start.sh", "start-demo.sh", "setup-voice.sh", "Makefile",
    "README.md", "CHANGELOG.md", "Dockerfile", ".dockerignore", ".gitignore",
    "docs/提交材料", "docs/调研-养老院痛点.md", "docs/调研-媒体报道与一手见闻.md",
    "docs/改造说明-单项目与真实身份.md", "docs/验收脚本-接班.md",
    "docs/赛道二-AI暖伴-备赛总览.md",
]

# 不进入提交包
EXCLUDE_DIRS = {".git", "__pycache__", "dist", "archive", "data", "vendor", "models",
                "docs/官方文档", ".github", ".android", ".docker-tmp"}
EXCLUDE_FILES = {".DS_Store"}

VOICE = ["vendor", "models/fw-base"]

RUNBOOK = """# 接班 · 作品包运行说明

## 1. 最快路径（演示模式）

```bash
cd <解压后的目录>
chmod +x start-demo.sh
./start-demo.sh
```

打开 http://127.0.0.1:8430/ ，登录页会出现「演示账号」：
院长 / 护理员 / 替班，点一下直接进入。

第一次启动会自动生成演示数据：虚构机构「金水阳光护理院」、3–8 床、6 位老人。

## 2. 完整体验（含家属与床边）

1. 院长端 →「家属与设备」→ 3 床「生成邀请」→ 复制链接，用无痕窗口打开；
2. 同页 3 床「生成配对码」→ 无痕窗口打开 `/login` →「床边平板」输入 6 位码；
3. 按 `docs/提交材料/02-模拟验收脚本-评委版.md` 演一遍。

## 3. 语音

- 包里带 `vendor/` + `models/fw-base` 时，启动后 `/api/health` 的 `asr.ready` 为 true。
- 想要更好的中文识别：在能联网的机器上跑 `./setup-voice.sh small`，
  它会装到 `models/fw-small`，启动时自动选用最大的完整模型。
- 没有模型也能跑：界面提示「语音没配，可以用键盘输入」，其余功能不受影响。

## 4. 大模型（可选）

不配也能跑（规则兜底）。要接：

```bash
export DEEPSEEK_API_KEY=...
export LLM_BASE_URL=https://api.deepseek.com/v1
export LLM_MODEL=deepseek-chat
./start.sh
```

现场可用组委会提供的模型接口，改 `LLM_BASE_URL` / `LLM_MODEL` 即可。

## 5. 测试

```bash
make check       # 单元/架构 + 端到端 + JS 语法
```

## 6. 目录

- `server/`：HTTP、身份、机构名册、交接班状态机、规则层、智能体、语音
- `web/`：单页壳 + 四个角色视图（无构建步骤）
- `tests/` / `scripts/e2e.py`：测试与端到端
- `docs/提交材料/`：作品说明、评委脚本、AI 使用说明、真实性声明、5 分钟路演
- `start-demo.sh`：评委一键起
"""


def files_under(rel):
    base = os.path.join(ROOT, rel)
    if os.path.isfile(base):
        yield rel
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS and d != "__pycache__"]
        for name in filenames:
            if name in EXCLUDE_FILES or name.endswith(".pyc"):
                continue
            full = os.path.join(dirpath, name)
            yield os.path.relpath(full, ROOT)


def collect(with_voice):
    items = []
    for rel in INCLUDE:
        if not os.path.exists(os.path.join(ROOT, rel)):
            print("  ! 跳过不存在的路径：%s" % rel)
            continue
        items.extend(files_under(rel))
    if with_voice:
        for rel in VOICE:
            if not os.path.exists(os.path.join(ROOT, rel)):
                print("  ! 缺少 %s，无法打含语音包" % rel)
                sys.exit(2)
            items.extend(files_under(rel))
    # 去重、保持稳定顺序
    seen, out = set(), []
    for rel in items:
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", default="接班", help="文件名前缀：院校-队伍-作品")
    ap.add_argument("--with-voice", action="store_true", help="追加 vendor 与 models/fw-base")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    suffix = "-作品包-含语音" if args.with_voice else "-作品包"
    zip_path = os.path.join(args.out, args.prefix + suffix + ".zip")
    if os.path.exists(zip_path):
        os.remove(zip_path)

    print("收集文件……")
    items = collect(args.with_voice)
    print("  %d 个文件" % len(items))

    # 先把运行说明写成临时文件，再打进 zip
    runbook = os.path.join(args.out, "_运行说明.md")
    with open(runbook, "w", encoding="utf-8") as fh:
        fh.write(RUNBOOK)

    total = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in items:
            full = os.path.join(ROOT, rel)
            if not os.path.isfile(full):
                continue
            zf.write(full, rel)
            total += os.path.getsize(full)
        zf.write(runbook, "运行说明.md")
        zf.writestr("提交信息.txt",
                    "作品：接班 · 养老机构交接班记忆系统\n"
                    "赛道：赛道二 AI 暖伴\n"
                    "队伍：%s\n"
                    "打包时间：%s\n"
                    "含语音：%s\n" % (
                        args.prefix,
                        time.strftime("%Y-%m-%d %H:%M:%S"),
                        "是（vendor + fw-base）" if args.with_voice else "否（可用键盘，或自行 setup-voice）",
                    ))
    os.remove(runbook)

    size = os.path.getsize(zip_path)
    print("\n完成：%s" % zip_path)
    print("  原始合计：%.1f MB" % (total / 1024.0 / 1024.0))
    print("  zip 大小：%.1f MB" % (size / 1024.0 / 1024.0))
    if size > 500 * 1024 * 1024:
        print("  ⚠ 超过赛道 500MB 限额，请去掉 --with-voice 或删减文件")
        sys.exit(3)
    if args.with_voice:
        print("  提示：含语音包用 fw-base；演示笔记本建议另装 fw-small 提升识别。")
    print("  下一步：填 docs/提交材料/00-提交清单.md 的队伍信息，上传后点“最终确认”。")


if __name__ == "__main__":
    main()
