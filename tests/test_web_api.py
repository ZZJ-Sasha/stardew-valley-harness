"""在进程内使用真实路由、工作线程、游戏锁和临时进度库。游戏与模型均为模拟对象。"""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from runtime.errors import StopRun
from runtime.lock import game_lock
from tests.test_journey import JourneyFarm
from tests.test_production_runner import AUTO, LOWER, reply
from web.app import create_app


class PanelApiTests(TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = Path(contexts.enter_context(TemporaryDirectory()))
        self.farm = JourneyFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock()
        self.model.complete.side_effect = reply
        for change in (patch("agent.runners.production.Bailian", return_value=self.model),
                       patch("agent.llm.bailian.project_key", side_effect=AssertionError("禁止使用真实密钥")),
                       patch("time.sleep"), patch("builtins.print")):
            contexts.enter_context(change)
        self.app = create_app(self.game, self.root)
        self.client = contexts.enter_context(TestClient(self.app, base_url="http://127.0.0.1:10784"))

    def scene(self):
        return self.client.get("/api/state").json()

    def current(self):
        return self.client.get("/api/tasks/current").json()["task"]

    def plan(self, text=AUTO):
        response = self.client.post("/api/tasks/prepare", json={"text": text})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def start(self, plan, decision="execute", *, resume=False, status=202):
        url = "/api/tasks/resume" if resume else "/api/tasks"
        response = self.client.post(url, json={"token": plan["token"], "decision": decision})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def finished(self, status="success"):
        worker = self.app.state.panel.worker
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive(), "后台任务没有结束")
        result = self.current()
        self.assertEqual(result["status"], status, result)
        return result

    def test_local_json_requests_only_and_no_config_or_raw_frame(self):
        for headers in ({"origin": "https://example.com"}, {"host": "example.com"},
                        {"sec-fetch-site": "cross-site"}, {"content-type": "text/plain"}):
            with self.subTest(headers=headers):
                r = self.client.post("/api/tasks/prepare", json={"text": AUTO}, headers=headers)
                self.assertEqual(r.status_code, 403)
        for payload in ({"text": AUTO, "purchase": 1}, {"text": "x" * 201}, {"text": None}):
            r = self.client.post("/api/tasks/prepare", json=payload)
            self.assertEqual(r.status_code, 422)
        self.game.observe.assert_not_called()
        scene = self.client.get("/api/state")
        self.assertEqual(scene.headers["cache-control"], "no-store")
        self.assertEqual([scene.json()[k] for k in ("harvest", "thirsty", "available")], [1, 5, 10])
        draft = self.plan()
        self.assertEqual((draft["purchase"], draft["price"], draft["stockFeasible"]), (3, 20, 2))
        self.assertIsNone(self.current())
        for secret in ("LoadId", "Inventory", "ScreenShot", "ALIYUN_API_KEY", "SaveId",
                       self.farm.raw["LoadId"], str(self.root)):
            self.assertNotIn(secret, scene.text + str(draft))
        self.assertFalse(list(self.root.glob("*/events.jsonl")))
        self.assertFalse((self.root / "session.sqlite3").exists())
        self.model.complete.assert_not_called()

    def test_offline_wrong_save_and_busy_cli_do_not_submit(self):
        self.game.observe.side_effect = AdapterError("私有连接参数")
        self.assertFalse(self.scene()["ready"])
        r = self.client.post("/api/tasks/prepare", json={"text": AUTO})
        self.assertEqual(r.status_code, 409)
        self.assertNotIn("私有连接参数", r.text)
        self.game.observe.side_effect = None
        self.game.observe.return_value = {"WorldReady": True, "SaveId": "blocked"}
        self.assertFalse(self.scene()["ready"])
        with game_lock(self.root):
            self.game.reset_mock()
            self.assertFalse(self.scene()["ready"])
            r = self.client.post("/api/tasks/prepare", json={"text": AUTO})
            self.assertEqual(r.status_code, 409)
            self.game.observe.assert_not_called()
        self.assertIsNone(self.current())

    def test_old_tab_cannot_prepare_on_new_load(self):
        version = self.scene()["version"]
        self.farm.raw["LoadId"] = "d" * 32
        response = self.client.post("/api/tasks/prepare", json={"text": "回农场", "version": version})
        self.assertEqual(response.status_code, 409)
        self.assertNotEqual(version, self.scene()["version"])
        self.assertIsNone(self.current())

    def test_expiry_tampering_missing_approval_or_changed_scene(self):
        plan = self.plan()
        with patch("web.panel.monotonic", return_value=float("inf")):
            self.start(plan, "purchase", status=409)
        self.start({"token": "unknown"}, "purchase", status=409)
        self.start(self.plan(), status=409)
        self.start(self.plan("买五颗防风草种子"), "stock", status=409)
        plan = self.plan()
        self.farm.player["Money"] -= 20
        self.start(plan, "purchase", status=409)
        plan = self.plan()
        self.farm.raw["LoadId"] = "c" * 32
        self.start(plan, "purchase", status=409)
        self.assertIsNone(self.current())
        self.game.buy_seed.assert_not_called()
        self.game.travel.assert_not_called()
        self.model.complete.assert_not_called()

    def test_purchase_refresh_and_repeat_do_not_issue_new_actions(self):
        plan = self.plan()
        first = self.start(plan, "purchase")
        result = self.finished()
        self.assertEqual((result["id"], result["bought"], result["spent"], result["money"],
                          result["resolved"], result["location"]), (first["id"], 3, 60, 440, 5, "Farm"))
        self.assertEqual(self.scene()["money"], 440)
        self.assertEqual(self.current()["id"], first["id"])
        self.start(plan, "purchase", status=409)
        repeat = self.plan()
        self.assertEqual((repeat["kind"], repeat["purchase"]), ("repeat", 0))
        self.start(repeat)
        self.assertEqual(self.finished()["spent"], 0)
        self.assertEqual((self.game.buy_seed.call_count, self.game.plant_seed.call_count), (3, 5))
        self.model.complete.assert_called_once()

    def test_reload_after_submission_blocks_actions_and_invalidates_old_job(self):
        def reload_during_plan(request):
            self.farm.raw["LoadId"] = "f" * 32
            return reply(request)

        self.model.complete.side_effect = reload_during_plan
        self.start(self.plan(), "purchase")
        self.assertEqual(self.finished("stopped")["spent"], 0)
        self.game.travel.assert_not_called()
        self.game.buy_seed.assert_not_called()
        self.assertIsNone(self.scene()["resume"])
        self.assertIsNone(self.current())

    def test_inventory_only_reports_confirmed_cells_and_shortage(self):
        self.start(self.plan(), "stock")
        result = self.finished("partial")
        self.assertEqual((result["resolved"], result["expected"], result["spent"], result["money"]),
                         (2, 5, 0, 500))
        self.game.buy_seed.assert_not_called()
        self.game.travel.assert_not_called()

    def test_exact_purchase_stays_in_shop_then_returns(self):
        plan = self.plan("买五颗防风草种子")
        self.assertEqual(plan["purchase"], 5)
        self.start(plan, "purchase")
        result = self.finished()
        self.assertEqual((result["location"], result["bought"], result["spent"]), ("SeedShop", 5, 100))
        scene = self.scene()
        self.assertEqual(scene["seeds"]["472"], 7)
        self.assertEqual(set(scene["actions"]), {"buy", "returning"})
        self.start(self.plan("回农场"))
        self.assertEqual(self.finished()["location"], "Farm")
        self.model.complete.assert_not_called()

    def test_stop_during_purchase_finishes_pending_trade_then_resumes_only_remainder(self):
        entered, release = Event(), Event()

        def buy(seed, price):
            self.farm.buy_seed(seed, price)
            entered.set()
            if not release.wait(10):
                raise AssertionError("超时等待测试释放本次购买")

        self.game.buy_seed.side_effect = buy
        try:
            plan = self.plan()
            job = self.start(plan, "purchase")
            self.assertTrue(entered.wait(10))
            reads = self.game.observe.call_count
            self.assertEqual(self.current()["bought"], 0)
            self.assertEqual(self.scene()["actions"], [])
            self.start(plan, "purchase", status=409)
            self.assertEqual(self.client.post("/api/tasks/prepare", json={"text": LOWER}).status_code, 409)
            self.assertEqual(self.game.observe.call_count, reads)
            with self.assertRaises(StopRun), game_lock(self.root):
                pass
            self.assertEqual(self.client.post("/api/tasks/stale/stop", json={}).status_code, 409)
            stop = self.client.post(f"/api/tasks/{job['id']}/stop", json={})
            self.assertEqual(stop.json()["status"], "stopping")
        finally:
            release.set()
        result = self.finished("stopped")
        self.assertEqual((result["bought"], result["spent"]), (1, 20))
        self.assertEqual(self.scene()["resume"]["bought"], 1)
        self.game.buy_seed.side_effect = None
        self.start(self.plan("继续"), "purchase", status=409)
        self.start(self.plan("继续"), resume=True, status=409)
        resume = self.plan("继续")
        self.assertEqual(resume["purchase"], 2)
        self.start(resume, "purchase", resume=True)
        result = self.finished()
        self.assertEqual((result["bought"], result["spent"], result["resolved"]), (3, 60, 5))
        self.assertEqual(self.game.buy_seed.call_count, 3)
        self.model.complete.assert_called_once()

    def test_stop_after_shop_closed_then_resume_without_charge(self):
        closed, release = Event(), Event()

        def close_shop():
            self.farm.shop_close()
            closed.set()
            if not release.wait(10):
                raise AssertionError("超时等待测试释放商店菜单")

        self.game.shop_close.side_effect = close_shop
        try:
            job = self.start(self.plan(LOWER), "purchase")
            self.assertTrue(closed.wait(10))
            self.assertEqual(self.current()["bought"], 4)
            self.assertEqual(self.client.post(f"/api/tasks/{job['id']}/stop", json={}).status_code, 200)
        finally:
            release.set()
        self.finished("stopped")
        self.assertEqual(self.scene()["resume"]["phase"], "returning")
        resume = self.plan("继续")
        self.assertEqual(resume["purchase"], 0)
        self.start(resume, resume=True)
        result = self.finished()
        self.assertEqual((result["bought"], result["spent"], result["resolved"]), (4, 80, 6))
        self.assertEqual((result["money"], result["water"], result["stamina"]), (420, 35, 248))
        self.assertEqual(self.game.buy_seed.call_count, 4)
        self.game.shop_open.assert_called_once()
        self.model.complete.assert_called_once()

    def test_lost_receipt_blocks_both_retry_and_resume(self):
        def lost(seed, price):
            self.farm.buy_seed(seed, price)
            raise RequestTimeout("内部异常，不应发到面板")

        self.game.buy_seed.side_effect = lost
        self.start(self.plan(), "purchase")
        result = self.finished("stopped")
        self.assertEqual(result["bought"], 0)
        self.assertNotIn("内部异常", result["reason"])
        self.assertFalse(self.scene()["ready"])
        for text in ("继续", AUTO, "回农场"):
            r = self.client.post("/api/tasks/prepare", json={"text": text})
            self.assertEqual(r.status_code, 409)
        self.game.buy_seed.assert_called_once()
