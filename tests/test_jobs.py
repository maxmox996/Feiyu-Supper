import asyncio
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from sqlite3 import OperationalError

import test_mvp as base
from test_runtime import MSG, request, FINAL
from feiyu.application.agent_tools import Tool, Arguments
from feiyu.application.jobs import JobScheduler
from feiyu.application.runtime import AgentRunner
from feiyu.infrastructure.sqlite.store import SQLiteStore


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SQLiteStore(Path(tmp.name) / "jobs.db")
        self.store.initialize()
        self.conn = Mock(bot_id="1", closed=False, send_text=AsyncMock())
        self.msg = replace(MSG, group_id=None)
        self.model = Mock(system_prompt=Mock(return_value=""), complete=AsyncMock())
        self.handler = AsyncMock(return_value="saved tool output")
        self.tool = Tool("test", Arguments, self.handler, lambda m: True)
        self.restart()

    def restart(self):
        self.store.initialize()
        runner = AgentRunner(self.model, self.store.log, tools={"test": self.tool}, store=self.store)
        self.scheduler = JobScheduler(runner, self.store, lambda: self.conn)

    def submit(self, text="/bg secret"):
        self.scheduler.command(replace(self.msg, text=text))
        return list(self.scheduler.jobs.values())[-1]

    async def test_failed_writes_preserve_live_jobs(self):
        queued = self.submit()
        waiting = self.submit("/plan review")
        confirm = replace(self.msg, text="/confirm " + waiting["code"])
        with patch.object(self.store, "save_job", side_effect=OperationalError("locked")):
            for action in ("promote", "pause", "cancel"):
                with self.assertRaises(OperationalError):
                    self.scheduler.action(queued["job_id"], action)
                self.assertEqual(queued, self.store.get_job(queued["job_id"]))
            with self.assertRaises(OperationalError):
                self.scheduler.command(confirm)
            self.assertEqual(waiting, self.store.get_job(waiting["job_id"]))
        self.scheduler.command(confirm)
        self.assertEqual(waiting["status"], "queued")
        self.assertTrue(self.scheduler.action(queued["job_id"], "cancel"))

    async def test_scheduler_recovers_without_resending(self):
        first = self.submit()
        second = self.submit("/bg next")
        self.scheduler.action(first["job_id"], "promote")
        self.model.complete.side_effect = [FINAL, FINAL]
        save = self.store.save_job
        failures = ["completed", "uncertain"]

        def flaky_save(job):
            if failures and job["status"] == failures[0]:
                failures.pop(0)
                raise OperationalError("locked")
            save(job)

        with patch.object(self.store, "save_job", side_effect=flaky_save), self.assertLogs(
                "feiyu.application.jobs", level="ERROR"):
            worker = asyncio.create_task(self.scheduler.serve())
            try:
                async with asyncio.timeout(5):
                    while second["status"] != "completed":
                        await asyncio.sleep(.01)
                self.assertFalse(worker.done())
                self.assertEqual(self.store.get_job(first["job_id"])["status"], "uncertain")
                self.assertEqual(self.conn.send_text.await_count, 2)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_priority_schedule_and_scope(self):
        a = self.submit()
        b = self.submit("/after 60 delayed")
        c = self.submit("/bg next")
        self.assertTrue(self.scheduler.action(b["job_id"], "promote"))
        self.assertIs(self.scheduler.next_job("1", time.time()), a)
        self.assertTrue(self.scheduler.action(c["job_id"], "promote"))
        self.assertIs(self.scheduler.next_job("1", time.time()), c)
        self.assertIsNone(self.scheduler.next_job("2", time.time()))
        self.assertTrue(self.scheduler.action(c["job_id"], "pause"))
        self.assertTrue(self.scheduler.action(c["job_id"], "resume"))
        self.assertTrue(self.scheduler.action(c["job_id"], "cancel"))
        self.assertIs(self.scheduler.next_job("1", time.time()+61), b)
        self.assertNotIn("secret", str(self.scheduler.public()))

    async def test_restart_after_tool_does_not_repeat(self):
        job = self.submit()
        entered = asyncio.Event()

        async def model(settings, messages, tools, max_tokens):
            if messages[-1]["role"] == "tool":
                entered.set()
                await asyncio.Event().wait()
            return request()

        self.model.complete.side_effect = model
        worker = asyncio.create_task(self.scheduler.serve())
        await asyncio.wait_for(entered.wait(), 2)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        self.restart()
        self.model.complete.side_effect = [FINAL]
        restored = self.scheduler.jobs[job["job_id"]]
        self.assertEqual(restored["status"], "queued")
        await self.scheduler.execute(restored, self.conn)
        self.handler.assert_awaited_once()
        self.assertEqual(self.model.complete.await_args.args[1][-1]["content"], "saved tool output")
        self.assertEqual(restored["status"], "completed")
        self.assertNotIn("checkpoint", self.store.get_job(job["job_id"]))
        self.conn.send_text.assert_awaited_once()

    async def test_owner_approval_survives_restart(self):
        self.tool = replace(self.tool, requires_confirmation=True)
        self.restart()
        self.model.complete.side_effect = [request(), FINAL]
        job = self.submit()
        await self.scheduler.execute(job, self.conn)
        self.handler.assert_not_called()
        self.assertEqual(job["status"], "waiting")
        self.restart()
        cmd = replace(self.msg, text="/confirm " + job["code"])
        restored = self.scheduler.jobs[job["job_id"]]
        self.scheduler.command(replace(cmd, sender_id="3"))
        self.assertEqual(restored["status"], "waiting")
        self.scheduler.command(cmd)
        self.assertEqual(restored["status"], "queued")
        await self.scheduler.execute(restored, self.conn)
        self.handler.assert_awaited_once()
        self.assertEqual(restored["status"], "completed")

    async def test_unsafe_interruption_not_replayed(self):
        job = self.submit()
        started = asyncio.Event()

        async def blocked(args):
            started.set()
            await asyncio.Event().wait()

        self.handler.side_effect = blocked
        self.model.complete.side_effect = [request()]
        worker = asyncio.create_task(self.scheduler.serve())
        await asyncio.wait_for(started.wait(), 2)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        self.restart()
        self.assertFalse(self.scheduler.jobs)
        self.assertEqual(self.store.get_job(job["job_id"])["status"], "uncertain")

    async def test_pause_resume_and_lost_delivery_ack(self):
        job = self.submit()
        entered = asyncio.Event()

        async def model(*args):
            entered.set()
            await asyncio.Event().wait()

        self.model.complete.side_effect = model
        worker = asyncio.create_task(self.scheduler.serve())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(self.scheduler.action(job["job_id"], "pause"))
            await asyncio.sleep(.03)
            self.assertEqual(job["status"], "paused")
            self.model.complete.side_effect = [FINAL]
            self.conn.send_text.side_effect = TimeoutError()
            self.assertTrue(self.scheduler.action(job["job_id"], "resume"))
            async with asyncio.timeout(2):
                while job["status"] != "uncertain":
                    await asyncio.sleep(.01)
            self.conn.send_text.assert_awaited_once()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


