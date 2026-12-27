from asyncio import to_thread
from dataclasses import dataclass

from ...core.message import IncomingMessage, MAX_MESSAGE_LENGTH
from ...core.policies import accepts_message
from ...core.settings import Settings
from ...sdk import MessageEvent
from ..errors import ModelError
from ..runtime import AgentRunner, LimitReached
from ..ports import ChatModelPort, ReplyPort, StorePort


@dataclass(frozen=True)
class PreparedMessage:
    message: IncomingMessage
    settings: Settings


class MessageService:
    def __init__(self, store: StorePort, model: ChatModelPort):
        self.store = store
        self.jobs = None
        self.plugins = None
        self.runner = AgentRunner(model, store.log, store=store)

    async def control(self, message: IncomingMessage, reply_port: ReplyPort) -> None:
        response = self.jobs.command(message) if self.jobs else None
        await reply_port.send_text(message, response or self.runner.control(message))

    def prepare(self, message: IncomingMessage) -> PreparedMessage | None:
        settings = self.store.load_settings()
        if not accepts_message(message, settings):
            return None
        return PreparedMessage(message, settings)

    async def handle(self, prepared: PreparedMessage, reply_port: ReplyPort) -> None:
        message = prepared.message
        settings = prepared.settings

        if message.text == "/ping":
            await reply_port.send_text(message, "pong · 肥鱼 Super 在线")
            self.store.log("onebot", "info", "QQ 消息收发测试成功")
            return
        if message.text == "/reset":
            if not message.may_reset:
                await reply_port.send_text(message, "群主或管理员可清理本群对话。")
                return
            self.store.reset(message.session_key)
            await reply_port.send_text(message, "已清理当前对话。")
            self.store.log("system", "info", "已清理一个 QQ 会话")
            return
        if len(message.text) > MAX_MESSAGE_LENGTH:
            await reply_port.send_text(
                message,
                f"请将消息缩短到 {MAX_MESSAGE_LENGTH} 字以内后重试。",
            )
            return

        if self.plugins:
            event = await self.plugins.emit("message", MessageEvent(message))
            if event.blocked:
                if event.response:
                    await reply_port.send_text(message, event.response[:MAX_MESSAGE_LENGTH])
                return
            before = await self.plugins.emit("agent.before_run", MessageEvent(message))
            if before.instruction:
                settings = settings.model_copy(update={
                    "system_prompt": settings.system_prompt + "\n" + before.instruction
                })
        history = self.store.history(message.session_key, settings.history_turns)
        pet = None
        if settings.pet_enabled:
            state = await to_thread(self.store.pet_state, message.session_key, message.sender_id)
            updated, tone = state.react(message.text)
            pet = (message.sender_id, updated)
            hint = "在符合既有人设和指令的前提下，" + tone
            settings = settings.model_copy(update={
                "system_prompt": "\n".join(filter(None, (settings.system_prompt, hint))),
            })
        try:
            reply = await self.runner.run(message, settings, history, reply_port)
            if reply is None:
                return
        except ModelError as exc:
            self.store.log("model", "error", str(exc))
            detail = f"{exc}，本次任务已停止。" if isinstance(exc, LimitReached) else "暂时无法生成回复，请稍后重试。"
            await reply_port.send_text(message, detail)
            return

        if len(reply) > MAX_MESSAGE_LENGTH:
            suffix = "\n…（回复过长，已截断）"
            reply = reply[:MAX_MESSAGE_LENGTH - len(suffix)] + suffix
        await reply_port.send_text(message, reply)
        if self.plugins:
            await self.plugins.emit("reply.after_send", MessageEvent(message, response=reply))
        await to_thread(
            self.store.remember, message.session_key, message.text, reply,
            settings.history_turns, pet=pet,
        )
        self.store.log("onebot", "info", "已发送群聊回复" if message.group_id else "已发送私聊回复")
