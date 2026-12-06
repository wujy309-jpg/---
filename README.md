# 接班 · 养老机构交接班记忆系统

> 一线护理员对着手机说一段话，系统把它拆成结构化的交接单，交给下一班。
> 老人、家属、院长各自看到属于自己那一份，看到的内容由服务端按角色裁剪。
>
> 核心不是「生成一段总结」，而是**让记忆在交班这个断点上不丢、不编**。

这不是演示装置：没有演示控制台、没有演示时钟、没有一张写死的设备 token 表。
身份来自机构发的账号、床边的配对码、家属的邀请码；名册、床位、员工、家属绑定
都在院长端维护，所有改动留审计。

---

## 快速开始

只要系统自带的 `python3`（3.9+），没有第三方运行时依赖。

```bash
./start.sh                 # → http://127.0.0.1:8430/
```

第一次打开是**初始化向导**：建机构、建院长账号。之后用院长账号登录，
按顺序做三件事：

1. **名册**：加楼层、班组、床位（床位号就是交接班时说的「3 床」）。
   名单如果已经在 Excel 或本子上，直接用「批量导入」粘进来——一行一位老人
   （`3 王秀兰 女 86 高血压`），不用一张床一张床地开弹窗。重复导入是安全的。
2. **老人档案**：把在院老人放到床位上，填标签和长期注意点。
3. **员工与家属**：给护理员/替班建账号；给家属生成邀请码（**弹窗里直接出二维码，让家属扫**）；给床边平板生成配对码。家属打开过、确认过，都会回到护理端与院长端。

```bash
# 领域、身份、名册、架构测试，不需要起服务、不需要 key
python3 -m unittest discover -s tests -v

# 端到端：真起服务、真发请求，从初始化一路走到交班/家属/替班
python3 scripts/e2e.py

# 全部（含 JS 语法检查）
make check
```

**不知道从哪读起，先看 [`docs/00-上手.md`](docs/00-上手.md)**：怎么跑通、一句话怎么变成交接单（链路图）、
术语表（九防/替班/发件箱/意图白板/未闭合事项）、以及「我想改 X 该打开哪个文件」的对照表。

---

## 演示与比赛提交

```bash
./start-demo.sh                 # 没有数据就先造演示数据，再以 DEMO_MODE 启动
make package                    # 预赛提交包（代码+文档，约 0.3MB）
make package VOICE=1            # 含离线语音（vendor+fw-base，约 188MB）
```

- 评委/验收人只需要 `./start-demo.sh`，登录页会出现「演示账号」。
- 提交材料在 `docs/提交材料/`：作品说明、评委版模拟验收脚本、AI 使用说明、
  真实性声明、痛点定义、5 分钟路演稿。
- 打包脚本：`scripts/package_submission.py`；赛道二限额 500MB、单文件 200MB。

## 演示账号（开发模式，默认关闭）

登录页的「演示账号」不是产品功能，是给现场演示和联调用的开关：

```bash
python3 scripts/seed_demo.py    # 生成演示机构、6 位老人、3 个账号
DEMO_MODE=1 ./start.sh          # 登录页出现「演示账号」，点一下直接进
```

- 账号：`zhang` / `lixiulian` / `xiaozhou`，演示密码统一由脚本生成；
  登录页从 `/api/demo` 读，不写死在前端。
- 演示密码写在 `data/demo.json`（在 `.gitignore` 的 `data/` 下，不进仓库）。
- `DEMO_MODE=0` 时 `/api/demo` 直接 404，登录页连区块都不渲染。
- **正式部署不要打开它**：打开等于把账号密码放在一个公开接口上。

---

## 四个角色，一个应用

不再是四个各自独立的前端目录，而是**同一个前端工程 + 角色路由**：

| 页面 | 谁进来 | 身份怎么来 |
|---|---|---|
| `/nurse` | 护理员（交班）、替班（问询与确认） | 机构发的账号密码 |
| `/elder` | 床边平板 | 院长生成的 6 位配对码，一台设备绑一张床 |
| `/family` | 家属 | 家属邀请码，绑定到自己那一位老人 |
| `/admin` | 院长 | 账号密码；名册与配置只有这里能改 |

