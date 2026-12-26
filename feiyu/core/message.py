from dataclasses import dataclass


MAX_MESSAGE_LENGTH = 4000


@dataclass(frozen=True)
class IncomingMessage:
    bot_id: str
    sender_id: str
    group_id: str | None
    message_id: str | None
    text: str
    mentioned_bot: bool
    may_reset: bool

    @property
    def session_key(self) -> str:
        if self.group_id:
            return f"{self.bot_id}:group:{self.group_id}"
        return f"{self.bot_id}:private:{self.sender_id}"
