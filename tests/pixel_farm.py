"""Pixel 专用模拟农场。只接受转发到 10785 的本机面板请求，退出进程即清空。"""

import argparse
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import uvicorn
from fastapi import Request
from fastapi.responses import HTMLResponse, Response

from agent.runners import care, production, watering
from tests.test_batch import reply as water_reply
from tests.test_care_runner import MixedFarm
from tests.test_care_runner import reply as care_reply
from tests.test_journey import JourneyFarm
from tests.test_production_runner import reply as plant_reply
from web.app import STATIC, create_app


class PixelFarm(JourneyFarm):
    """V6 行程和种植夹具加上采收能力，商店等待期间允许随时请求停止。"""

    def __init__(self, wait_seconds):
        super().__init__()
        self.remaining = wait_seconds

    def wait_open(self):
        # 导航执行器每 3 秒请求一次推进，在每轮边界检查停止。
        self.remaining -= 3
        if self.remaining <= 0:
            super().wait_open()

    # 仅复用采收辅助方法。V4 的浇水夹具会拒绝按数量给干燥的成熟株浇水。
    _crop = MixedFarm._crop

    def harvest_with_scythe(self, x, y, seed, *, v5):
        if not v5:
            raise AssertionError("缺少 V5 地块校验")
        tile = self._target(x, y, "47")
        MixedFarm._harvest(self, x, y, seed, "scythe")
        tile.update(seed_id=None, occupied=False, plantable=True)


@contextmanager
def simulated_panel(wait_seconds=20):
    with ExitStack() as stack:
        for module, reply in ((production, plant_reply), (watering, water_reply), (care, care_reply)):
            model = Mock(complete=Mock(side_effect=reply))
            stack.enter_context(patch.object(module, "Bailian", return_value=model))
        stack.enter_context(patch("agent.llm.bailian.project_key", side_effect=AssertionError("禁止真实模型")))
        root = Path(stack.enter_context(TemporaryDirectory(prefix="pixel-farm-")))
        app = create_app(PixelFarm(wait_seconds), root)

        # 转发切换后，旧模拟页面不能对真实面板发指令，反向也一样。
        @app.middleware("http")
        async def isolate(request: Request, call_next):
            path = request.scope["path"]
            if path in ("/", "/static/index.html"):
                request.scope["path"] = "/mock/home"
            elif path.startswith("/mock/api/"):
                request.scope["path"] = path.removeprefix("/mock")
            elif path.startswith("/api/"):
                return Response(status_code=404)
            response = await call_next(request)
            response.headers["X-Pixel-Farm"] = "simulated"
            return response

        @app.get("/mock/home")
        def home():
            html = (STATIC / "index.html").read_text(encoding="utf-8")
            html = html.replace("<head>", '<head><meta name="pixel-farm" content="simulated">')
            html = html.replace("农场小助手</title>", "农场小助手 · 模拟农场</title>")
            html = html.replace("农场小助手</h1>", "模拟农场</h1>")
            if "/static/panel.js" not in html:
                raise RuntimeError("面板入口有变，请更新模拟页的脚本路径")
            return HTMLResponse(html.replace("/static/panel.js", "/mock/panel.js"))

        @app.get("/mock/panel.js")
        def script():
            js = (STATIC / "panel.js").read_text(encoding="utf-8")
            if js.count('"/api/"') != 1:
                raise RuntimeError("面板接口有变，请更新模拟页的请求路径")
            return Response(js.replace('"/api/"', '"/mock/api/"'), media_type="text/javascript")

        yield app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait-seconds", type=int, default=20, help="模拟开店等待时间，按 3 秒轮询")
    args = parser.parse_args()
    if not 0 <= args.wait_seconds <= 180:
        parser.error("--wait-seconds 应在 0 到 180 之间")
    with simulated_panel(args.wait_seconds) as app:
        uvicorn.run(app, host="127.0.0.1", port=10785, access_log=False)


if __name__ == "__main__":
    main()
