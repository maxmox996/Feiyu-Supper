import hashlib
import hmac
from pathlib import Path
import time

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ...application.errors import ModelError
from ...config import Runtime, VERSION, WS_PATH
from ...core.message import MAX_MESSAGE_LENGTH
from ...core.settings import Settings


STATIC = Path(__file__).parent / "static"
COOKIE_NAME = "feiyu_session"
SESSION_LIFETIME = 12 * 60 * 60


class Login(BaseModel):
    token: str = Field(max_length=1024)


class Trial(BaseModel):
    prompt: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH)


def matches(received: str, expected: str) -> bool:
    return hmac.compare_digest(received.encode(), expected.encode())


def session_signature(token: str, expiration: str) -> str:
    return hmac.new(token.encode(), f"feiyu-session:{expiration}".encode(), hashlib.sha256).hexdigest()


def mutation_header(request: Request):
    if request.headers.get("x-feiyu-request") != "1":
        raise HTTPException(403, "请从控制台发起操作")


def register_routes(app: FastAPI, runtime: Runtime):
    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        issues = exc.errors()
        first = issues[0] if issues else {}
        location = first.get("loc", ())
        field = location[1] if len(location) > 1 else ""
        labels = {
            "model_base_url": "模型 API 地址", "model_name": "模型名称",
            "system_prompt": "系统提示词", "history_turns": "保留轮数",
            "group_ids": "群号", "prompt": "试聊消息",
        }
        message = first.get("msg", "").removeprefix("Value error, ")
        detail = f"{labels[field]}：{message}" if field in labels else "提交的数据格式无效"
        return JSONResponse({"detail": detail}, status_code=422)

    def require_admin(request: Request):
        cookie = request.cookies.get(COOKIE_NAME, "")
        expires, separator, signature = cookie.partition(".")
        if (
            separator and expires.isascii() and expires.isdecimal() and len(expires) <= 12
            and int(expires) > time.time()
            and matches(signature, session_signature(runtime.admin_token, expires))
        ):
            return
        raise HTTPException(401, "请输入管理 Token")

    @app.get("/", include_in_schema=False)
    async def dashboard():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/healthz")
    async def health():
        return {"ok": True}

    @app.post("/api/login", dependencies=[Depends(mutation_header)])
    async def login(body: Login, request: Request, response: Response):
        if not matches(body.token, runtime.admin_token):
            raise HTTPException(401, "管理 Token 不正确")
        expires = str(int(time.time()) + SESSION_LIFETIME)
        response.set_cookie(
            COOKIE_NAME, f"{expires}.{session_signature(runtime.admin_token, expires)}",
            max_age=SESSION_LIFETIME, httponly=True, samesite="strict",
            secure=request.url.scheme == "https",
        )
        return {"ok": True}

    @app.post("/api/logout", dependencies=[Depends(mutation_header)])
    async def logout(response: Response):
        response.delete_cookie(COOKIE_NAME)
        return {"ok": True}

    @app.get("/api/overview", dependencies=[Depends(require_admin)])
    async def overview(request: Request):
        return JSONResponse(
            request.app.state.console_service.overview(VERSION, WS_PATH),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/plugins", dependencies=[Depends(require_admin)])
    async def plugins():
        return app.state.plugins.listing()

    @app.post("/api/plugins/scan", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def scan_plugins():
        await app.state.plugins.scan()
        return app.state.plugins.listing()

    @app.post("/api/plugins/{key}/{action}", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def change_plugin(key: str, action: str):
        try:
            await app.state.plugins.change(key, action)
        except KeyError:
            raise HTTPException(404, "未找到插件")
        except ValueError:
            raise HTTPException(400, "插件状态或操作无效")
        return app.state.plugins.listing()

    @app.get("/api/jobs", dependencies=[Depends(require_admin)])
    def jobs(request: Request):
        rows = request.app.state.jobs.public()
        return JSONResponse({"jobs": rows}, headers={"Cache-Control": "no-store"})

    @app.post("/api/jobs/{job_id}/{action}", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def job_action(job_id: str, action: str, request: Request):
        if not request.app.state.jobs.action(job_id, action):
            raise HTTPException(409, "任务不存在或当前状态不允许该操作")
        return {"ok": True}

    @app.get("/api/runs", dependencies=[Depends(require_admin)])
    async def list_runs(request: Request):
        data = await request.app.state.run_monitor.overview()
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs/{run_id}", dependencies=[Depends(require_admin)])
    async def run_detail(run_id: str, request: Request):
        row = await request.app.state.run_monitor.detail(run_id)
        if row is None:
            raise HTTPException(404, "找不到任务")
        return JSONResponse(row, headers={"Cache-Control": "no-store"})

    @app.post("/api/runs/{run_id}/cancel", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def cancel_run(run_id: str, request: Request):
        if not request.app.state.run_monitor.cancel(run_id):
            raise HTTPException(409, "任务已结束或不在运行中")
        return {"ok": True}

    @app.put("/api/settings", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def update_settings(body: Settings, request: Request):
        return request.app.state.console_service.save_settings(body)

    @app.post("/api/model/test", dependencies=[Depends(require_admin), Depends(mutation_header)])
    async def test_model(body: Trial, request: Request):
        try:
            return await request.app.state.console_service.test_model(body.prompt)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except ModelError as exc:
            settings = request.app.state.console_service.load_settings()
            raise HTTPException(502 if settings.model_ready else 400, str(exc)) from None

    @app.websocket(WS_PATH)
    async def reverse_websocket(socket: WebSocket):
        await socket.app.state.onebot_adapter.serve(socket)
