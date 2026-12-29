"""Public API for trusted local plugins."""
import asyncio
from dataclasses import dataclass
import re

from .application.agent_tools import Arguments, Tool
from .core.message import IncomingMessage


class Plugin:
    inject = ()

    async def apply(self, ctx):
        pass

    async def dispose(self):
        pass


@dataclass
class MessageEvent:
    message: IncomingMessage
    args: str = ""
    instruction: str = ""
    response: str = ""
    blocked: bool = False

    def reply(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty reply")
        self.response = text
        self.blocked = True


def on(event, *, priority=50, block=False, match=None):
    def register(fn):
        fn.listener = (event, priority, block, match)
        return fn
    return register


def command(name, *, aliases=(), priority=10):
    names = tuple("/" + s.lstrip("/") for s in (name, *aliases))
    return on("message", priority=priority, block=True, match=names)


def keyword(text, *, priority=30, block=True):
    return on("message", priority=priority, block=block, match=lambda s: text in s)


def regex(pattern, *, priority=30, block=True):
    return on("message", priority=priority, block=block, match=re.compile(pattern).search)


def tool(name, description, arguments, *, allowed=lambda msg: True,
         retry_safe=False, requires_confirmation=False):
    def register(fn):
        fn.tool_spec = (name, description, arguments, allowed, retry_safe, requires_confirmation)
        return fn
    return register


class Context:
    def __init__(self, key, config, storage, services, log):
        self.id = key
        self.config = config
        self.storage = storage
        self.services = services
        self.log = log
        self.exports = {}
        self.tasks = set()
        self.closed = False
        self._sealed = False

    def seal(self):
        self._sealed = True

    def provide(self, name, service):
        if self.closed or self._sealed or not isinstance(name, str) or not name or name in self.exports:
            raise ValueError("invalid service")
        self.exports[name] = service

    def spawn(self, coroutine):
        if self.closed:
            coroutine.close()
            raise RuntimeError("plugin stopped")
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            self.log("error", type(task.exception()).__name__)

    async def call(self, fn, *args):
        if self.closed:
            raise RuntimeError("plugin stopped")
        task = self.spawn(fn(*args))
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise RuntimeError("plugin interrupted") from None

    async def close(self):
        self.closed = True
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
