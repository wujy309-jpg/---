# 接班 v2

养老机构的交接班记忆系统。**四个角色，四个入口，一份记忆。**

它要解决的问题很具体：白班下班前说的那几句话，夜班一个人值班时找不回来。
所以它不做一个"更好的台账"，它做一件台账做不到的事——把口述变成可追溯的结构化记录，
让下一班在你不在的时候能问、能改、能被审计。

零第三方运行时依赖，只需要系统自带的 `python3`（3.9+）。

---

## 快速开始

```bash
cd "/path/to/接班-v2"
./start.sh          # → http://127.0.0.1:8430/   （入口页，四个端都在上面）
```

演示控制台不在入口页上，要单独访问：`http://127.0.0.1:8430/console/?t=console`
（`CONSOLE_TOKEN` 可改；它能看到全部真相源，所以刻意不和产品共用一套身份）。

Docker：

```bash
docker build -t jieban:v2 .
docker run -p 8430:8430 -e JB_CLOCK=16:20 jieban:v2
```

`JB_CLOCK=16:20` 把时间钉在演示当天 16:20（早班的交班窗口）。不设置就用真实时间。

### 家属端 APK（Android）

家属端有两个形态，**同一份页面**：

- 微信里点开的链接（零安装，默认形态）；
- Android 包 `android/jieban-family.apk`（给家属装、也方便路演示）。

包是一个 WebView 外壳，不含任何业务逻辑：第一次打开填护理站服务器的地址
（比如 `http://10.216.81.24:8430`），之后记住；页面、会话、实时更新都走和网页端
同一套接口。所以「家属看到的」和「护理员看到的」永远是同一份数据。

```bash
adb install -r android/jieban-family.apk
# 演示时可以直接注入服务器地址，省得手输：
adb shell am start -n com.jieban.family/.MainActivity -e server http://10.0.2.2:8430
```

构建**不需要网络、不需要 Gradle**（Gradle 要连 Maven，机构现场不一定通）：

```bash
cd android && ./build.sh      # 需要 Android SDK build-tools + JDK
```

它直接用 `aapt2 → javac → d8 → zipalign → apksigner`，产物 `android/jieban-family.apk`。
debug 签名，只能侧载；上架要换 release keystore、补隐私政策与 APP 备案。

---

## 四个端

| 入口 | 身份 | 它是什么 |
|---|---|---|
| `/nurse/?t=nurse-li` | 李秀莲 · 早班护理员 | 交班：说一段话，四格自己填满；**六位老人逐位交，出六张单** |
| `/nurse/?t=relief-zhou` | 小周 · 夜班替班 | 同一个应用，换身份换屏：问画像、更正、**确认接班** |
| `/elder/?t=elder-wang` | 3 床 王秀兰 | kiosk。一屏、一个按钮、没有导航 |
| `/family/?t=fam-daughter` | 女儿 | 微信里点开的链接。只看到自己那一位 |
| `/admin/?t=boss` | 院长 | 一页看板，只读 |
| `/console/?t=console` | 演示控制台 | **开发工具，不在产品里**；台词、真相源、重置都在这里 |

入口页 `/` 只是把这几条链接列出来，不发任何身份。凭证怎么换、为什么不在 URL 里，
见下面「安全模型」。

---

## 这一版改了什么

上一版能演，但四处经不起问："换一个床号会怎样？" 这一版改的是**性质**，不是文案。

| 原来 | 现在 |
|---|---|
| `STATE["clock"]` 是字符串 `"16:30"`，只有代码调 `bump()` 才前进；事件只存 `HH:MM` | 真实时间（带时区 offset 的 ISO）；班次按时刻推导，凌晨 01:30 正确归属前一天夜班；演示模式由 `JB_CLOCK` 显式钉住 |
| 一次交班只能交一个人，其余 5 位靠写死的"其余 4 位无异常" | 每位一张四格、每位一张交接单；一句话提到两个人时第二个自动排队；"交下一位"逐位补完；已交班的人再说新情况追加进原单并留审计 |
| `NURSE_SAY` / `ELDER_SCRIPT` 台词住在 `domain/state.py`；空输入会用台词兜住，kiosk 按钮播放脚本 | 台词只有一个地方：演示控制台。空输入返回 400。老人端的"按住说话"没配语音就明说没配，不产生任何记录 |
| token 在每一个 API 的 URL 里（`?t=nurse-li`），进日志、进 Referer、进截图 | 设备凭证只在打开页面时用一次 → 换成服务端会话 id → 存 `sessionStorage`（按标签页隔离）→ 之后走 `Authorization: Bearer`。接口拒绝 URL 凭证 |
| 密钥散在 llm / asr 两个模块读；规则层里还藏着一个没人用的模型客户端（变量写错就 500） | 环境变量只在 `server/config.py` 读；模型只剩 `domain/agent.py → domain/llm.py` 一条路；规则层不持有任何网络能力（有测试盯着） |
| 无 CI、无依赖清单、无部署方式；验收物是截图 | `make check` = 52 条测试 + 39 项 e2e；GitHub Actions 跑测试、e2e、镜像构建与容器健康检查 |
| 名册、当天护理记录混着全院的流水发给家属端 | 护理记录带床号，家属端只拿到自己那一位；名册来自 `server/seed/`，换一家机构不用改 domain |
| 四个端各看各的，家属改了探视要等刷新 | 服务端推送：一端改了，其余端 1 秒内自己变（长轮询，无需 WebSocket） |
| 家属端只能开网页 | 同一份页面加了 Android 外壳：`android/` 里离线构建，模拟器实测可装可跑 |

