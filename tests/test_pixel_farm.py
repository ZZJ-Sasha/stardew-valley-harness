"""验证模拟与真实面板隔离、V6 采收及采购停止续作。"""

from contextlib import ExitStack
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent.skills import base, navigation, shopping, watering
from tests.pixel_farm import simulated_panel
from web.app import HOST


class PixelFarmTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        # 只替换技能模块内的时钟，HTTP 服务与工作线程仍按实际时间运行。
        clock = SimpleNamespace(monotonic=monotonic, sleep=lambda _: None)
        for module in (base, navigation, shopping, watering):
            stack.enter_context(patch.object(module, "time", clock))
        stack.enter_context(patch("builtins.print"))
        stack.enter_context(patch("web.app.StarDojoAdapter", side_effect=AssertionError("禁止连接真实游戏")))
        app = stack.enter_context(simulated_panel())
        self.panel = app.state.panel
        self.client = stack.enter_context(TestClient(app, base_url="http://" + HOST))

    def test_simulation_has_its_own_api_and_preserves_origin_check(self):
        home = self.client.get("/")
        self.assertEqual(home.headers["X-Pixel-Farm"], "simulated")
        self.assertIn("模拟农场</h1>", home.text)
        self.assertIn("/mock/panel.js", home.text)
        script = self.client.get("/mock/panel.js").text
        self.assertIn('"/mock/api/"', script)
        self.assertNotIn('"/api/"', script)
        self.assertEqual(self.client.get("/api/state").status_code, 404)
        self.assertEqual(self.client.get("/mock/api/state").json()["money"], 500)
        for headers in ({"Host": "127.0.0.1:10785"}, {"Origin": "http://example.org"}):
            self.assertEqual(self.client.get("/mock/api/state", headers=headers).status_code, 403)

    def start(self, text, decision="execute", resume=False):
        proposal = self.client.post("/mock/api/tasks/prepare", json={"text": text})
        self.assertEqual(proposal.status_code, 200, proposal.text)
        path = "/mock/api/tasks/resume" if resume else "/mock/api/tasks"
        result = self.client.post(path, json={"token": proposal.json()["token"], "decision": decision})
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()["id"]

    def finished(self, status):
        self.panel.worker.join(5)
        result = self.client.get("/mock/api/tasks/current").json()["task"]
        self.assertEqual(result["status"], status, result)
        return result

    def test_v6_care_and_temporary_storage(self):
        root = self.panel.root
        self.start("成熟的收获，缺水的浇水")
        result = self.finished("success")
        self.assertEqual((result["harvested"], result["watered"], result["money"]), (1, 5, 500))
        self.assertTrue((root / "session.sqlite3").exists())

    def test_numbered_watering_includes_dry_mature_crop(self):
        self.start("浇6株作物")
        result = self.finished("success")
        self.assertEqual((result["watered"], result["water"]), (6, 34))

    def test_inventory_does_not_start_shop_trip(self):
        self.start("帮我种五格防风草", "stock")
        result = self.finished("partial")
        self.assertEqual((result["resolved"], result["money"], result["location"]), (2, 500, "Farm"))

    def test_stop_at_shop_and_resume_purchase(self):
        reached, release = Event(), Event()
        wait = self.panel.game.wait_open

        def blocked():
            reached.set()
            release.wait(5)
            wait()

        with patch.object(self.panel.game, "wait_open", blocked):
            try:
                job = self.start("种五格防风草", "purchase")
                self.assertTrue(reached.wait(5))
                response = self.client.post(f"/mock/api/tasks/{job}/stop", json={})
                self.assertEqual(response.json()["status"], "stopping")
            finally:
                release.set()
            self.assertEqual(self.finished("stopped")["spent"], 0)
        self.start("继续", "purchase", resume=True)
        result = self.finished("success")
        self.assertEqual((result["spent"], result["resolved"], result["money"]), (60, 5, 440))
