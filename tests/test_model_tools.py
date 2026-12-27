import json
import unittest

import httpx

from feiyu.application.errors import ModelError, TransientModelError
from feiyu.core.settings import Settings
from feiyu.infrastructure.model.openai_compatible import OpenAICompatibleChatModel


class ModelToolTests(unittest.IsolatedAsyncioTestCase):
    def settings(self) -> Settings:
        return Settings(
            model_base_url="https://model.example/v1",
            model_name="test-model",
            system_prompt="测试系统提示",
        )

    async def model_for(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return OpenAICompatibleChatModel(client, "test-key", timeout=1)

    async def test_complete_sends_native_tools_and_returns_assistant_message_and_usage(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": "{\"q\":\"tea\"}"},
                        }],
                    },
                }],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
            })

        model = await self.model_for(handler)
        messages = [
            {"role": "system", "content": "Do the lookup."},
            {"role": "user", "content": "Find tea."},
        ]
        tools = [{
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Search the catalog",
                "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            },
        }]

        message, total_tokens = await model.complete(self.settings(), messages, tools, 128)

        self.assertEqual(total_tokens, 16)
        self.assertEqual(message["role"], "assistant")
        self.assertIsNone(message["content"])
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "lookup")
        self.assertEqual(requests[0].headers["authorization"], "Bearer test-key")
        body = json.loads(requests[0].content)
        self.assertEqual(body["messages"], messages)
        self.assertEqual(body["tools"], tools)
        self.assertEqual(body["max_tokens"], 128)
        self.assertFalse(body["stream"])

    async def test_reply_keeps_text_chat_compatibility(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "  好的。  "}}],
            })

        model = await self.model_for(handler)
        reply = await model.reply(
            self.settings(), "当前问题", [{"role": "user", "content": "前文"}],
        )

        self.assertEqual(reply, "好的。")
        body = json.loads(requests[0].content)
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "测试系统提示"},
            {"role": "user", "content": "前文"},
            {"role": "user", "content": "当前问题"},
        ])
        self.assertNotIn("tools", body)
        self.assertNotIn("max_tokens", body)

    async def test_missing_usage_defaults_to_zero(self):
        model = await self.model_for(lambda request: httpx.Response(200, json={
            "choices": [{"message": {"content": "done"}}],
        }))
        message, total_tokens = await model.complete(
            self.settings(), [{"role": "user", "content": "hello"}],
        )
        self.assertEqual(message["role"], "assistant")
        self.assertEqual(total_tokens, 0)

    async def test_rate_limit_is_transient_and_uses_retry_after(self):
        model = await self.model_for(lambda request: httpx.Response(
            429, headers={"Retry-After": "2.5"}, json={"error": {"message": "private detail"}},
        ))
        with self.assertRaises(TransientModelError) as raised:
            await model.complete(self.settings(), [{"role": "user", "content": "hello"}])
        self.assertEqual(raised.exception.retry_after, 2.5)
        self.assertNotIn("private detail", str(raised.exception))
        self.assertIsInstance(raised.exception, ModelError)

    async def test_timeout_is_transient(self):
        def handler(request):
            raise httpx.ReadTimeout("provider detail", request=request)

        model = await self.model_for(handler)
        with self.assertRaises(TransientModelError) as raised:
            await model.complete(self.settings(), [{"role": "user", "content": "hello"}])
        self.assertEqual(raised.exception.retry_after, 0)
        self.assertNotIn("provider detail", str(raised.exception))

    async def test_invalid_response_is_a_model_error(self):
        model = await self.model_for(lambda request: httpx.Response(200, json={"choices": []}))
        with self.assertRaisesRegex(ModelError, "模型返回格式无效"):
            await model.complete(self.settings(), [{"role": "user", "content": "hello"}])


if __name__ == "__main__":
    unittest.main()
