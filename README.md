# 肥鱼 Super

## 本地插件

从项目根目录启动，打开控制台的「插件管理」，启用「示例问候」，在允许的 QQ 会话中发送 `/hello 小鱼`。预期收到「你好，小鱼！」，无需调用模型。示例也会注册 AI 工具 `greet_user`。

新插件默认关闭。只安装可信代码，插件与机器人在同一个 Python 进程中运行，可以读取环境变量、访问数据库和网络。启用状态按目录 ID 持久化，同名替换会沿用旧状态，请先停用再更换来源。详见 [插件开发指南](PLUGINS.md)。

## 可选宠物语气

在控制台勾选「启用宠物语气」并保存。默认关闭。开启后按关键词调整语气，连续收到感谢或称赞时会更亲切，遇到倾诉时优先安慰。系统提示词仍由管理员设置。关键词可能误判引用、否定和反讽。

SQLite 按机器人、会话和发送者保存心情与好感度，发送成功后才更新。群内对话历史仍由群成员共享。关闭功能会暂停使用和更新数值，重新开启会沿用之前的状态。使用 `/reset` 清除当前会话历史和全部成员的宠物状态，群聊仅群主或管理员可操作。没有额外的长期聊天摘要或外部模型调用。

肥鱼 Super 是一个可自部署的 QQ AI 机器人。NapCatQQ 登录 QQ 并通过 OneBot 11 发送事件，肥鱼 Super 处理对话、调用 OpenAI 兼容模型，再把纯文本回复发回 QQ。

## 启动

在项目目录生成本地配置。命令会保留已有的 `.env`。

```sh
python3 - <<'PY'
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen, open
from secrets import token_urlsafe

try:
    fd = open(".env", O_WRONLY | O_CREAT | O_EXCL, 0o600)
except FileExistsError:
    print(".env 已存在")
else:
    with fdopen(fd, "w") as file:
        file.write(
            f"FEIYU_ADMIN_TOKEN={token_urlsafe(24)}\n"
            f"FEIYU_ONEBOT_TOKEN={token_urlsafe(24)}\n"
            "FEIYU_MODEL_API_KEY=\n"
        )
PY
```

如模型服务需要密钥，在 `.env` 中填写 `FEIYU_MODEL_API_KEY`。两个 Token 分别用于控制台登录和 NapCat 连接。

使用 Docker Compose 启动：

```sh
docker compose up -d --build
```

也可以用 Python 3.12 本地运行：

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn feiyu.main:app --env-file .env --host 127.0.0.1 --port 8000 --ws-max-size 262144
```

打开 [本地控制台](http://127.0.0.1:8000)，用 `FEIYU_ADMIN_TOKEN` 登录。SQLite 在本地使用 `data/feiyu.sqlite3`，Compose 使用 `feiyu-data` 数据卷。启动一个肥鱼 Super 进程即可。

## 接入 QQ

1. 启动 NapCatQQ 并登录用于机器人的 QQ 账号。打开 NapCat 的 **网络配置 → 新建 → WebSocket 客户端**，启用连接。
2. 同机运行时填入 `ws://127.0.0.1:8000/onebot/v11/ws`，把 `FEIYU_ONEBOT_TOKEN` 填到 NapCat 的 Token 字段。消息上报格式可选数组。客户端通过同一连接收发事件和 API 响应。
3. 如果 NapCat 也在同一台机器的 Docker 里，先运行 `docker network connect feiyu-super_default 你的NapCat容器名`，再把 NapCat 的连接地址设为 `ws://feiyu:8000/onebot/v11/ws`。跨主机部署时，使用 NapCat 能访问的肥鱼地址，按部署环境调整监听地址或端口映射。控制台的复制地址基于浏览器当前访问的域名。
4. 控制台显示已连接后，在机器人 QQ 私聊发送 `/ping`。收到 `pong · 肥鱼 Super 在线` 即确认收发成功，无需先配置模型。NapCat 掉线后会按其设置重连。