同一个服务端状态、同一份视图裁剪。护理端改了探视，家属端与老人端 1 秒内跟着变。
家属看没看、确认没确认，会回到护理端顶部的「家属回执」和院长端的家属列表里。
（`/api/wait` 长轮询，不需要 WebSocket）。

院长端还有一块**往期**：账按日期存一份，今天这份还在长、换天才定稿；说一句
「12 月 12 日」「上周三」「昨天」就能把那天翻出来——认不出来就说没听明白，不猜。

身份以**工号**认，姓名只用来显示：一层楼两个「李秀莲」不稀奇，账上的每一笔都同时
记着姓名和工号，交班后补录的条目还记着是谁、几点补的。

---

## 目录结构

| 路径 | 是什么 |
|---|---|
| `server/` | HTTP、身份、机构名册、领域状态机、SQLite、语音、发件箱 |
| `web/` | **唯一前端工程**：壳、登录、四个视图、共享组件与样式（院长端的大文件已按 tab 拆成 `views/admin/*.js`） |
| `tests/` | 领域/多住民/时钟/通知/发件箱/身份/名册/架构约束 |
| `scripts/e2e.py` | 端到端冒烟，真实起服务 |
| `docs/` | `00-上手.md`（入口）、调研、验收脚本、部署说明、提交材料；`_archive/` 放改造前的旧文档 |
| `archive/` | 旧版本：`v1`、四份独立前端、原型 HTML、评审截图、语音 spike |
| `android/` | 家属端 WebView 外壳：预置了部署地址，并登记了 `/join?code=…` 深链——扫院长发的邀请二维码就直接进，不用手打地址和邀请码；登录页二维码指向 `/dl/jieban-family.apk` |
| `data/` | 运行时 SQLite（不入库） |
| `vendor/`、`models/` | 本地语音依赖与权重（不入库） |

```
server/
  app.py          HTTP、路由、会话 Cookie、CSRF、名册维护接口
  config.py       环境变量的唯一入口
  auth.py         密码哈希、会话、三种主体（员工/设备/家属）
  org.py          机构、楼层、班组、床位、员工、老人、家属绑定、设备、审计
  roles.py        角色与动作白名单
  outbox.py       通知投递（发件箱 + 可插拔通道）
  obs/log.py      结构化日志
  domain/
    clock.py      真实时钟与班次推导（没有演示模式）
    state.py      门面：apply() 唯一写入口 + view_for() 唯一读出口，其余再导出
    core.py       全局 STATE、时间、落盘、名册投影、通知与记忆写入原语
    handover.py   口述 → 交接单：nurse_say / build_handover / confirm_shift / open_risk
    bedside.py    床边端与替班：elder_say / relief_ask
    family.py     家属端：探视、更正、确认、追看
    views.py      按角色裁剪视图：view_for / _admin_view / archive_day
    engine.py     规则层：分句、九防、床边安全闸门（不联网）
    agent.py      智能体：只能写意图白板，动不了状态
    llm.py        唯一的模型客户端
    asr.py        语音转写
    memory.py     SQLite 落库
web/
  index.html      单页壳
  app.js          身份 → 角色路由
  lib/            api / store / dom / ui / recorder
  views/          auth / nurse / elder / family / admin
  views/admin/    院长端拆出来的零件：labels / widgets / roster / archive / family / board
  assets/         设计变量、通用组件、各端样式、图标
```

---

## 数据模型

一家部署 = 一家机构。表里仍然带 `org_id`，将来做集团多院区加的是数据，不是重写。

