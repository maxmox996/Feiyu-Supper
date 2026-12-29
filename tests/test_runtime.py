import asyncio
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from feiyu.application.agent_tools import Arguments, Tool
from feiyu.application.errors import ModelError, TransientModelError
from feiyu.application.runtime import AgentRunner, Limits
from feiyu.core.message import IncomingMessage
from feiyu.core.settings import Settings


MSG = IncomingMessage("1", "2", "3", "4", "hello", True, False)
FINAL = ({"content": "ok"}, 10)


def request(count=1, arguments="{}"):
    return ({"tool_calls": [{"id": str(i), "type": "function", "function": {
        "name": "test", "arguments": arguments}} for i in range(count)]}, 10)


class RuntimeTests(IsolatedAsyncioTestCase):
    def make(self, responses, allowed=True, safe=False, **limits):
        self.model = AsyncMock()
        self.model.system_prompt = Mock(return_value='system')
        self.model.complete.side_effect = responses
        self.handler = AsyncMock(return_value="result")
        tool = Tool("test", Arguments, self.handler, lambda m: allowed, safe)
        self.runner = AgentRunner(self.model, Mock(), Limits(**limits), {"test": tool})
        return self.runner.run(MSG, Settings(), [])

    async def test_permissions_and_invalid_arguments(self):
        for allowed, args in [(False, "{}"), (True, '{"bad":1}')]:
            self.assertEqual(await self.make([request(arguments=args), FINAL], allowed), "ok")
            self.handler.assert_not_awaited()
            _, messages, schemas, _ = self.model.complete.await_args.args
            self.assertEqual(bool(schemas), allowed)
            self.assertEqual(messages[-1]["role"], "tool")

    async def test_limits_prevent_execution(self):
        for limits in [dict(rounds=1), dict(batch=1), dict(tools=1), dict(tokens=1)]:
            with self.assertRaises(ModelError):
                await self.make([request(2)], **limits)
            self.handler.assert_not_awaited()
            self.assertFalse(self.runner.active)
        with self.assertRaisesRegex(ModelError, "重复"):
            await self.make([request()] * 3)
        self.assertEqual(self.handler.await_count, 2)

    async def test_retry_classification(self):
        self.assertEqual(await self.make([TransientModelError("retry"), FINAL]), "ok")
        with self.assertRaises(ModelError):
            await self.make([ModelError("fail"), FINAL])
        self.assertEqual(self.model.complete.await_count, 1)
        for safe in (True, False):
            job = self.make([request(), FINAL], safe=safe)
            self.handler.side_effect = [ConnectionError(), "ok"]
            await job
            self.assertEqual(self.handler.await_count, 2 if safe else 1)

    async def test_timeout_layers(self):
        async def blocked(*args):
            await asyncio.Event().wait()
        for limits in [dict(deadline=.02), dict(model_timeout=.02, retries=0)]:
            with self.assertRaisesRegex(ModelError, "超时"):
                await self.make(blocked, **limits)
            self.assertFalse(self.runner.active)
        job = self.make([request(), FINAL], tool_timeout=.02)
        self.handler.side_effect = blocked
        self.assertEqual(await job, "ok")
        self.assertIn("超时", self.model.complete.await_args.args[1][-1]["content"])

    async def test_control_permission_and_concurrency(self):
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def blocked(*args):
            entered.set()
            await gate.wait()
            return FINAL

        first = asyncio.create_task(self.make(blocked, models=1))
        await asyncio.wait_for(entered.wait(), 1)
        other = replace(MSG, group_id="5")
        second = asyncio.create_task(self.runner.run(other, Settings(), []))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(self.model.complete.await_count, 1)
        stop = replace(MSG, sender_id="8", text="/stop")
        self.assertIn("仅", self.runner.control(stop))
        self.assertIn("取消", self.runner.control(replace(stop, may_reset=True)))
        self.assertIsNone(await first)
        gate.set()
        self.assertEqual(await second, "ok")
        self.assertFalse(self.runner.active)

    async def test_budget_and_history_trimming(self):
        await self.make([FINAL], tokens=2000)
        self.model.complete.side_effect = [FINAL]
        history = [{"role": "user", "content": "旧" * 1000},
                   {"role": "assistant", "content": "old"}]
        await self.runner.run(MSG, Settings(), history)
        self.assertEqual([m["role"] for m in self.model.complete.await_args.args[1]],
                         ["system", "user"])
        self.assertEqual(len(history), 2)
        with self.assertRaisesRegex(ModelError, "Token"):
            await self.make([(FINAL[0], 32001)])

    async def test_failed_retry_and_disconnect_cleanup(self):
        with self.assertRaises(TransientModelError):
            await self.make([TransientModelError("retry")] * 2, retries=1)
        self.assertEqual(self.model.complete.await_count, 2)
        waiting = asyncio.Event()

        async def blocked(*args):
            waiting.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.make(blocked))
        await asyncio.wait_for(waiting.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.runner.active)