---

## 架构

```
server/
  app.py            HTTP、路由、会话、请求日志（唯一知道 HTTP 的地方）
  config.py         环境变量的唯一入口（密钥只在这里读）
  roles.py          设备凭证 → 角色；动作白名单
  session.py        设备凭证 → 会话 id（落库、过期、可注销）
  content.py        kiosk 的产品文案（不是演示脚本）
  seed/demo.py      演示名册与当日记录（数据，不是逻辑）
  obs/log.py        结构化日志（JSON / TTY 友好两种）
  domain/
    clock.py        业务时钟：真实模式 / 演示模式、班次推导
    engine.py       规则层：分句、九防、床边安全闸门（不联网）
    agent.py        智能体：工具循环，只能写"意图白板"，动不了状态
    llm.py          唯一的模型客户端（OpenAI 兼容）
    asr.py          语音转写（本地 whisper / 兼容云服务）
    state.py        状态机 + 按角色裁剪的视图
    memory.py       SQLite 落库（事实/事件/待确认/审计/未闭合/会话）
apps/              四个独立前端，各自一份 HTML/JS/CSS
shared/            设计系统和最小客户端（api.js 负责换会话、抹掉 URL 凭证）
console/           演示控制台：台词、真相源、重置
android/           家属端 Android 外壳 + 离线构建脚本
tests/             领域测试、时钟、会话、多住民、架构约束
scripts/e2e.py     真起服务、真发请求的端到端冒烟
```

### 四个端怎么联动

不是四份 mock，是一个服务端状态 + 一条推送：

- 任何一次改动让版本号 +1，并唤醒所有挂着的 `/api/wait?rev=N` 长轮询请求；
- 客户端拿到新版本号就重新拉自己那份视图；断网时 watch 内部退化成慢轮询，
  页面不会看起来“死了”；
- 实测：老人按铃 → 护理端 0.6 秒弹出提醒；护理员交班 → 手机上的家属端 1 秒内
  出现「需要你知道的」；家属改探视 → 老人端下一句话就按新时间回答。

几条刻意的设计：

- **状态机与 HTTP 无关**。`state.apply(role, who, action, payload)` 是唯一入口，
  视图由 `state.view_for(role, who, bed)` 按角色裁剪后下发——不是发全量让前端藏。
- **`nurse` / `handover` 只是别名**。真身是 `sessions[床号]` 与 `handovers[床号]`；
  落库时只存真身，重启后由 `_rebind()` 重新绑定，避免同一份数据存两遍而漂移。
- **模型改不了状态**。智能体的工具只写一块白板，由状态机看过、按规则裁决后才落库。
  九防（GB 38600）的风险判定永远以规则层为准。
- **规则层永远可用**。没有 key、超时、配额用尽，抽取和九防照常工作，只是 `engine`
  字段从 `agent` 变成 `rule`。

---

## 安全模型

当前实现（演示规模下够用，生产还需补）：

1. **设备凭证换会话**。设备凭证是"这台平板是谁的"，来自 `config.DEVICE_TOKENS`
   （生产由机构签发，`JB_TOKENS` 可整体替换）。`POST /api/session` 换成不透明会话 id，
   落 `device_sessions` 表，默认 12 小时过期，`POST /api/logout` 可注销。
2. **凭证不进 URL**。页面带着 `?t=` 打开一次，`shared/api.js` 换完会话立刻
   `history.replaceState` 抹掉，存 `sessionStorage`——按标签页隔离，所以同一个浏览器
   开五个标签页演示四个端，身份不会互相覆盖（cookie 会，这就是没用 cookie 的原因）。
3. **权限在服务端**。`roles.ALLOWED` 是白名单，不在表里的一律 403：
   家属端不能交班，老人端不能确认接班，交班的人不能替接班的人签字，院长端零写操作。
4. **日志脱敏**。请求日志只记路径，不记 query——凭证和家属输入的更正内容都不会落进日志。
5. **演示控制台不能越权**。它代演产品动作时必须带 `as=<token|人名>`，服务端按
   **被代演那个角色**的权限校验；它自己只有一个 `reset`。
