"""Durable, single-process background jobs. State transitions run on the app loop."""
import asyncio
import logging
import time
from copy import deepcopy
from dataclasses import asdict, replace
from uuid import uuid4

from ..core.message import IncomingMessage, MAX_MESSAGE_LENGTH
from ..core.policies import accepts_message
from .runtime import WaitingForApproval

TERMINAL = {"completed", "failed", "cancelled", "uncertain"}
LABEL = {"queued": "待执行", "running": "运行中", "paused": "已暂停", "waiting": "待确认",
         "completed": "已完成", "failed": "失败", "cancelled": "已取消", "uncertain": "结果待核实"}
PUBLIC = ("job_id", "owner", "session_key", "created_at", "due_at", "priority",
          "status", "step", "phase", "run_id")
FIELDS = ("messages", "step", "calls", "tokens", "retries", "repeats", "last_call")
COMMANDS = {"/bg", "/after", "/plan", "/jobs", "/pause", "/resume", "/confirm", "/reject"}


def split_command(text):
    parts = text.split(maxsplit=1)
    return (parts[0] if parts else "", parts[1].strip() if len(parts) > 1 else "")


def persist_job(store, job, candidate):
    store.save_job(candidate)
    # Workers and command handlers share the same job object.
    job.clear()
    job.update(candidate)


class Checkpoint:
    def __init__(self, job, store):
        self.job, self.store = job, store
        self.pending = deepcopy(job.get("pending", []))

    def restore(self, state):
        for field, value in self.job.get("checkpoint", {}).items():
            if field in FIELDS:
                setattr(state, field, deepcopy(value))
        if state.last_call:
            state.last_call = tuple(state.last_call)
        state.trace.initial_tokens = state.tokens
        state.trace.previous_tokens = state.tokens

    def save(self, state, pending, phase, unsafe=False, **changes):
        candidate = dict(self.job, **changes, run_id=state.run_id,
                         checkpoint={k: deepcopy(getattr(state, k)) for k in FIELDS},
                         estimated=state.trace.estimated, pending=deepcopy(pending),
                         step=state.step, phase=phase, unsafe=unsafe)
        persist_job(self.store, self.job, candidate)

    def before_tool(self, state, pending, tool, message):
        approved = self.job.get("approved", False)
        if tool and tool.requires_confirmation and tool.allowed(message):
            if not approved:
                if len(pending[0]["function"]["arguments"]) > 3000:
                    raise ValueError("工具参数过长，无法完整展示以供确认")
                self.save(state, pending, "等待工具确认", status="waiting", code=uuid4().hex[:12])
                raise WaitingForApproval
        # A crash between dispatch and durable result must not repeat a side effect.
        self.save(state, pending, "执行工具", unsafe=bool(tool and not tool.retry_safe), approved=False)