参考 [NapCatQQ](https://github.com/NapNeko/NapCatQQ) 和 [NapCat 反向 WebSocket 接入说明](https://docs.astrbot.app/platform/aiocqhttp.html)。

## 配置模型和消息

- 在「模型与消息」填写服务商的 API 根地址和模型 ID，例如 `https://api.openai.com/v1`。保存后到「模型试聊」发送一条文本验证。环境变量里的 API Key 在重启服务后生效。
- 私聊默认启用。需要群聊时，填入允许使用的群号，并在对应群里 `@机器人` 后发送文本。群号列表留空时，群聊关闭。
- 最近的对话轮数可配置为 1–20。私聊按好友隔离，群聊按群隔离，同一群的成员共用上下文。私聊可用 `/reset` 清理上下文，群聊由群主或管理员 `@机器人 /reset` 清理。
- 「运行日志」显示 OneBot 连接、发送失败和模型错误。日志不记录聊天原文或密钥。用于多轮对话的消息保存在 SQLite 数据库中。

## 架构

项目按核心业务、应用用例、接入适配和基础设施分层，仍由一个 FastAPI 进程组装运行。

- feiyu/core：消息、设置和业务规则
- feiyu/application/ports：应用层定义的抽象接口
- feiyu/application/use_cases：QQ 消息处理、控制台和模型试聊用例
- feiyu/presentation/onebot：OneBot WebSocket 接入适配
- feiyu/presentation/web：HTTP 路由和管理台静态资源
- feiyu/infrastructure/model：OpenAI 兼容模型调用实现
- feiyu/infrastructure/sqlite：SQLite 存储实现
- feiyu/config.py：环境变量和进程运行参数
- feiyu/main.py：创建并组装各层

OneBot 适配器将外部事件解析成业务消息，再调用应用用例。应用层通过 ReplyPort 请求发送回复；OneBot 连接实现这个接口并处理发送回执。SQLite、模型客户端也分别实现应用层定义的存储和模型接口。这样应用用例不需要直接依赖 OneBot 协议、SQLite 或 HTTP 客户端。

## 验证

```sh
.venv/bin/python -m unittest discover -s tests -v
```

集成测试模拟 NapCat WebSocket 和 OpenAI 兼容请求，无需 QQ 账号或付费模型。真实部署时，按顺序发送 `/ping`、连续两条私聊消息，以及启用群里带和不带 `@` 的消息。

## Agent Runtime V1.0

QQ 普通消息使用 Chat Completions 原生工具调用，模型服务需支持 `tools` 和 `max_tokens`。内置只读工具 `get_current_time` 默认使用北京时间，可用“现在北京时间几点？”试用。模型自行决定是否调用工具。控制台模型测试仍使用纯文本请求。

私聊直接发送 `/status` 查看当前任务，发送 `/stop` 或 `/cancel` 取消。群聊须先 @ 机器人，只有发起人、群主或管理员能查看或取消本群当前任务。控制指令绕过普通队列，不会清空排队消息或撤销已完成操作。仅成功发送的最终问答写入历史。

默认值见 `feiyu/application/runtime.py` 的 `Limits`。同会话串行，全局最多 10 个任务、5 个模型请求、10 个工具执行。任务开始后最多 90 秒（含全局并发等待，不含会话排队和发送），模型单次最多 30 秒且受模型客户端配置限制，工具单次 15 秒。临时模型错误和声明可安全重试的工具连接错误或超时最多重试 2 次。

每次任务最多 8 轮模型决策、12 次工具请求，单轮最多 4 次，连续第 3 次相同有效调用会终止。每次请求按序列化 UTF-8 字节数预估输入，必要时从最早的完整问答开始裁剪。累计预算 32000 Token，优先采用服务端 usage，缺失时用字节数估算，无法保证与实际账单一致。运行中的任务由内存管理，活动日志记录任务 ID、结束状态、轮次、工具次数、重试数和用量。

新增工具在 `feiyu/application/agent_tools.py` 注册，提供严格参数模型、异步处理函数和基于发送者的授权判断。默认禁止重试，工具需支持异步取消。测试命令为 `python -m unittest discover -s tests`。

## Agent Runtime V1.1

登录控制台查看任务列表和模型请求、工具名称、结果状态、重试及各阶段耗时。按任务 ID 取消只影响当前任务，不清空排队消息，也不能撤回已执行的操作。

- 默认运行满 15 秒后向原会话发送一次进度消息。提示不计入聊天历史，发送失败不影响最终回复。可修改 `Limits.progress_after`。
- 统计基于列表中的记录。耗时包含全局并发等待，不含会话排队和最终消息发送。平均耗时只统计已结束任务。Token 包含失败重试的输入估算，服务端未返回用量时按字节估算。
- 轨迹保存在现有 SQLite 数据库，启动时自动建表。保留最近 500 条已结束任务，重启时将遗留的运行中任务标记为中断，不自动恢复。轨迹包含 QQ 账号和会话标识，不记录原始消息、工具参数或返回正文。原有聊天历史的保存规则不变。
- 管理接口 `GET /api/runs`、`GET /api/runs/{run_id}` 和 `POST /api/runs/{run_id}/cancel` 共用控制台登录态，取消操作需携带 `X-Feiyu-Request: 1`。运行时按单进程设计，请使用一个应用进程管理同一数据库。

## Agent Runtime V2.0 · 后台任务

后台任务采用独立上下文。私聊直接发送以下命令，群聊需先 @ 机器人。普通消息仍走原有会话队列，后台执行期间可以继续聊天。

| 命令 | 功能 |
| --- | --- |
| `/bg 整理一份露营清单` | 立即提交后台任务 |
| `/after 600 现在北京时间几点` | 延迟 600 秒执行一次，支持 1 秒至 30 天 |
| `/plan 整理一份露营清单` | 创建等待本人确认的任务 |
| `/jobs`、`/jobs 任务ID` | 查看自己在当前会话的未结束任务或重新读取确认提示 |
| `/confirm 确认码`、`/reject 确认码` | 同一会话中仅发起人可确认或拒绝，确认码单次有效 |
| `/pause 任务ID`、`/resume 任务ID`、`/cancel 任务ID` | 暂停、恢复、取消自己的任务 |

控制台「任务管理」可查看后台任务、暂停、恢复、取消或提高排队优先级。单进程一次运行一个后台任务，已到期的高优先级任务先执行，同级按到期时间排序，不抢占正在执行的任务。每人每会话最多 10 个未结束任务，全局最多 100 个。后台单次执行限时 600 秒，仍遵守模型轮次、工具调用和 Token 限制。

后台任务在请求模型前、工具调用前后和发送最终回复前写入 SQLite。重启后，安全的未完成任务在原机器人重新接入时继续，过期的定时任务会补执行。暂停或等待确认的任务保持原状态。正在进行的模型请求可能重新发起并产生额外费用。无法确定副作用或发送结果时标为「结果待核实」，请核对外部结果，系统不会自动重放。普通前台消息不自动恢复。

后台任务独立于会话历史，清理聊天记录不会取消任务。未完成任务的内容、模型上下文和工具结果以明文保存在本地数据库，请限制数据库及备份的访问。任务结束时从任务记录移除这些内容，保留最近 500 条结束记录的元数据。后台列表接口不返回原始内容。注册需确认的工具时设置 `requires_confirmation=True`，展示完整参数并确认后才执行，请勿将密钥放进工具参数。只有可安全重放的工具才能声明 `retry_safe=True`。
