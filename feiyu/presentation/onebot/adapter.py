import asyncio
from collections import OrderedDict
import hmac
import json
import time
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from ...application.jobs import COMMANDS, split_command
from ...application.ports import ConnectionStatusPort, ReplyPort, StorePort
from ...application.use_cases.messaging import MessageService, PreparedMessage
from ...core.message import IncomingMessage
from .protocol import account_id, parse_message


MAX_QUEUED = 32
MAX_CONTROLS = 8
CONTROL_COMMANDS = frozenset({"/stop", "/cancel", "/status"})


class ActionError(Exception):
    """A OneBot send failure safe to show in the console."""


class OneBotConnection(ReplyPort):
    def __init__(self, socket: WebSocket, bot_id: str | None, timeout: float):
        self.socket = socket
        self.bot_id = bot_id
        self.timeout = timeout
        self.pending = {}
        self.closed = False
        self.last_delivery: dict | None = None

    async def send_text(self, message: IncomingMessage, text: str):
        action, field, target = (
            ("send_group_msg", "group_id", message.group_id) if message.group_id
            else ("send_private_msg", "user_id", message.sender_id)
        )
        echo = uuid4().hex
        result = asyncio.get_running_loop().create_future()
        self.pending[echo] = result
        try:
            if self.closed:
                raise ActionError("NapCat 已断开")
            async with asyncio.timeout(self.timeout):
                await self.socket.send_json({
                    "action": action,
                    "params": {
                        field: int(target),
                        "message": [{"type": "text", "data": {"text": text}}],
                    },
                    "echo": echo,
                })
                response = await result
            if response.get("status") != "ok" or response.get("retcode") != 0:
                code = response.get("retcode")
                detail = f"（返回码 {code}）" if type(code) is int else ""
                raise ActionError(f"NapCat 拒绝发送回复{detail}")
            self.last_delivery = {"ok": True, "at": time.time()}
        except TimeoutError:
            raise ActionError("等待 NapCat 确认发送超时") from None
        except (OSError, RuntimeError, WebSocketDisconnect):
            raise ActionError("NapCat 已断开") from None
        finally:
            self.pending.pop(echo, None)

    def resolve(self, event: dict):
        echo = event.get("echo")
        future = self.pending.get(echo) if isinstance(echo, str) else None
        if future is not None and not future.done():
            future.set_result(event)