class BackgroundIntegration(unittest.TestCase):
    setUp = base.MVPTests.setUp
    client = base.MVPTests.client
    login = base.MVPTests.login
    configure = base.MVPTests.configure
    fake_model = base.MVPTests.fake_model

    def test_commands_and_admin(self):
        with self.client() as client:
            self.assertEqual(client.get("/api/jobs").status_code, 401)
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                def receive():
                    action = socket.receive_json()
                    socket.send_json({"echo": action["echo"], "status": "ok", "retcode": 0})
                    return action["params"]["message"][0]["data"]["text"]

                socket.send_json(base.event(1, "/after\t3600\n  later"))
                self.assertIn("后台任务", receive())
                row, = client.get("/api/jobs").json()["jobs"]
                url = "/api/jobs/" + row["job_id"]
                self.assertEqual(client.post(url + "/pause").status_code, 403)
                for action in ("pause", "resume", "promote", "cancel"):
                    self.assertEqual(client.post(url + "/" + action, headers=base.WRITE).status_code, 200)
                socket.send_json(base.event(2, "/plan\n  hello"))
                prompt = receive()
                code = prompt.split("/confirm ")[1].split()[0]
                socket.send_json(base.event(3, "/confirm " + code))
                self.assertIn("已确认", receive())
                self.assertIn("收到：hello", receive())
                self.assertEqual(len(self.requests), 1)

    def test_scheduled_job_survives_application_restart(self):
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                socket.send_json(base.event(1, "/after 1 restart"))
                ack = socket.receive_json()
                socket.send_json({"echo": ack["echo"], "status": "ok", "retcode": 0})
                row, = client.get("/api/jobs").json()["jobs"]
                self.assertEqual(row["status"], "queued")
        with self.client() as client:
            self.login(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                action = socket.receive_json()
                self.assertIn("收到：restart", action["params"]["message"][0]["data"]["text"])
                socket.send_json({"echo": action["echo"], "status": "ok", "retcode": 0})
                for _ in range(100):
                    status = client.get("/api/jobs").json()["jobs"][0]["status"]
                    if status == "completed":
                        break
                    time.sleep(.01)
                self.assertEqual(status, "completed")
                self.assertEqual(len(self.requests), 1)
