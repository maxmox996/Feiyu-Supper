from collections.abc import Sequence
from typing import Any, Protocol

from ...core.message import IncomingMessage
from ...core.settings import Settings


class StorePort(Protocol):
    def load_settings(self) -> Settings: ...

    def save_settings(self, settings: Settings) -> None: ...

    def history(self, session_key: str, limit: int) -> list[dict[str, str]]: ...

    def remember(self, session_key: str, question: str, reply: str, limit: int) -> None: ...

    def reset(self, session_key: str) -> None: ...

    def log(self, source: str, level: str, detail: str) -> None: ...

    def activity(self) -> list[dict[str, Any]]: ...


class ChatModelPort(Protocol):
    async def reply(
        self,
        settings: Settings,
        prompt: str,
        history: Sequence[dict[str, str]] = (),
    ) -> str: ...


class ReplyPort(Protocol):
    async def send_text(self, message: IncomingMessage, text: str) -> None: ...


class ConnectionStatusPort(Protocol):
    def status(self) -> dict[str, Any]: ...