class OneBotAdapter(ConnectionStatusPort):
    def __init__(
        self,
        store: StorePort,
        messages: MessageService,
        token: str,
        timeout: float,
    ):
        self.store = store
        self.messages = messages
        self.token = token
        self.timeout = timeout
        self.connection: OneBotConnection | None = None
        self.seen = OrderedDict()
        self.last_event_at: float | None = None
        self.connected_at: float | None = None
        self.lanes: dict[str, asyncio.Task] = {}

    def status(self) -> dict:
        return {
            "connected": self.connection is not None and not self.connection.closed,
            "bot_id": self.connection.bot_id if self.connection else None,
            "connected_at": self.connected_at,
            "last_event_at": self.last_event_at,
            "last_delivery": self.connection.last_delivery if self.connection else None,
        }

    def is_duplicate(self, message: IncomingMessage) -> bool:
        if message.message_id is None:
            return False
        now = time.monotonic()
        while self.seen and (next(iter(self.seen.values())) < now - 600):
            self.seen.popitem(last=False)
        key = (message.session_key, message.message_id)
        if key in self.seen:
            return True
        if len(self.seen) >= 2048:
            self.seen.popitem(last=False)
        self.seen[key] = now
        return False

    async def serve(self, socket: WebSocket):
        header = socket.headers.get("authorization", "")
        scheme, separator, token = header.partition(" ")
        role = socket.headers.get("x-client-role", "Universal")
        if not separator or scheme.lower() != "bearer" or not hmac.compare_digest(
            token.encode(), self.token.encode(),
        ):
            self.store.log("onebot", "warning", "已拒绝连接，请检查 OneBot Token")
            await socket.close(code=1008)
            return
        if role.lower() != "universal":
            self.store.log("onebot", "warning", "已拒绝连接，请使用通用 WebSocket 客户端")
            await socket.close(code=1008)
            return
        if self.connection is not None:
            await socket.close(code=1008)
            return

        connection = OneBotConnection(socket, account_id(socket.headers.get("x-self-id")), self.timeout)
        self.connection = connection
        tasks: set[asyncio.Task] = set()
        control_tasks: set[asyncio.Task] = set()
        accepted = False
        try:
            await socket.accept()
            accepted = True
            self.connected_at = time.time()
            self.last_event_at = None
            self.store.log("onebot", "info", "NapCat 反向 WebSocket 已连接")
            while True:
                frame = await socket.receive()
                if frame["type"] == "websocket.disconnect":
                    break
                try:
                    payload = frame.get("text")
                    event = json.loads(payload if payload is not None else frame.get("bytes"))
                except (ValueError, TypeError):
                    self.store.log("onebot", "warning", "收到无效 JSON 事件")
                    continue
                if not isinstance(event, dict):
                    continue
                if "echo" in event and "post_type" not in event:
                    connection.resolve(event)
                    continue
                event_bot_id = account_id(event.get("self_id"))
                if not connection.bot_id:
                    connection.bot_id = event_bot_id
                if not connection.bot_id or (event_bot_id and event_bot_id != connection.bot_id):
                    continue
                self.last_event_at = time.time()
                if event.get("post_type") != "message":
                    continue
                message = parse_message(event, connection.bot_id)
                if not message:
                    continue
                prepared = self.messages.prepare(message)
                if prepared is None:
                    continue
                command, _ = split_command(message.text)
                if message.text in CONTROL_COMMANDS or command in COMMANDS or command == "/cancel":
                    if len(control_tasks) >= MAX_CONTROLS or self.is_duplicate(message):
                        continue
                    task = asyncio.create_task(self.handle_control(connection, message))
                    control_tasks.add(task)
                    task.add_done_callback(control_tasks.discard)
                    continue
                if len(tasks) >= MAX_QUEUED:
                    self.store.log("onebot", "warning", "处理队列已满，跳过一条消息")
                    continue
                if self.is_duplicate(message):
                    continue
                key = message.session_key
                task = asyncio.create_task(
                    self.handle_after(self.lanes.get(key), connection, prepared)
                )
                self.lanes[key] = task
                tasks.add(task)

                def completed(done, session_key=key):
                    tasks.discard(done)
                    if self.lanes.get(session_key) is done:
                        del self.lanes[session_key]

                task.add_done_callback(completed)
        except WebSocketDisconnect:
            pass
        finally:
            connection.closed = True
            pending = tuple(tasks | control_tasks)
            for task in pending:
                task.cancel()
            try:
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            finally:
                self.connection = None
                if accepted:
                    self.store.log("onebot", "warning", "NapCat 反向 WebSocket 已断开")

    async def handle_after(
        self,
        previous: asyncio.Task | None,
        connection: OneBotConnection,
        prepared: PreparedMessage,
    ):
        if previous:
            await previous
        try:
            await self.messages.handle(prepared, connection)
        except ActionError as exc:
            connection.last_delivery = {"ok": False, "detail": str(exc), "at": time.time()}
            self.store.log("onebot", "error", str(exc))
        except Exception:
            self.store.log("system", "error", "处理 QQ 消息失败，请检查服务和数据目录")

    async def handle_control(self, connection: OneBotConnection, message: IncomingMessage):
        try:
            await self.messages.control(message, connection)
        except ActionError as exc:
            connection.last_delivery = {"ok": False, "detail": str(exc), "at": time.time()}
            self.store.log("onebot", "error", str(exc))
        except Exception:
            self.store.log("system", "error", "处理 QQ 控制命令失败，请检查服务和数据目录")