| 表 | 说明 |
|---|---|
| `organizations` | 机构 |
| `floors` / `teams` | 楼层、班组 |
| `beds` | 床位；`code` 就是「3 床」的业务主键，机构内唯一 |
| `staff` | 员工账号：`admin` / `nurse` / `relief`，只存 scrypt/PBKDF2 哈希 |
| `residents` | 在院老人，绑定床位；转出保留档案，历史交接单仍对得上人 |
| `family_links` | 家属绑定与邀请码；一个老人可绑多位家属 |
| `kiosks` | 床边设备；一台设备绑一张床，配对码一次性 |
| `sessions` | 会话：主体类型 + 主体 id + CSRF + 过期时间 |
| `admin_audit` | 名册维护审计（谁改了什么） |
| `facts / events / pending / audit / open_items` | 交接班的三层记忆与未闭合事项 |

名册是机构的，不是代码的。`server/domain/state.py` 只读一份投影，
换一家机构不用改领域代码。

---

## 安全模型

1. **密码**：`scrypt`（这个 Python 构建不带 scrypt 时自动退回 PBKDF2-SHA256），
   每人独立盐，constant-time 比较。策略：至少 8 位、含字母和数字。
2. **会话**：不透明随机串落库，HttpOnly + SameSite=Lax Cookie，可注销、可过期
   （员工 8 小时 / 设备 1 年 / 家属 30 天）。角色不写进会话，每次查出来。
3. **CSRF**：写请求必须带 `X-CSRF-Token`；这个值只在同源 `/api/me` 返回。
4. **跨站**：浏览器带 `Origin` 且与 `Host` 不一致直接 403。
5. **权限在服务端**：`roles.ALLOWED` 是白名单；名册维护只认 `admin`。
   页面藏按钮只是体验，不是边界。
6. **一次性凭证**：配对码 / 邀请码用过即作废；邀请码可重新生成，旧码立刻失效。
7. **登录限速**：同一 IP 5 分钟内失败 10 次后拒绝。
8. **日志脱敏**：只记路径不记 query；凭证不在 URL 里（URL 上的 `?t=` 一律不认）。

上线前仍要补：反向代理 + TLS（`COOKIE_SECURE=1`）、会话表定期清理、机构级限流、
备份与恢复演练。

---

## 时间与班次

- **只有真实时间**：每次事件取系统时间，带本机时区 offset。
  没有 `JB_CLOCK`——线上进程不该靠环境变量假装几点。
- **班次**：早班 07:00–16:30（16:00–16:30 是交班窗口），夜班 16:30–07:00。
  凌晨 01:30 属于**前一天**的夜班，交接单上的日期也跟着前一天。

---

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `8430` | 容器里是 `0.0.0.0` |
| `JB_DB` | `<repo>/data/memory.db` | SQLite 路径 |
| `COOKIE_NAME` | `jb_session` | 会话 Cookie 名 |
| `COOKIE_SECURE` | `0` | HTTPS 部署必须设 `1` |
| `SESSION_TTL` | `28800` | 员工会话（秒） |
| `KIOSK_TTL` / `FAMILY_TTL` | 1 年 / 30 天 | 床边设备 / 家属会话 |
| `OUTBOX_CHANNEL` | `console` | 家属通知怎么送出去：`console` 只记录，`webhook` POST 给短信/服务号中转 |
| `OUTBOX_WEBHOOK` / `OUTBOX_WEBHOOK_TOKEN` | 空 | webhook 中转地址与 Bearer 令牌 |
| `SETUP_CODE` | 空 | 首次初始化口令；不设则只允许本机初始化 |
| `SETUP_ALLOW_REMOTE` | `0` | 容器/内网部署时允许远程初始化 |
| `DEMO_MODE` | `0` | 开发/演示模式：登录页显示「演示账号」；**正式部署必须为 0** |
| `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` | 空 | 模型 key；不设则纯规则 |
| `LLM_BASE_URL` / `LLM_MODEL` | deepseek | 任意 OpenAI 兼容端点 |
| `ASR_PROVIDER` | `auto` | `auto / local / openai / off` |
| `ASR_BASE_URL` / `ASR_API_KEY` / `ASR_MODEL` | 空 | 云转写 |
| `WHISPER_BIN` / `WHISPER_MODEL` / `WHISPER_FW_DIR` | 见 `setup-voice.sh` | 本地转写 |
| `JB_LOG` | 按是否 TTY | `json / text / off` |

