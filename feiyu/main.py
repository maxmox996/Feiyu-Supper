import asyncio
from pathlib import Path
from .application.plugins import PluginManager
from contextlib import asynccontextmanager

from fastapi import FastAPI
import httpx

from .presentation.onebot.adapter import OneBotAdapter
from .presentation.web.routes import register_routes
from .application.monitor import RunMonitor
from .application.jobs import JobScheduler
from .application.use_cases.console import ConsoleService
from .application.use_cases.messaging import MessageService
from .config import BOT_NAME, Runtime, VERSION
from .infrastructure.model.openai_compatible import OpenAICompatibleChatModel
from .infrastructure.sqlite.store import SQLiteStore


def create_app(runtime: Runtime | None = None, model_transport=None, plugin_root=None) -> FastAPI:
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
            app.state.run_monitor = RunMonitor(messages.runner, store)
            app.state.onebot_adapter = onebot
            app.state.console_service = console
            jobs = JobScheduler(messages.runner, store, lambda: onebot.connection)
            app.state.jobs = messages.jobs = jobs
            app.state.run_monitor.jobs = jobs
            plugins = PluginManager(Path(plugin_root or "plugins"), store, messages.runner,
                                    {"agent": messages.runner, "model": model, "jobs": jobs})
            app.state.plugins = messages.plugins = plugins
            await plugins.scan()
            scheduler = asyncio.create_task(jobs.serve())
            try:
                yield
            finally:
                scheduler.cancel()
                await asyncio.gather(scheduler, return_exceptions=True)
                await plugins.close()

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
