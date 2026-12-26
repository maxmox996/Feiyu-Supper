from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator


class Settings(BaseModel):
    model_base_url: str = Field(default="", max_length=500)
    model_name: str = Field(default="", max_length=150)
    system_prompt: str = Field(
        default="你是肥鱼 Super。请用清晰、自然的中文回答问题。",
        max_length=5000,
    )
    pet_enabled: bool = False
    private_enabled: bool = True
    group_ids: list[str] = Field(default_factory=list, max_length=100)
    history_turns: int = Field(default=8, ge=1, le=20)

    @field_validator("model_base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            return ""
        if any(c.isspace() for c in value):
            raise ValueError("API 地址不能含有空格")
        parts = urlsplit(value)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.path.endswith("/chat/completions")
        ):
            raise ValueError("请填写 HTTP(S) API 根地址，例如 https://api.openai.com/v1")
        # Accessing port also rejects an invalid or out-of-range port.
        if parts.port == 0:
            raise ValueError("API 地址的端口无效")
        return value

    @field_validator("model_name", "system_prompt")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("group_ids")
    @classmethod
    def validate_groups(cls, values: list[str]) -> list[str]:
        groups = dict.fromkeys(value.strip() for value in values)
        if any(
            not 1 <= len(value) <= 20 or not value.isascii() or not value.isdecimal()
            or value.startswith("0")
            for value in groups
        ):
            raise ValueError("群号需使用正整数")
        return list(groups)

    @property
    def model_ready(self) -> bool:
        return bool(self.model_base_url and self.model_name)
