import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from ...application.errors import ModelError, TransientModelError
from ...application.ports import ChatModelPort
from ...core.settings import Settings


class OpenAICompatibleChatModel(ChatModelPort):
    def __init__(self, client: httpx.AsyncClient, api_key: str, timeout: float):
        self.client = client
        self.api_key = api_key
        self.timeout = timeout

    def system_prompt(self, settings: Settings) -> str:
        return settings.system_prompt

    async def complete(
        self,
        settings: Settings,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
    ) -> tuple[dict[str, Any], int]:
        if not settings.model_ready:
            raise ModelError("请先配置模型地址和模型名称")

        body: dict[str, Any] = {
            "model": settings.model_name,
            "messages": list(messages),
            "stream": False,
        }
        if tools is not None:
            body["tools"] = list(tools)
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

        try:
            async with asyncio.timeout(self.timeout):
                response = await self.client.post(
                    f"{settings.model_base_url}/chat/completions",
                    headers=headers,
                    json=body,
                )
            response.raise_for_status()
        except (httpx.TimeoutException, TimeoutError):
            raise TransientModelError("模型请求超时") from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (408, 425, 429) or status >= 500:
                raise TransientModelError(
                    f"模型服务暂时不可用 (HTTP {status})",
                    self._retry_after(exc.response.headers.get("Retry-After")),
                ) from None
            raise ModelError(f"模型服务返回 HTTP {status}") from None
        except (httpx.InvalidURL, httpx.UnsupportedProtocol):
            raise ModelError("模型地址无效") from None
        except httpx.RequestError:
            raise TransientModelError("无法连接模型服务，请检查 API 地址和网络") from None

        try:
            payload = response.json()
            message = payload["choices"][0]["message"]
        except (ValueError, IndexError, KeyError, TypeError):
            raise ModelError("模型返回格式无效，请检查服务的 Chat Completions 兼容性") from None
        if not isinstance(message, dict):
            raise ModelError("模型返回格式无效，请检查服务的 Chat Completions 兼容性")

        assistant_message = dict(message)
        if assistant_message.get("role", "assistant") != "assistant":
            raise ModelError("模型返回格式无效，请检查服务的 Chat Completions 兼容性")
        assistant_message["role"] = "assistant"
        content = assistant_message.get("content")
        tool_calls = assistant_message.get("tool_calls")
        if content is not None and not isinstance(content, str):
            raise ModelError("模型返回格式无效，请检查服务的 Chat Completions 兼容性")
        if tool_calls is not None:
            if not isinstance(tool_calls, list):
                raise ModelError("工具调用列表无效")
            ids = set()
            for call in tool_calls:
                if not isinstance(call, dict) or call.get("type") != "function":
                    raise ModelError("工具调用类型无效")
                identifier = call.get("id")
                function = call.get("function")
                if (not isinstance(identifier, str) or not identifier.strip() or identifier in ids
                        or not isinstance(function, dict)
                        or not isinstance(function.get("name"), str) or not function["name"].strip()
                        or not isinstance(function.get("arguments"), str)):
                    raise ModelError("工具调用格式无效")
                ids.add(identifier)
        if content is None and not tool_calls:
            raise ModelError("模型返回格式无效，请检查服务的 Chat Completions 兼容性")
        if content is not None and not content.strip() and not tool_calls:
            raise ModelError("模型返回了空文本")

        usage = payload.get("usage")
        total_tokens = usage.get("total_tokens", 0) if isinstance(usage, dict) else 0
        if not isinstance(total_tokens, int) or isinstance(total_tokens, bool) or total_tokens < 0:
            total_tokens = 0
        return assistant_message, total_tokens

    @staticmethod
    def _retry_after(value: str | None) -> float:
        if not value:
            return 0
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0

    async def reply(
        self,
        settings: Settings,
        prompt: str,
        history: Sequence[dict[str, str]] = (),
    ) -> str:
        messages = list(history)
        if self.system_prompt(settings):
            messages.insert(0, {"role": "system", "content": self.system_prompt(settings)})
        messages.append({"role": "user", "content": prompt})
        assistant_message, _ = await self.complete(settings, messages)
        reply = assistant_message.get("content")
        if not isinstance(reply, str) or not reply.strip():
            raise ModelError("模型返回了空文本")
        return reply.strip()
