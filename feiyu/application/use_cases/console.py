from datetime import datetime, timezone
from time import monotonic

from ...core.settings import Settings
from ..errors import ModelError
from ..ports import ChatModelPort, ConnectionStatusPort, StorePort


class ConsoleService:
    def __init__(
        self,
        store: StorePort,
        model: ChatModelPort,
        connection_status: ConnectionStatusPort,
        model_key_set: bool,
    ):
        self.store = store
        self.model = model
        self.connection_status = connection_status
        self.model_key_set = model_key_set
        self.trial: dict | None = None

    def overview(self, version: str, ws_path: str) -> dict:
        return {
            "version": version,
            "connection": self.connection_status.status(),
            "settings": self.store.load_settings().model_dump(),
            "model_key_set": self.model_key_set,
            "trial": self.trial,
            "events": self.store.activity(),
            "ws_path": ws_path,
        }

    def load_settings(self) -> Settings:
        return self.store.load_settings()

    def save_settings(self, settings: Settings) -> Settings:
        previous = self.store.load_settings()
        self.store.save_settings(settings)
        if (
            previous.model_base_url != settings.model_base_url
            or previous.model_name != settings.model_name
            or previous.system_prompt != settings.system_prompt
        ):
            self.trial = None
        self.store.log("system", "info", "已保存模型与消息配置")
        return settings

    async def test_model(self, prompt: str) -> dict:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("请输入试聊消息")
        settings = self.store.load_settings()
        started = monotonic()
        try:
            reply = await self.model.reply(settings, prompt)
        except ModelError as exc:
            self.store.log("model", "error", f"试聊失败 · {exc}")
            if settings == self.store.load_settings():
                self.trial = {"ok": False, "detail": str(exc)}
            raise

        result = {
            "ok": True,
            "elapsed_ms": round((monotonic() - started) * 1000),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if settings == self.store.load_settings():
            self.trial = result
        self.store.log("model", "info", f"试聊成功 · {result['elapsed_ms']} ms")
        return {"reply": reply, **result}
