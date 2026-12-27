"""Only explicitly registered tools can run. Handlers receive validated arguments."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field

from ..core.message import IncomingMessage


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ClockArgs(Arguments):
    utc_offset: int = Field(default=8, ge=-12, le=14, description="UTC 偏移小时，默认北京时间")


async def current_time(args: ClockArgs) -> str:
    return datetime.now(timezone(timedelta(hours=args.utc_offset))).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[Arguments]
    handler: Callable[..., Awaitable[str]]
    allowed: Callable[[IncomingMessage], bool]
    retry_safe: bool = False
    requires_confirmation: bool = False

    def schema(self, name: str) -> dict:
        return {"type": "function", "function": {
            "name": name, "description": self.description,
            "parameters": self.arguments.model_json_schema(),
        }}


DEFAULT_TOOLS = {
    "get_current_time": Tool("查询当前日期和时间", ClockArgs, current_time,
                             lambda message: True, retry_safe=True),
}
