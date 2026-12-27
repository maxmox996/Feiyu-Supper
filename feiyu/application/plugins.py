"""Local plugins. Only enabled directories execute code."""
import asyncio
from dataclasses import dataclass
import inspect
import re
import sys
import tomllib
from types import ModuleType

from ..sdk import Arguments, Context, Plugin, Tool
from .jobs import COMMANDS

RESERVED = COMMANDS | {"/ping", "/reset", "/stop", "/cancel", "/status"}


@dataclass
class Active:
    instance: Plugin
    ctx: Context
    listeners: list
    commands: set
    tools: dict


class PluginManager:
    def __init__(self, root, store, runner, services=None):
        self.root = root
        self.store = store
        self.runner = runner
        self.services = dict(services or {})
        self.catalog = {}
        self.waiting = {}
        self.active = {}
        self.lock = asyncio.Lock()

    def _metadata(self, key):
        path = self.root / key / "plugin.toml"
        meta = tomllib.loads(path.read_text("utf-8"))["plugin"]
        if meta["id"] != key or meta["api_version"] != 1:
            raise ValueError("invalid manifest")
        return {"name": str(meta["name"]), "version": str(meta["version"])}

    async def scan(self):
        async with self.lock:
            for key in list(self.catalog):
                if not (self.root / key / "plugin.toml").is_file():
                    await self._stop(key)
                    self.waiting.pop(key, None)
                    del self.catalog[key]
            for path in sorted(self.root.glob("*/plugin.toml")):
                key = path.parent.name
                if key in self.active or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
                    continue
                self.waiting.pop(key, None)
                row = self.catalog[key] = dict(id=key, name=key, enabled=False, status="disabled")
                try:
                    row.update(self._metadata(key), enabled=self.store.plugin_get(key, "enabled", False))
                except Exception:
                    row.update(status="invalid", error="检查 plugin.toml、目录名和 API 版本")
            await self._restore()

    async def change(self, key, action):
        async with self.lock:
            row = self.catalog[key]
            if row["status"] == "invalid" or action not in ("enable", "disable", "reload"):
                raise ValueError()
            if action == "reload" and not row["enabled"]:
                raise ValueError()
            enabled = action != "disable"
            self.store.plugin_set(key, "enabled", enabled)
            row["enabled"] = enabled
            self.waiting.pop(key, None)
            if row["status"] == "failed":
                row.update(status="disabled")
            if action != "enable":
                await self._stop(key)
            await self._restore()

    async def _restore(self):
        # Each pass can make services available to earlier consumers.
        todo = {k for k, v in self.catalog.items()
                if v["enabled"] and k not in self.active and v["status"] != "failed"}
        while todo:
            previous = len(todo)
            for key in sorted(todo):
                if self.waiting.get(key, set()) - self.services.keys():
                    continue
                self.waiting.pop(key, None)
                row = self.catalog[key]
                row.pop("error", None)
                try:
                    missing = await self._start(key)
                    if missing:
                        self.waiting[key] = missing
                        row.update(status="waiting", error="等待服务 " + ", ".join(sorted(missing)))
                        continue
                    row.update(status="active")
                except Exception as exc:
                    row.update(status="failed", error=type(exc).__name__)
                    self.store.log("system", "error", f"插件 {key} 加载失败 {row['error']}")
                todo.remove(key)
            if len(todo) == previous:
                break

    async def _start(self, key):
        self.catalog[key].update(self._metadata(key))
        folder = self.root / key
        module = ModuleType("_feiyu_plugin_" + key)
        module.__file__ = str(folder / "main.py")
        module.__path__ = [str(folder)]
        module.__package__ = module.__name__
        sys.modules[module.__name__] = module
        obj = None
        ctx = None
        try:
            exec(compile((folder / "main.py").read_bytes(), module.__file__, "exec"), vars(module))
            cls = module.Entry
            if not issubclass(cls, Plugin):
                raise TypeError()
            if not all(isinstance(name, str) for name in cls.inject):
                raise TypeError("invalid dependency")
            missing = set(cls.inject) - self.services.keys()
            if missing:
                return missing
            config = folder / "config.toml"
            ctx = Context(key, tomllib.loads(config.read_text("utf-8")) if config.exists() else {},
                          self.store.plugin_storage(key), {n: self.services[n] for n in cls.inject},
                          lambda level, msg: self.store.log("system", level, f"[{key}] {msg}"))
            obj = cls()
            obj.ctx = ctx
            item = Active(obj, ctx, [], set(), {})
            reserved = RESERVED.union(*(a.commands for a in self.active.values()))
            for _, fn in inspect.getmembers(obj, inspect.ismethod):
                if hasattr(fn, "listener"):
                    event, priority, block, match = fn.listener
                    if isinstance(match, tuple):
                        if (reserved | item.commands).intersection(match):
                            raise ValueError("command conflict")
                        item.commands.update(match)
                    if not inspect.iscoroutinefunction(fn):
                        raise TypeError("async handler required")
                    item.listeners.append((event, int(priority), block, match, fn))
                if hasattr(fn, "tool_spec"):
                    name, desc, args, allowed, retry, confirm = fn.tool_spec
                    if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)
                            or name in self.runner.tools or name in item.tools
                            or not issubclass(args, Arguments)):
                        raise ValueError("invalid tool")
                    async def invoke(data, handler=fn):
                        result = await ctx.call(handler, data)
                        if not isinstance(result, str):
                            raise TypeError("tool must return text")
                        return result
                    def permit(message, check=allowed):
                        try:
                            return not ctx.closed and bool(check(message))
                        except Exception:
                            return False
                    item.tools[name] = Tool(desc, args, invoke, permit, retry, confirm)
                    item.tools[name].schema(name)
            async with asyncio.timeout(10):
                await obj.apply(ctx)
            if self.services.keys() & ctx.exports.keys():
                raise ValueError("service conflict")
            ctx.seal()
            self.services.update(ctx.exports)
            self.runner.tools.update(item.tools)
            self.active[key] = item
        finally:
            if key not in self.active:
                if ctx:
                    await ctx.close()
                    if obj is not None:
                        await self._dispose(obj)
                self._forget(key)

    @staticmethod
    def _forget(key):
        name = "_feiyu_plugin_" + key
        for mod in list(sys.modules):
            if mod == name or mod.startswith(name + "."):
                sys.modules.pop(mod, None)

    async def _dispose(self, obj):
        try:
            async with asyncio.timeout(5):
                await obj.dispose()
        except Exception:
            obj.ctx.log("error", "清理失败")

    async def _stop(self, key):
        self.catalog[key].update(status="disabled", error="")
        item = self.active.get(key)
        if not item:
            return
        for other, dep in list(self.active.items()):
            if dep.ctx.services.keys() & item.ctx.exports.keys():
                await self._stop(other)
        del self.active[key]
        for name in item.tools:
            self.runner.tools.pop(name)
        for name in item.ctx.exports:
            self.services.pop(name)
        await item.ctx.close()
        await self._dispose(item.instance)
        self._forget(key)

    async def close(self):
        async with self.lock:
            for key in list(self.active):
                await self._stop(key)

    def listing(self):
        result = []
        for key, row in self.catalog.items():
            item = self.active.get(key)
            result.append(dict(row, commands=sorted(item.commands) if item else [],
                               tools=sorted(item.tools) if item else [],
                               services=sorted(item.ctx.exports) if item else []))
        return result

    async def emit(self, event, data):
        listeners = [(a.ctx, spec) for a in self.active.values()
                     for spec in a.listeners if spec[0] == event]
        text = data.message.text
        parts = text.split(maxsplit=1)
        for ctx, (_, _, block, match, fn) in sorted(listeners, key=lambda x: x[1][1]):
            if ctx.closed:
                continue
            try:
                if isinstance(match, tuple):
                    if not parts or parts[0] not in match:
                        continue
                    data.args = parts[1] if len(parts) > 1 else ""
                elif match and not match(text):
                    continue
                async with asyncio.timeout(10):
                    await ctx.call(fn, data)
                if block or data.blocked:
                    data.blocked = True
                    break
            except Exception:
                if block or data.blocked:
                    data.reply("插件处理失败，请稍后重试。")
                    break
        return data
