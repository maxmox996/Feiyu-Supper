from .message import IncomingMessage
from .settings import Settings


def accepts_message(message: IncomingMessage, settings: Settings) -> bool:
    if message.group_id:
        return message.group_id in settings.group_ids and message.mentioned_bot
    return settings.private_enabled
