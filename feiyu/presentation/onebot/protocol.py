from dataclasses import dataclass
import re

from ...core.message import IncomingMessage


CQ_CODE = re.compile(r"\[CQ:([a-zA-Z0-9_]+)((?:,[^\]\r\n]*)?)\]")


def account_id(value) -> str | None:
    if isinstance(value, (int, str)) and not isinstance(value, bool):
        value = str(value)
        if 1 <= len(value) <= 20 and value.isascii() and value.isdecimal() and value[0] != "0":
            return value
    return None


def extract_text(payload, bot_id: str) -> tuple[str, bool]:
    parts = []
    mentioned = False
    if isinstance(payload, list):
        for segment in payload:
            if not isinstance(segment, dict) or not isinstance(segment.get("data"), dict):
                continue
            data = segment["data"]
            if segment.get("type") == "text" and isinstance(data.get("text"), str):
                parts.append(data["text"])
            elif segment.get("type") == "at" and account_id(data.get("qq")) == bot_id:
                mentioned = True
        return "".join(parts).strip(), mentioned

    if isinstance(payload, str):
        last = 0
        for match in CQ_CODE.finditer(payload):
            parts.append(payload[last:match.start()])
            fields = dict(part.split("=", 1) for part in match[2].split(",") if "=" in part)
            if match[1] == "at" and fields.get("qq") == bot_id:
                mentioned = True
            last = match.end()
        parts.append(payload[last:])
        text = "".join(parts).replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")
        return text.strip(), mentioned
    return "", False


def parse_message(event: dict, bot_id: str) -> IncomingMessage | None:
    if event.get("post_type") != "message":
        return None
    kind = event.get("message_type")
    if kind not in ("private", "group"):
        return None
    sender_id = account_id(event.get("user_id"))
    if not sender_id or sender_id == bot_id:
        return None

    payload = event.get("message")
    if payload is None:
        payload = event.get("raw_message")
    text, mentioned = extract_text(payload, bot_id)
    if not text:
        return None
    group_id = None
    if kind == "group":
        group_id = account_id(event.get("group_id"))
        if group_id is None:
            return None

    sender = event.get("sender")
    role = sender.get("role") if isinstance(sender, dict) else None
    message_id = event.get("message_id")
    if type(message_id) not in (int, str):
        message_id = None
    return IncomingMessage(
        bot_id=bot_id,
        sender_id=sender_id,
        group_id=group_id,
        message_id=str(message_id) if message_id is not None else None,
        text=text,
        mentioned_bot=mentioned,
        may_reset=not group_id or role in ("owner", "admin"),
    )