---

## 部署

```bash
docker build -t jieban:latest .
docker run -d --name jieban -p 8430:8430 \
  -e SETUP_CODE='换成一个别人猜不到的值' \
  -e COOKIE_SECURE=1 \
  -v jieban-data:/app/data \
  jieban:latest
```

- 挂在 TLS 后面（Nginx/Caddy），并设 `COOKIE_SECURE=1`。
- `data/` 必须挂出来；备份就是备份这个 SQLite 文件（启动前/停机时复制最稳）。
- `SETUP_CODE` 只用于第一次初始化，建完机构后可以从环境里删掉。
- 单进程、SQLite 单写者：一家机构一套部署，不要起多个实例共用一个库。

---

## 从上一版迁移

上一版是「四份独立前端 + 演示控制台 + 设备 token + 可钉住的演示时钟」。
这次是一次结构性改造，**旧数据不兼容**：

- `data/memory.db` 里的旧状态结构与账号体系不同，请先备份再重建；
  名册需要在新院长端重新录一遍（旧版名册是演示种子，不是真实数据）。
- 旧的 `/console/`、`?t=` 链接、`JB_CLOCK`、`JB_TOKENS`、`CONSOLE_TOKEN` 全部移除。
- 旧的 `apps/` 四份前端已移入 `archive/old-frontend/`，只作对照，不再运行。

---

## 测试

```bash
make test    # 领域、时钟、多住民、通知、发件箱、身份、名册、架构约束
make e2e     # 74 项端到端：初始化 → 名册 → 交班 → 家属 → 设备 → 替班 → 越权
make check   # test + e2e + JS 语法检查
```

架构约束是有测试的，不是口号：规则层里出现网络客户端会失败；`server/` 里除
`config.py` 之外读 `os.environ` 会失败；领域层出现具体老人姓名会失败；
演示控制台/设备 token/演示时钟回来会失败；源码里出现 `sk-` 开头的密钥会失败。

---

## 已知限制（照着这个清单决定能不能上线）

1. **单进程**。状态在进程内存 + SQLite 单写者；多实例部署需要先把状态挪到真正的存储层。
2. **单机构**。表里有 `org_id`，但一个进程只服务一家机构。
3. **没有找回密码 / 多因素**。账号由院长建、院长重置；忘了就找院长。
4. **家属绑定的是老人，不区分亲属权限**。同一位老人的多位家属看到同一份内容。
5. **语音不进镜像**。本地识别要宿主机装 ffmpeg + whisper 模型；`setup-voice.sh`
   是给现场机用的，不是部署脚本。
6. **没有离线缓存**。断网时 kiosk 停在最后一次拉到的画面，不排队、不补传。
7. **外部通道只到 webhook**。短信/服务号的签名、模板、幂等去重要由中转端完成。
8. **没有压力测试**。并发假设是「一层楼十几台设备」，没有量化验证。
9. **APK 仍是 debug 签名**。上架需要 release keystore、隐私政策、APP 备案。
   服务器地址是编译期预置的（`android/src/com/jieban/family/Config.java`），换部署地址要重打一次包，
   或者让家属扫一次新的邀请二维码覆盖它。另外**后台推送暂未启用**：常驻连接要换设备会话，
   而 `POST /api/session` 在「凭证不再走 URL」那轮已经删了，现在开着只会让家属白授权一次通知权限。
10. **停用的员工 / 床位 / 设备没有「恢复」入口**。床位停用后床位号仍被占用，
    要复用只能新建；这是为了不让历史交接单对上一个改过含义的床位号。
11. **转出老人的档案保留在库里，但界面不提供历史档案查询**。导出与归档是下一步。
12. **`DEMO_MODE=1` 时 `/api/demo` 会返回明文演示密码**。这是给演示用的，
    正式部署必须保持关闭；启动日志与 README 都写了这一条。
