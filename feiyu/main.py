from contextlib import asynccontextmanager

from fastapi import FastAPI
import httpx

from .presentation.onebot.adapter import OneBotAdapter
from .presentation.web.routes import register_routes
from .application.use_cases.console import ConsoleService
from .application.use_cases.messaging import MessageService
from .config import BOT_NAME, Runtime, VERSION
from .infrastructure.model.openai_compatible import OpenAICompatibleChatModel
from .infrastructure.sqlite.store import SQLiteStore


def create_app(runtime: Runtime | None = None, model_transport=None) -> FastAPI:
    runtime = runtime or Runtime.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        runtime.validate()
        store = SQLiteStore(runtime.database)
        store.initialize()
        store.log("system", "info", "肥鱼 Super 服务已启动")
        async with httpx.AsyncClient(transport=model_transport, follow_redirects=False) as client:
            model = OpenAICompatibleChatModel(client, runtime.model_api_key, runtime.model_timeout)
            messages = MessageService(store, model)
            onebot = OneBotAdapter(store, messages, runtime.onebot_token, runtime.action_timeout)
            console = ConsoleService(store, model, onebot, bool(runtime.model_api_key))
            app.state.onebot_adapter = onebot
            app.state.console_service = console
            yield

    app = FastAPI(
        title=BOT_NAME,
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    register_routes(app, runtime)
    return app


app = create_app()
