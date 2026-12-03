# 接班 v1

养老机构交接班记忆系统。**零第三方依赖**，只需要系统自带的 `python3`。

## 跑起来

```bash
./start.sh
```

或者分两步：

```bash
python3 server/app.py        # 默认 http://127.0.0.1:8420
# 浏览器打开 http://127.0.0.1:8420
```

换端口：`PORT=9000 python3 server/app.py`

## 它跟上一版有什么不一样

上一版 `接班-前端原型.html` 是纯前端剧本：台词写在 `const NURSE_SAY` 里，
状态全在浏览器内存里，刷新就没了，说一句脚本外的话就露馅。

这一版：

| | 上一版 | 这一版 |
|---|---|---|
| 交班抽取 | 命中硬编码就填四格 | **后端真抽取**，任意一句都能分句、归类、归一化 |
| 真相源 | 浏览器内存 `S` | **SQLite**，三层记忆 + 审计落库，刷新不丢 |
| 端与端 | 同一份 `S`（碰巧一致） | 四个端全部从 `/api/state` 读同一份 |
| 床边判定 | 正则散在分支里 | **规则层单独一层，先于模型**，命中即硬拦，记录「未进入模型」 |
| 引擎 | 无 | 有 key 走 LLM，失败/无 key 自动退回规则，界面显示本次是谁答的 |

## 目录

```
server/
  app.py      HTTP + 状态机 + 视图模型（一个真相源）
  engine.py   抽取与安全规则层（rule / llm 双引擎）
  db.py       SQLite 落库
web/
  index.html  外壳
  app.js      只负责渲染 + 调 /api/act
  style.css
data/
  memory.db   运行后生成
```

## 接口

| | |
|---|---|
| `GET /api/state` | 完整视图模型 |
| `POST /api/act` | `{action, ...}` → `{ok, state}` |
| `GET /api/health` | `{ok, llm}` |

动作：`nurse.say` `nurse.skip` `nurse.confirm` `elder.say` `elder.next`
`relief.ask` `family.change` `family.open` `open.close` `view` `reset`

## 接上真模型（可选）

不设 key 也能完整演示，用的是规则引擎。要接 LLM 抽取：

```bash
export DEEPSEEK_API_KEY=sk-xxx
export LLM_MODEL=deepseek-chat
./start.sh
```

也可以指向任意 OpenAI 兼容网关：

```bash
export OPENAI_BASE_URL=https://your-gateway/v1
export OPENAI_API_KEY=sk-xxx
```

启动日志会打印当前用的是哪个引擎；页面右侧「后台」抽屉里也会显示
**本次交班由 rule 还是 llm 抽取**——演示时可以直接讲这个。

## 顶栏的四个开关

| 开关 | 干什么 |
|---|---|
| 提示 | 顶部那条「评委扮演谁、说什么」的提示条 |
| 后台 | 右侧抽屉。演示「一个真相源」时打开，它会显示**本次交班由 rule 还是 llm 抽取** |
| 朗读 | 打开后床边回复会念出来（浏览器 TTS） |
| 评委条 | **默认收起**。打开后交班/床边会出现「评委操作条」，可以直接打字说一句脚本外的话 |
| 重置 | 回到干净状态（同时清库） |

重启服务会保留记忆，但**永远落在「交班」那一屏**——演示要从来得及讲的那页开始。

## 演示顺序（对应《验收脚本》）

0. 先打开顶栏「评委条」——需要评委自由说话时用
1. 交班 → 点「按住说话」三次 → 交接单 → 确认接班
2. 床边 → 「我妈怎么还不来接我？」×2 → 「我今天能吃两片吗？」（看硬拦）
3. 家属 → 改一下 → 周五下午 → 看回读
4. 替班 → 「3 床我要注意什么？」
5. 回床边 → 「我妈什么时候来接我？」→「周五下午就来。」
6. 院长看板 → 未闭合

「重置」按钮随时回到干净状态。
