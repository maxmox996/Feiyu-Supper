import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, Mock

import test_agent_integration as integration
import test_mvp as base
from feiyu.application.runtime import AgentRunner, Limits
from feiyu.core.settings import Settings
from test_runtime import MSG, FINAL


class MonitorTests(unittest.TestCase):
    setUp = base.MVPTests.setUp
    client = base.MVPTests.client
    login = base.MVPTests.login
    configure = base.MVPTests.configure
    send_and_ack = base.MVPTests.send_and_ack
    fake_model = integration.AgentIntegrationTests.fake_model

    def test_admin_cancel(self):
        self.started, self.cancelled = threading.Event(), threading.Event()
        with self.client() as client:
            self.assertEqual(client.get("/api/runs").status_code, 401)
            self.assertEqual(client.get("/api/runs/x").status_code, 401)
            self.assertEqual(client.post("/api/runs/x/cancel", headers=base.WRITE).status_code, 401)
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                socket.send_json(base.event(1, "block"))
                self.assertTrue(self.started.wait(2))
                data = client.get("/api/runs").json()
                self.assertEqual(data["stats"]["active"], 1)
                url = "/api/runs/" + data["runs"][0]["run_id"]
                self.assertEqual(client.get(url).json()["events"][-1]["phase"], "请求模型")
                self.assertEqual(client.post(url + "/cancel").status_code, 403)
                self.assertEqual(client.post(url + "/cancel", headers=base.WRITE).status_code, 200)
                self.assertTrue(self.cancelled.wait(2))
                self.send_and_ack(socket, base.event(2, "next"), expected="success")
                self.assertEqual(client.get(url).json()["status"], "cancelled")
                self.assertEqual(client.post(url + "/cancel", headers=base.WRITE).status_code, 409)

    def test_persisted_tools_and_statistics(self):
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                self.send_and_ack(socket, base.event(1, "time"), expected="success")
        with self.client() as client:
            self.login(client)
            data = client.get("/api/runs").json()
            row, = data["runs"]
            self.assertNotIn("events", row)
            self.assertEqual(row["status"], "completed")
            self.assertTrue(row["estimated"])
            self.assertGreater(row["tokens"], 0)
            self.assertEqual(data["stats"]["tokens"], row["tokens"])
            self.assertEqual(data["stats"]["avg_duration_ms"], row["duration_ms"])
            detail = client.get("/api/runs/" + row["run_id"]).json()
            self.assertEqual(detail["step"], 2)
            self.assertEqual(detail["calls"], 1)
            self.assertNotIn("success", str(detail))
            tool, = [e for e in detail["events"] if e["tool"]]
            self.assertEqual(tool["tool"], "get_current_time")
            self.assertEqual(tool["outcome"], "completed")
            self.assertEqual(sum(e["tokens"] for e in detail["events"]), row["tokens"])
            self.assertEqual(client.get("/api/runs/missing").status_code, 404)


class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_notice_only_and_send_failure_isolated(self):
        model = AsyncMock()
        model.system_prompt = Mock(return_value="")
        reply = AsyncMock()
        runner = AgentRunner(model, Mock(), Limits(progress_after=.01))
        model.complete.return_value = FINAL
        await runner.run(MSG, Settings(), [], reply)
        reply.send_text.assert_not_called()

        async def slow(*args):
            await asyncio.sleep(.05)
            return FINAL

        model.complete.side_effect = slow
        reply.send_text.side_effect = RuntimeError()
        self.assertEqual(await runner.run(MSG, Settings(), [], reply), "ok")
        reply.send_text.assert_awaited_once()
        self.assertIn("请求模型", reply.send_text.await_args.args[1])

    async def test_trace_keeps_outcomes_without_tool_payloads(self):
        from feiyu.application.errors import TransientModelError
        from test_runtime import request
        model = AsyncMock()
        model.system_prompt = Mock(return_value="")
        model.complete.side_effect = [TransientModelError("sensitive"), request(), FINAL]
        store = Mock()
        runner = AgentRunner(model, Mock(), store=store)
        self.assertEqual(await runner.run(MSG, Settings(), []), "ok")
        record = store.save_run.call_args.args[0]
        self.assertEqual(record["retries"], 1)
        self.assertEqual([event["outcome"] for event in record["events"]],
                         ["completed", "failed", "completed", "completed", "denied", "completed"])
        self.assertNotIn("sensitive", str(record))
        self.assertNotIn(MSG.text, str(record))
        self.assertEqual(record["tokens"], sum(e["tokens"] for e in record["events"]))

    async def test_observer_failure_does_not_break_chat(self):
        model = AsyncMock()
        model.system_prompt = Mock(return_value="")
        model.complete.return_value = FINAL
        store = Mock()
        store.save_run.side_effect = OSError("storage unavailable")
        runner = AgentRunner(model, Mock(), store=store)
        with self.assertLogs("feiyu.application.monitor", "ERROR"):
            self.assertEqual(await runner.run(MSG, Settings(), []), "ok")
        self.assertFalse(runner.active)
