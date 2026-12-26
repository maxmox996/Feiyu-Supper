from dataclasses import dataclass, field
from pathlib import Path
import os

from .core.settings import Settings


WS_PATH = "/onebot/v11/ws"
BOT_NAME = "肥鱼 Super"
VERSION = "0.1.0"


@dataclass(frozen=True)
class Runtime:
    admin_token: str = field(repr=False)
    onebot_token: str = field(repr=False)
    model_api_key: str = field(repr=False)
    database: Path
    model_timeout: float = 35.0
    action_timeout: float = 10.0

    @classmethod
    def from_env(cls):
        return cls(
            admin_token=os.getenv("FEIYU_ADMIN_TOKEN", "").strip(),
            onebot_token=os.getenv("FEIYU_ONEBOT_TOKEN", "").strip(),
            model_api_key=os.getenv("FEIYU_MODEL_API_KEY", "").strip(),
            database=Path(os.getenv("FEIYU_DB_PATH", "data/feiyu.sqlite3")),
        )

    def validate(self):
        for name, value in (
            ("FEIYU_ADMIN_TOKEN", self.admin_token),
            ("FEIYU_ONEBOT_TOKEN", self.onebot_token),
        ):
            if len(value) < 16 or not value.isascii() or any(c.isspace() for c in value):
                raise RuntimeError(f"{name} 需使用至少 16 个无空格的 ASCII 字符")
        if self.admin_token == self.onebot_token:
            raise RuntimeError("管理后台和 OneBot 需要使用不同的 Token")
