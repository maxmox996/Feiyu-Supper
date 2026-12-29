# 肥鱼插件开发指南 · API 1

使用 Python 3.11 或更新版本。Compose 将宿主机的 `./plugins` 只读挂载到 `/app/plugins`，升级旧部署时需要重新构建并创建容器。直接运行时从项目根目录启动。使用单进程部署。

## 创建一个插件

复制 [示例问候](plugins/greeting/main.py) 所在的文件夹，将目录名和 [plugin.toml](plugins/greeting/plugin.toml) 中的 id 一起改成新的标识。标识以小写英文字母开头，后续允许小写字母、数字和下划线，总长不超过 64。清单需包含 id、name、version 和整数 api_version = 1。入口固定为 main.py 中的 Entry 类。目录中的 config.toml 可选，框架不会自动安装依赖。

在控制台重新扫描，确认来源后启用。修改 main.py 或 config.toml 后点击重载。重载会先停用旧版本，失败时修正文件后重试。重新扫描会重新尝试已启用但启动失败的插件。移除前先停用，删除目录后再扫描。停用保留 SQLite 数据。

```python
from feiyu.sdk import Plugin, command, on

class Entry(Plugin):
    @command("昵称")
    async def nickname(self, event):
        key = event.message.session_key + ":" + event.message.sender_id
        if event.args:
            self.ctx.storage.set(key, event.args)
        event.reply(self.ctx.storage.get(key, "还没有设置昵称"))

    @on("agent.before_run")
    async def style(self, event):
        event.instruction += "\n请用简短的句子回答。"
```

## 消息和工具

- 现有接收策略、内置命令和长度检查优先。插件处理普通会话，后台任务和控制台试聊不经过消息事件。
- `@command("名称", aliases=["别名"])` 匹配斜杠后的完整命令，空白分隔参数。内置命令和已注册命令不可覆盖。
- `@keyword("早安")` 和 `@regex(r"^早")` 默认阻断。优先级 priority 数字小的先执行，命令默认 10，关键词与正则默认 30，普通监听默认 50。只观察消息可以用 `@on("message")`。
- `event.reply(text)` 同步设置一次回复并阻断后续消息处理。设置 `event.blocked = True` 可静默拦截。插件命令回复不进入 AI 历史。
- `agent.before_run` 通过 instruction 追加本轮提示词。避免直接拼接不可信输入。`reply.after_send` 在 AI 文本发送成功后触发，通过 response 读取回复。这两个事件不负责发送新消息。
- AI 工具参考示例。参数模型继承 Arguments，异步处理器返回文本。用 allowed 接收 IncomingMessage 判断可用范围。带副作用的工具设置 requires_confirmation=True 并保留 retry_safe=False。插件代码仍有完整进程权限。
- 插件事件超时 10 秒。请使用异步 I/O，避免阻塞事件循环。正则和同步代码无法由协程超时强制终止。

## 服务和清理

服务提供方在初始化时注册对象。

```python
from feiyu.sdk import Plugin

class Entry(Plugin):
    async def apply(self, ctx):
        ctx.provide("greeting", self)

    def greet(self, name):
        return f"欢迎 {name}"
```

消费方在另一个插件声明依赖。

```python
from feiyu.sdk import Plugin, command

class Entry(Plugin):
    inject = ["greeting"]

    @command("欢迎")
    async def welcome(self, event):
        event.reply(self.ctx.services["greeting"].greet(event.args or "朋友"))
```

缺少服务时插件等待，服务恢复后自动启动。循环依赖会一直等待。内置服务 agent、model、jobs 分别提供现有 AgentRunner、模型客户端和任务调度器实例，这些内部接口可能变化。

模块顶层和构造器不要启动任务或打开连接。用 async apply(self, ctx) 初始化，用 async dispose(self) 释放外部连接，初始化中途失败也可能调用 dispose。ctx.spawn(coroutine) 创建的任务在停用时自动取消，请响应取消信号。服务停用时先清理消费方。框架不会接管直接创建的线程、任务和其他外部资源。

ctx.config 是 TOML 字典。ctx.storage.get(key, default) 和 set(key, value) 同步读写按插件隔离的 JSON 数据，连续读写不保证原子性。ctx.log("info", "启动完成") 写入系统日志，请勿记录密钥。
