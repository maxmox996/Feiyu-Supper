import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from feiyu.application.plugins import PluginManager
from feiyu.application.use_cases.messaging import MessageService, PreparedMessage
from feiyu.config import Runtime
from feiyu.core.message import IncomingMessage
from feiyu.infrastructure.sqlite.store import SQLiteStore
from feiyu.main import create_app
from feiyu.sdk import MessageEvent

MSG = IncomingMessage("1", "2", None, "3", "/hello 小鱼", False, False)
EXAMPLE = Path(__file__).resolve().parents[1] / "plugins"


class Plugins(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "db")
        self.store.initialize()
        self.messages = MessageService(self.store, AsyncMock())
        self.manager = PluginManager(self.root, self.store, self.messages.runner)
        self.messages.plugins = self.manager
        self.addAsyncCleanup(self.manager.close)

    def write(self, name, code):
        path = self.root / name
        path.mkdir(exist_ok=True)
        (path / "plugin.toml").write_text(
            f'[plugin]\nid="{name}"\nname="{name}"\nversion="1"\napi_version=1', "utf8")
        (path / "main.py").write_text("from feiyu.sdk import *\n" + code, "utf8")

    async def test_message_and_tool(self):
        self.manager.root = EXAMPLE
        await self.manager.scan()
        self.assertFalse(self.manager.active)
        await self.manager.change("greeting", "enable")
        await self.manager.change("greeting", "reload")
        port = AsyncMock()
        await self.messages.handle(PreparedMessage(MSG, self.store.load_settings()), port)
        port.send_text.assert_awaited_once_with(MSG, "你好，小鱼！")
        tools = self.messages.runner.tools
        tool = tools["greet_user"]
        self.assertEqual(await tool.handler(tool.arguments(name="A")), "你好，A！")
        await self.manager.change("greeting", "disable")
        self.assertNotIn("greet_user", tools)
        self.assertFalse(tool.allowed(MSG))

    async def test_dependency_and_cleanup(self):
        self.write("a", """class Entry(Plugin):
    inject = ["points"]
    @command("hello")
    async def hello(self, event):
        event.reply(self.ctx.services["points"])
""")
        self.write("b", """import asyncio
class Entry(Plugin):
    async def apply(self, ctx):
        ctx.provide("points", "ok")
        self.task = ctx.spawn(asyncio.sleep(100))
    async def dispose(self):
        self.ctx.storage.set("disposed", True)
""")
        await self.manager.scan()
        await self.manager.change("a", "enable")
        self.assertEqual(self.manager.catalog["a"]["status"], "waiting")
        await self.manager.change("b", "enable")
        old = self.manager.active["b"].instance
        result = await self.manager.emit("message", MessageEvent(MSG))
        self.assertEqual(result.response, "ok")
        await self.manager.change("b", "disable")
        self.assertFalse(self.manager.active)
        self.assertTrue(old.task.cancelled())
        self.assertTrue(self.store.plugin_storage("b").get("disposed"))
        self.assertIsNone(self.store.plugin_storage("a").get("disposed"))
        await self.manager.change("b", "enable")
        self.assertIn("a", self.manager.active)

    async def test_reload_and_reserved_command(self):
        self.write("custom", """class Entry(Plugin):
    @command("ping")
    async def ping(self, event):
        event.reply("wrong")
""")
        await self.manager.scan()
        await self.manager.change("custom", "enable")
        self.assertEqual(self.manager.catalog["custom"]["status"], "failed")
        for value in ("one", "two"):
            self.write("custom", f"""class Entry(Plugin):
    @command("hello")
    async def hello(self, event):
        event.reply("{value}")
""")
            await self.manager.change("custom", "reload")
            result = await self.manager.emit("message", MessageEvent(MSG))
            self.assertEqual(result.response, value)

    async def test_rollback_and_priority(self):
        self.write("bad", """class Entry(Plugin):
    async def apply(self, ctx):
        ctx.provide("bad", 1)
        raise RuntimeError()
""")
        self.write("good", """class Entry(Plugin):
    @keyword("hello", priority=20)
    async def first(self, event):
        event.reply("late")
    @regex("/hello", priority=1)
    async def second(self, event):
        event.reply("early")
""")
        await self.manager.scan()
        for key in ("bad", "good"):
            await self.manager.change(key, "enable")
        self.assertNotIn("bad", self.manager.services)
        self.assertEqual(self.manager.catalog["bad"]["status"], "failed")
        result = await self.manager.emit("message", MessageEvent(MSG))
        self.assertEqual(result.response, "early")


class PluginRoutes(TestCase):
    def test_admin_and_restart(self):
        with TemporaryDirectory() as folder:
            rt = Runtime("a"*20, "b"*20, "", Path(folder)/"db")
            headers = {"X-Feiyu-Request": "1"}
            for enabled in (False, True):
                with TestClient(create_app(rt, plugin_root=EXAMPLE)) as client:
                    self.assertEqual(client.get("/api/plugins").status_code, 401)
                    client.post("/api/login", headers=headers, json={"token": rt.admin_token})
                    items = client.get("/api/plugins").json()
                    self.assertEqual(next(i for i in items if i["id"] == "greeting")["enabled"], enabled)
                    url = "/api/plugins/greeting/enable"
                    self.assertEqual(client.post(url).status_code, 403)
                    self.assertEqual(client.post(url, headers=headers).status_code, 200)
