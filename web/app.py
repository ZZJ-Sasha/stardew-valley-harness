"""仅供本机网页使用的面板接口。"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from game.adapter import AdapterError, StarDojoAdapter
from runtime import paths
from runtime.errors import StopRun
from web.panel import Panel
from web.progress import friendly

STATIC = Path(__file__).parent / "static"
HOST = "127.0.0.1:10784"


class TaskText(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=200)
    version: str | None = Field(None, max_length=64)


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=1, max_length=100)
    decision: Literal["execute", "stock", "purchase"] = "execute"
    choice: int | None = None


def create_app(game=None, root=None):
    if root is None:
        root = paths.RUNS
    panel = Panel(game if game is not None else StarDojoAdapter(), root)

    @asynccontextmanager
    async def lifespan(_):
        yield
        panel.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.panel = panel

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        headers = request.headers
        external = (headers.get("origin", "http://" + HOST) != "http://" + HOST
                    or headers.get("sec-fetch-site", "none") not in ("same-origin", "none"))
        if (headers.get("host") != HOST or (external and request.url.path.startswith("/api/"))
                or (request.method == "POST" and headers.get("content-type", "").split(";")[0] != "application/json")):
            return JSONResponse({"detail": "请通过本机面板操作。"}, status_code=403)
        response = await call_next(request)
        art = request.url.path.startswith("/static/") and request.url.path.endswith(".svg")
        response.headers.update({"Cache-Control": "private, max-age=300" if art else "no-store",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"})
        return response

    @app.exception_handler(StopRun)
    @app.exception_handler(AdapterError)
    async def unavailable(_, exc):
        return JSONResponse({"detail": friendly(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        return JSONResponse({"detail": "请检查任务内容，最多输入 200 字。"}, status_code=422)

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def scene():
        return panel.read()

    @app.get("/api/tasks/current")
    def current():
        return {"task": panel.current()}

    @app.post("/api/tasks/prepare")
    def prepare(payload: TaskText):
        return panel.plan(payload.text, payload.version)

    @app.post("/api/tasks", status_code=202)
    def start(payload: Submission):
        return panel.start(**payload.model_dump())

    @app.post("/api/tasks/resume", status_code=202)
    def resume(payload: Submission):
        return panel.start(**payload.model_dump(), resume=True)

    @app.post("/api/tasks/{task_id}/stop")
    def stop(task_id: str):
        return panel.stop(task_id)

    app.mount("/static", StaticFiles(directory=STATIC))
    return app