6. **CSRF**。会话走 `Authorization: Bearer`，浏览器不会自动携带，天然没有 CSRF 面。

上线前仍要补：反向代理 + TLS、`SESSION_TTL` 收紧、会话表定期清理、操作频率限制。

---

## 时间与班次

- **真实模式（默认）**：每次事件取系统时间，带本机时区 offset。跨零点、跨天、
  重启都不用额外处理。`bump()` 在这种模式下是空操作——时间不可能被代码加速。
- **演示模式（`JB_CLOCK` / `JB_DAY`）**：时钟钉在指定时刻，剧本推进才生效。
  这是显式配置，不是隐藏行为；`/api/health` 的 `config.clock` 会显示 `real` 或 `fixed:...`。
- **班次**：早班 07:00–16:30（16:00 下班，16:00–16:30 是交班窗口），
  夜班 16:30–07:00。凌晨 01:30 属于**前一天**的夜班，交接单上的日期也跟着前一天。

---

## 数据

- SQLite 单文件（`JB_DB` 可指定），表：`facts / events / pending / audit / open_items /
  device_sessions`，其余状态整体存 `session` 表。
- 老库可原地升级：`memory._migrate()` 只加列不删列；单住民结构由
  `state._migrate_shape()` 迁移成按床集合。
- 名册与当日记录在 `server/seed/demo.py`。换一家机构 = 换一份种子（或将来接一个
  导入接口），`domain/` 不用改。
- `data/`、`vendor/`、`models/` 都在 `.gitignore` 里，不进仓库也不进镜像。

---

## 测试

```bash
make test     # 52 条：领域、时钟、会话、多住民、架构约束（不需要 key，不起服务）
make e2e      # 33 项：真起服务、真发请求，覆盖会话、403、完整交班、确认、日志头
make check    # test + e2e + JS 语法检查
```

架构约束是有测试的，不是口号：规则层里出现网络客户端会失败，`server/` 里除
`config.py` 之外读 `os.environ` 会失败，领域层出现演示台词会失败，源码里出现
`sk-` 开头的密钥会失败。

CI（`.github/workflows/ci.yml`）跑三件事：测试、e2e、镜像构建 + 容器健康检查。

---

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `8430` | 监听地址。容器里是 `0.0.0.0` |
| `JB_DB` | `<repo>/data/memory.db` | SQLite 路径 |
| `JB_CLOCK` / `JB_DAY` | 空 | 固定演示时刻 / 日期；不设就用真实时间 |
| `JB_TOKENS` | 空 | 生产设备凭证（JSON）；不设用演示凭证 |
| `CONSOLE_TOKEN` | `console` | 演示控制台口令 |
| `SESSION_TTL` | `43200` | 会话有效期（秒） |
| `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` | 空 | 模型 key；不设则纯规则 |
| `LLM_BASE_URL` / `LLM_MODEL` | deepseek | 任意 OpenAI 兼容端点 |
| `ASR_PROVIDER` | `auto` | `auto / local / openai / off` |
| `ASR_BASE_URL` / `ASR_API_KEY` / `ASR_MODEL` | 空 | 云转写 |
| `WHISPER_BIN` / `WHISPER_MODEL` / `WHISPER_FW_DIR` | 见 `setup-voice.sh` | 本地转写 |
| `JB_LOG` | 按是否 TTY | `json / text / off` |

---

## 已知限制（照着这个清单决定能不能上线）

1. **单进程**。状态在进程内存 + 一把锁，SQLite 单写者。多实例部署需要把状态挪到
   真正的存储层，现在不行。
2. **没有登录态**。设备凭证 = 设备身份，没有用户名密码、没有找回、没有多用户会话。
   换设备要换凭证。
3. **单租户单机构**。没有机构/楼层/班组的隔离字段，一家机构一份部署。
4. **家属端只绑定 3 床**。演示只造了一位老人的家属链路；名册里其他人还没有家属入口。
5. **APK 是外壳、且是 debug 签名**。它加载的就是 `/family/` 那份页面，没有离线缓存；
   上架需要 release 签名、隐私政策、APP 备案，还要给每家机构一个正式服务器地址。
6. **语音不进镜像**。本地识别要宿主机装 ffmpeg + whisper 模型（约 200MB 起）；
   `setup-voice.sh` 是给演示机用的，不是部署脚本。
7. **没有离线缓存**。断网时 kiosk 会停在最后一次拉到的画面，不排队、不补传。
8. **无导出**。交接单没有 PDF/打印，审计没有批量导出接口。
9. **没有压力测试**。并发假设是"一层楼十几台设备"，没有做过量化验证。

这些不是待办列表的装饰——每一条都对应一个现在会被问到的问题。
