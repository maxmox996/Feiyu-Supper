import asyncio
import json
import threading
import unittest

import httpx
import test_mvp as base


class AgentIntegrationTests(unittest.TestCase):
    setUp = base.MVPTests.setUp
    client = base.MVPTests.client
    login = base.MVPTests.login
    configure = base.MVPTests.configure
    send_and_ack = base.MVPTests.send_and_ack

    async def fake_model(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        text = body["messages"][-1]["content"]
        message = {"role": "assistant", "content": "success"}
        if text == "time":
            message.update(content=None, tool_calls=[{
                "id": "c1", "type": "function",
                "function": {"name": "get_current_time", "arguments": "{}"},
            }])
        elif text == "block":
            self.started.set()
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        return httpx.Response(200, json={"choices": [{"message": message}]})

    def test_round_trip(self):
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                self.send_and_ack(socket, base.event(1, "time"), expected="success")
                self.send_and_ack(socket, base.event(2, "next"), expected="success")
        tool = self.requests[1]["messages"][-1]
        self.assertEqual(tool["tool_call_id"], "c1")
        self.assertTrue(tool["content"].endswith("+08:00"))
        self.assertEqual([m["role"] for m in self.requests[2]["messages"]],
                         ["system", "user", "assistant", "user"])

    def test_control_bypasses_lane_and_next_message_runs(self):
        self.started = threading.Event()
        self.cancelled = threading.Event()
        with self.client() as client:
            self.configure(client)
            with client.websocket_connect(base.WS_PATH, headers=base.ONEBOT_HEADERS) as socket:
                socket.send_json(base.event(1, "block"))
                self.assertTrue(self.started.wait(2))
                for i, cmd, expected in [(2, "/status", "运行中"), (3, "/stop", "取消")]:
                    socket.send_json(base.event(i, cmd))
                    action = socket.receive_json()
                    self.assertIn(expected, action["params"]["message"][0]["data"]["text"])
                    socket.send_json({"echo": action["echo"], "status": "ok", "retcode": 0})
                self.assertTrue(self.cancelled.wait(2))
                self.send_and_ack(socket, base.event(4, "next"), expected="success")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.requests[-1]["messages"]), 2)
