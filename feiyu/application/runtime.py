"""Single-process agent execution. Only the final answer enters chat history."""
import asyncio
import json
from dataclasses import dataclass, field
from uuid import uuid4

from pydantic import ValidationError

from ..core.message import IncomingMessage
from ..core.settings import Settings
from .agent_tools import DEFAULT_TOOLS
from .errors import ModelError, TransientModelError
from .ports import ChatModelPort
from .monitor import Trace


class WaitingForApproval(Exception):
    pass


class LimitReached(ModelError):
    pass


@dataclass(frozen=True)
class Limits:
    rounds: int = 8
    tools: int = 12
    batch: int = 4
    tokens: int = 32000
    retries: int = 2
    repeats: int = 3
    deadline: float = 90
    background_deadline: float = 600
    model_timeout: float = 30
    tool_timeout: float = 15
    runs: int = 10
    models: int = 5
    workers: int = 10
    progress_after: float = 15


@dataclass
class AgentState:
    owner: str
    messages: list[dict]
    trace: Trace
    run_id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "pending"
    phase: str = "排队"
    step: int = 0
    calls: int = 0
    retries: int = 0
    tokens: int = 0
    last_call: tuple | None = None
    repeats: int = 0


def estimate(value) -> int:
    # Conservative fallback for providers omitting usage, including message framing.
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