class JobScheduler:
    def __init__(self, runner, store, connection):
        self.runner, self.store, self.connection = runner, store, connection
        self.jobs = {}
        self.worker = None
        self.current = None
        self.wake = asyncio.Event()
        for job in store.list_jobs():
            if job["status"] in TERMINAL:
                continue
            self.jobs[job["job_id"]] = job
            if job["status"] == "running":
                self.transition(job, "uncertain" if job.get("unsafe") else "queued")

    def transition(self, job, status, **changes):
        candidate = dict(job, **changes, status=status, phase=LABEL[status])
        if status != "waiting":
            candidate.pop("code", None)
        if status in TERMINAL:
            for key in ("checkpoint", "pending", "answer", "message", "approved", "code", "endpoint"):
                candidate.pop(key, None)
        persist_job(self.store, job, candidate)
        if status in TERMINAL:
            self.jobs.pop(job["job_id"], None)
        self.wake.set()

    def public(self):
        return [{key: row[key] for key in PUBLIC} for row in self.store.list_jobs()]

    def action(self, jid, action):
        job = self.jobs.get(jid)
        if not job:
            return False
        status = job["status"]
        if action == "promote" and status == "queued":
            self.transition(job, "queued", priority=1)
        elif action == "resume" and status == "paused":
            self.transition(job, "queued")
        elif (action == "pause" and status in ("queued", "running")) or action == "cancel":
            if job.get("unsafe"):
                return False
            self.transition(job, "paused" if action == "pause" else "cancelled")
            if self.current is job and self.worker:
                self.worker.cancel()
        else:
            return False
        return True

    def prompt(self, job):
        detail = "启动后台任务「" + job["message"]["text"][:300] + "」"
        if job.get("pending"):
            fn = job["pending"][0]["function"]
            detail = f'调用 {fn["name"]}，参数 {fn["arguments"]}'
        return (f'任务 {job["job_id"]} 待确认：{detail}\n'
                f'/confirm {job["code"]} 或 /reject {job["code"]}')

    def command(self, msg):
        cmd, arg = split_command(msg.text)
        if cmd not in COMMANDS and not (cmd == "/cancel" and arg):
            return None
        mine = [j for j in self.jobs.values() if j["session_key"] == msg.session_key
                and j["owner"] == msg.sender_id]
        if cmd == "/jobs":
            if arg:
                match = next((j for j in mine if j["job_id"] == arg), None)
                if match and match["status"] == "waiting":
                    return self.prompt(match)
                return match["phase"] if match else "没有找到该任务。"
            return "\n".join(f'{j["job_id"]} · 待确认，请用 /jobs {j["job_id"]} 查看' if j["status"] == "waiting" else
                             f'{j["job_id"]} · {j["phase"]}' for j in mine)[:4000] or "没有未结束的后台任务。"
        if cmd in ("/confirm", "/reject"):
            for job in mine:
                if job["status"] == "waiting" and arg == job["code"]:
                    self.transition(job, "queued" if cmd == "/confirm" else "cancelled",
                                    approved=bool(job.get("pending")))
                    return "已确认，等待执行。" if cmd == "/confirm" else "已拒绝并取消。"
            return "确认码无效或已过期。"
        if cmd in ("/pause", "/resume", "/cancel"):
            if any(j["job_id"] == arg for j in mine) and self.action(arg, cmd[1:]):
                return "已更新后台任务 " + arg
            return "任务不存在、无权限或当前无法操作。"
        delay = 0
        if cmd == "/after":
            seconds, arg = split_command(arg)
            if not seconds.isdecimal() or len(seconds) > 7 or not 1 <= int(seconds) <= 2592000:
                return "用法：/after 秒数 任务内容（1 至 2592000 秒）"
            delay = int(seconds)
        if not arg.strip() or len(msg.text) > MAX_MESSAGE_LENGTH:
            return "请提供有效的任务内容。"
        if len(mine) >= 10 or len(self.jobs) >= 100:
            return "后台任务数量已达上限。"
        now = time.time()
        jid = uuid4().hex[:16]
        job = dict(job_id=jid, owner=msg.sender_id, session_key=msg.session_key,
                   created_at=now, due_at=now + delay, priority=0, run_id=None, step=0,
                   message=asdict(replace(msg, text=arg.strip(), may_reset=False)))
        if cmd == "/plan":
            job["code"] = uuid4().hex[:12]
        self.transition(job, "waiting" if cmd == "/plan" else "queued")
        self.jobs[jid] = job
        return self.prompt(job) if cmd == "/plan" else f"已加入后台任务 {jid}，可用 /jobs 查看。"

    def next_job(self, bot_id, now):
        ready = (j for j in self.jobs.values() if j["status"] == "queued"
                 and j["due_at"] <= now and j["message"]["bot_id"] == bot_id)
        return min(ready, key=lambda j: (-j["priority"], j["due_at"], j["created_at"]), default=None)

    async def serve(self):
        try:
            while True:
                self.wake.clear()
                conn = self.connection()
                job = self.next_job(conn.bot_id, time.time()) if conn and not conn.closed else None
                if job is None:
                    try:
                        await asyncio.wait_for(self.wake.wait(), .5)
                    except TimeoutError:
                        pass
                    continue
                self.current = job
                self.worker = asyncio.create_task(self.execute(job, conn))
                try:
                    await self.worker
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception:
                    logging.getLogger(__name__).exception("Job %s failed", job["job_id"])
                    # Retry only the status write, never the tool or delivery.
                    delay = .5
                    while job["status"] in ("queued", "running"):
                        try:
                            self.transition(job, "uncertain" if job.get("unsafe") else "failed")
                            break
                        except Exception:
                            logging.getLogger(__name__).exception(
                                "Cannot persist job %s, retrying in %s seconds", job["job_id"], delay)
                            await asyncio.sleep(delay)
                            delay = min(delay * 2, 30)
                finally:
                    self.worker = self.current = None
        finally:
            self.wake.clear()

    async def execute(self, job, conn):
        if job["status"] != "queued":
            return
        msg = IncomingMessage(**job["message"])
        settings = self.store.load_settings()
        if (not accepts_message(msg, settings) or
                (job.get("checkpoint") and job.get("endpoint") != settings.model_base_url)):
            self.transition(job, "cancelled")
            return
        if conn.closed or conn.bot_id != msg.bot_id:
            return
        self.transition(job, "running", endpoint=settings.model_base_url)
        try:
            if "answer" not in job:
                answer = await self.runner.run(msg, settings, [], checkpoint=Checkpoint(job, self.store))
                if job["status"] != "running":
                    return
                if answer is None:
                    self.transition(job, "uncertain" if job.get("unsafe") else "cancelled")
                    return
        except WaitingForApproval:
            if job["status"] == "waiting" and not conn.closed:
                try:
                    await conn.send_text(msg, self.prompt(job))
                except Exception:
                    self.store.log("onebot", "warning", "确认提示发送失败，可用 /jobs 查询")
            return
        except Exception:
            if job["status"] == "running":
                self.transition(job, "uncertain" if job.get("unsafe") else "failed")
                if not conn.closed:
                    try:
                        await conn.send_text(msg, f'后台任务 {job["job_id"]} 未完成，请查看任务管理。')
                    except Exception:
                        self.store.log("onebot", "warning", "后台任务失败提示未送达")
            return
        if conn.closed or self.connection() is not conn:
            self.transition(job, "queued")
            return
        if not accepts_message(msg, self.store.load_settings()):
            self.transition(job, "cancelled")
            return
        persist_job(self.store, job, dict(job, unsafe=True, phase="发送结果"))
        result = f'后台任务 {job["job_id"]}\n{job["answer"]}'
        if len(result) > MAX_MESSAGE_LENGTH:
            suffix = "…（回复过长，已截断）"
            result = result[:MAX_MESSAGE_LENGTH - len(suffix)] + suffix
        try:
            await conn.send_text(msg, result)
        except Exception:
            self.transition(job, "uncertain")
        else:
            self.transition(job, "completed")