class AgentRunner:
    def __init__(self, model: ChatModelPort, log, limits=Limits(), tools=None, store=None):
        self.store = store
        self.model, self.log, self.limits = model, log, limits
        self.tools = dict(DEFAULT_TOOLS if tools is None else tools)
        self.runs = asyncio.Semaphore(limits.runs)
        self.models = asyncio.Semaphore(limits.models)
        self.workers = asyncio.Semaphore(limits.workers)
        self.active: dict[str, tuple[AgentState, asyncio.Task]] = {}

    def control(self, message: IncomingMessage) -> str:
        entry = self.active.get(message.session_key)
        if not entry or entry[1].done():
            return "当前没有运行中的任务。"
        state, task = entry
        if message.sender_id != state.owner and not message.may_reset:
            return "仅任务发起人或群管理员可操作。"
        if message.text == "/status":
            return (f"运行中 {state.run_id[:8]} · {state.phase} · "
                    f"轮次 {state.step}/{self.limits.rounds} · 工具 {state.calls} · Token {state.tokens}")
        task.cancel()
        return "已请求取消当前任务。"

    async def run(self, message: IncomingMessage, settings: Settings, history, reply_port=None, *, checkpoint=None) -> str | None:
        messages = list(history)
        prompt = self.model.system_prompt(settings)
        if prompt:
            messages.insert(0, {"role": "system", "content": prompt})
        messages.append({"role": "user", "content": message.text})
        state = AgentState(message.sender_id, messages, Trace(message.session_key))
        key = message.session_key
        if checkpoint:
            key = "job:" + checkpoint.job["job_id"]
            checkpoint.restore(state)
        if key in self.active:
            raise ModelError("当前会话已有任务")
        state.trace.begin(state, "排队")
        writer = asyncio.create_task(state.trace.persist(state, self.store)) if self.store else None
        task = asyncio.create_task(self._execute(state, message, settings, checkpoint))
        self.active[key] = state, task
        notice = asyncio.create_task(self._progress(state, message, reply_port, task)) if reply_port else None
        try:
            answer = await task
            state.status = "completed"
            return answer
        except asyncio.CancelledError:
            state.status = "interrupted" if checkpoint and checkpoint.job["status"] in (
                "paused", "running") and asyncio.current_task().cancelling() else "cancelled"
            # A disconnect cancels the parent too. A user stop only cancels its child.
            if asyncio.current_task().cancelling():
                raise
            return None
        except TimeoutError:
            state.status = "timed_out"
            raise ModelError("任务执行超时") from None
        except WaitingForApproval:
            state.status = "interrupted"
            raise
        except LimitReached:
            state.status = "limit_reached"
            raise
        except Exception:
            state.status = "failed"
            raise
        finally:
            state.trace.finish(state)
            try:
                if notice:
                    notice.cancel()
                    await asyncio.gather(notice, return_exceptions=True)
                if writer:
                    await asyncio.shield(writer)
            finally:
                del self.active[key]
            self.log("system", "info", f"run={state.run_id} {state.status} steps={state.step} "
                     f"tools={state.calls} retries={state.retries} tokens={state.tokens}")

    async def _progress(self, state, message, reply_port, task):
        await asyncio.sleep(self.limits.progress_after)
        if not task.done():
            try:
                await reply_port.send_text(message, f"仍在处理 · {state.phase} · 第 {state.step} 轮")
            except Exception:
                self.log("onebot", "warning", "任务进度通知发送失败")

    async def _execute(self, state, message, settings, checkpoint):
        limits = self.limits
        async with asyncio.timeout(limits.background_deadline if checkpoint else limits.deadline), self.runs:
            state.status = "running"
            schemas = [t.schema(name) for name, t in self.tools.items() if t.allowed(message)]
            # History is stored as complete user/assistant pairs. Keep the new request intact.
            start = int(state.messages[0]["role"] == "system")
            if not state.step:
                while len(state.messages) > start + 2 and estimate([state.messages, schemas]) >= limits.tokens:
                    del state.messages[start:start + 2]
            pending = checkpoint.pending if checkpoint else []
            tool_snapshot = None
            while True:
                if not pending:
                    if state.step >= limits.rounds:
                        raise LimitReached("达到模型轮次上限")
                    if checkpoint:
                        checkpoint.save(state, [], "请求模型")
                    state.step += 1
                    tool_snapshot = self.tools.copy()
                    schemas = [t.schema(name) for name, t in tool_snapshot.items() if t.allowed(message)]
                    assistant = await self._model(state, settings, schemas)
                    pending = list(assistant.get("tool_calls") or [])
                    if not pending:
                        answer = assistant["content"].strip()
                        if checkpoint:
                            checkpoint.save(state, [], "等待发送", answer=answer)
                        return answer
                    if state.step == limits.rounds:
                        raise LimitReached("达到模型轮次上限")
                    if len(pending) > limits.batch or state.calls + len(pending) > limits.tools:
                        raise LimitReached("达到工具调用上限")
                    state.messages.append(assistant)
                call = pending[0]
                function = call["function"]
                tool = self.tools.get(function["name"])
                if tool_snapshot is not None and tool is not tool_snapshot.get(function["name"]):
                    raise ModelError("工具已变更，请重新发起请求")
                if checkpoint:
                    checkpoint.before_tool(state, pending, tool, message)
                state.calls += 1
                result = await self._tool(state, message, function, approved=bool(checkpoint))
                if (checkpoint and checkpoint.job.get("unsafe")
                        and state.trace.events[-1]["outcome"] in ("timed_out", "failed")):
                    raise ModelError("工具结果不确定，已停止自动执行")
                state.messages.append({"role": "tool", "tool_call_id": call["id"],
                                       "content": result[:4000]})
                pending.pop(0)
                if checkpoint:
                    checkpoint.save(state, pending, "工具已完成")

    async def _backoff(self, state, attempt, delay=0):
        state.trace.begin(state, "等待重试")
        state.retries += 1
        await asyncio.sleep(max(delay, 0.25 * 2 ** attempt))

    async def _model(self, state, settings, schemas):
        size = estimate([state.messages, schemas])
        for attempt in range(self.limits.retries + 1):
            remaining = self.limits.tokens - state.tokens - size
            if remaining <= 0:
                raise LimitReached("达到 Token 上限")
            state.trace.begin(state, "请求模型")
            try:
                async with self.models, asyncio.timeout(self.limits.model_timeout):
                    answer, usage = await self.model.complete(
                        settings, state.messages, schemas, min(4096, remaining))
            except (TransientModelError, TimeoutError) as exc:
                state.trace.estimated = True
                state.trace.events[-1]["outcome"] = "failed"
                state.tokens += size
                if attempt == self.limits.retries or state.tokens + size >= self.limits.tokens:
                    if isinstance(exc, TimeoutError):
                        raise ModelError("模型请求超时") from None
                    raise
                await self._backoff(state, attempt, getattr(exc, "retry_after", 0))
                continue
            state.trace.estimated |= not usage
            state.tokens += usage or size + estimate(answer)
            if state.tokens > self.limits.tokens:
                raise LimitReached("达到 Token 上限")
            return answer

    async def _tool(self, state, message, function, *, approved=False):
        name = function["name"]
        tool = self.tools.get(name)
        state.trace.begin(state, "执行工具", name if tool else "未知工具")
        if tool and tool.requires_confirmation and not approved:
            state.trace.events[-1]["outcome"] = "denied"
            return "此工具需用户确认，请使用 /bg 提交后台任务。"
        if not tool or not tool.allowed(message):
            state.trace.events[-1]["outcome"] = "denied"
            return "工具不存在或没有权限，请勿重复请求。"
        try:
            args = tool.arguments.model_validate_json(function["arguments"])
        except ValidationError:
            state.trace.events[-1]["outcome"] = "invalid_arguments"
            return "参数错误，请按工具定义修正参数。"
        signature = (name, args.model_dump_json())
        state.repeats = state.repeats + 1 if state.last_call == signature else 1
        state.last_call = signature
        if state.repeats >= self.limits.repeats:
            raise LimitReached("检测到重复工具调用")
        for attempt in range(self.limits.retries + 1):
            if attempt:
                state.trace.begin(state, "执行工具", name)
            try:
                async with self.workers, asyncio.timeout(self.limits.tool_timeout):
                    if self.tools.get(name) is not tool or not tool.allowed(message):
                        state.trace.events[-1]["outcome"] = "denied"
                        return "工具已停用或权限已变更。"
                    return await tool.handler(args)
            except (TimeoutError, ConnectionError) as exc:
                state.trace.events[-1]["outcome"] = "timed_out" if isinstance(exc, TimeoutError) else "failed"
                if not tool.retry_safe or attempt == self.limits.retries:
                    return "工具超时或连接失败，执行结果未知。"
                await self._backoff(state, attempt)
            except Exception:
                state.trace.events[-1]["outcome"] = "failed"
                return "工具执行失败，请根据已有信息回答。"
