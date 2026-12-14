"""面板的限额、进度以及协作停止，只接模拟游戏与临时检查点。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from agent.memory.journey import JourneyMemory
from agent.preflight.journey import analyze_journey
from agent.runners.journey import JourneyRunner
from agent.runners.production import ProductionRunner
from game.adapter import StarDojoAdapter
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.test_journey import JourneyFarm
from tests.test_land_skills import ProductionFarm
from tests.test_production_runner import AUTO, LOWER, reply


class PanelJourneyTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("time.sleep", "builtins.print"):
            change = patch(name)
            change.start()
            self.addCleanup(change.stop)
        self.farm = JourneyFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock()
        self.model.complete.side_effect = reply
        self.events = []

    def command(self, text, approval, stop=lambda event: False):
        self.game.reset_mock()
        self.model.reset_mock()
        self.events.clear()
        log = Recorder(self.root, notify=self.events.append, cancelled=lambda: any(map(stop, self.events)))
        return JourneyRunner(self.game, self.model, log, authorize=lambda _: approval).run(text)

    def test_inventory_choice_preserves_original_task_and_duplicate(self):
        offer = analyze_journey(AUTO, self.farm.observe(), self.root)
        self.assertEqual((offer.payable, offer.budget.purchase, offer.budget.feasible), (60, 3, 5))
        self.assertFalse(list(self.root.iterdir()))
        self.command(AUTO, 0)
        self.game.buy_seed.assert_not_called()
        self.game.travel.assert_not_called()
        self.assertEqual(self.game.plant_seed.call_count, 2)
        self.assertEqual(self.events[-1]["status"], "partial")
        repeat = analyze_journey(AUTO, self.farm.observe(), self.root)
        self.assertTrue(repeat.resume)
        self.assertEqual((repeat.previous.text, repeat.previous.phase, repeat.payable), (AUTO, "done", 0))
        self.assertEqual(self.command(AUTO, 60), [])
        self.game.travel.assert_not_called()
        self.model.complete.assert_not_called()
        self.assertEqual(self.events[-1]["status"], "partial")

    def test_missing_confirmation_and_original_spending_limit(self):
        for approval in (None, False, -10):
            with self.subTest(approval=approval), self.assertRaisesRegex(StopRun, "确认"):
                self.command(AUTO, approval)
            self.game.travel.assert_not_called()
            self.model.complete.assert_not_called()
        self.command("种五格防风草，最多花40金", 100)
        self.assertEqual(self.game.buy_seed.call_count, 2)
        self.assertEqual(self.events[-1]["status"], "partial")
        steps = [e for e in self.events if e["event"] == "production_step"]
        self.assertEqual((steps[-1]["resolved"], steps[-1]["expected"]), (4, 5))

    def test_farm_drift_during_model_call_blocks_departure(self):
        def changed(request):
            self.farm.land["B6"]["watered"] = False
            return reply(request)

        self.model.complete.side_effect = changed
        with self.assertRaisesRegex(StopRun, "农田"):
            self.command(AUTO, 60)
        self.game.travel.assert_not_called()
        self.assertFalse((self.root / "session.sqlite3").exists())

    def test_stop_during_wait_rechecks_clock_without_another_wait(self):
        def advance_clock():
            self.farm.raw["GameState"]["Time"] = 810

        self.game.wait_open.side_effect = advance_clock
        with self.assertRaisesRegex(StopRun, "停止"):
            self.command(AUTO, 60, lambda e: e["event"] == "waiting_open" and e["clock"] == 810)
        self.game.wait_open.assert_called_once()
        self.game.shop_open.assert_not_called()
        trip = JourneyMemory(self.root).latest(self.farm.observe())
        self.assertEqual((trip.location, trip.destination), ("Town", None))
        self.game.wait_open.side_effect = None
        self.command("继续", 60)
        self.assertEqual(self.game.buy_seed.call_count, 3)

    def test_stop_while_checking_quote_does_not_buy_or_mark_uncertain(self):
        with self.assertRaisesRegex(StopRun, "停止"):
            self.command(AUTO, 60, lambda e: e.get("phase") == "before_buy_seed")
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.farm.player["Money"], 500)
        trip = JourneyMemory(self.root).latest(self.farm.observe())
        self.assertEqual((trip.phase, trip.bought), ("shopping", 0))
        self.command("继续", 60)
        self.assertEqual(self.game.buy_seed.call_count, 3)

    def test_stop_after_verified_trade_then_approve_only_remainder(self):
        with self.assertRaisesRegex(StopRun, "停止"):
            self.command(AUTO, 60, lambda e: e["event"] == "journey_progress" and e["bought"] == 1)
        self.game.buy_seed.assert_called_once()
        self.assertTrue(self.farm.raw["PierreShop"])
        offer = analyze_journey("继续", self.farm.observe(), self.root)
        self.assertEqual((offer.payable, offer.previous.bought, offer.previous.purchase), (40, 1, 3))
        with self.assertRaisesRegex(StopRun, "确认"):
            self.command("继续", 20)
        self.game.buy_seed.assert_not_called()
        self.command("继续", 40)
        self.model.complete.assert_not_called()
        self.assertEqual(self.game.buy_seed.call_count, 2)
        confirmed = [e for e in self.events if e["event"] == "journey_progress"]
        self.assertEqual((confirmed[0]["spent"], confirmed[-1]["spent"]), (20, 60))
        self.assertEqual((confirmed[-1]["phase"], confirmed[-1]["resolved"]), ("done", 5))

    def test_stop_after_store_closed_never_buys_again(self):
        with self.assertRaisesRegex(StopRun, "停止"):
            self.command(LOWER, 80, lambda e: e["event"] == "journey_progress" and e["phase"] == "returning")
        self.assertFalse(self.farm.raw["PierreShop"])
        self.assertEqual(self.farm.player["Location"], "SeedShop")
        self.command("继续", 0)
        self.game.buy_seed.assert_not_called()
        self.game.shop_open.assert_not_called()
        steps = [e for e in self.events if e["event"] == "production_step"]
        self.assertEqual(len(steps), 18)
        self.assertEqual([e["resolved"] for e in steps[:4]], [0, 0, 0, 1])
        self.assertEqual(steps[-1]["resolved"], 6)

    def test_v5_stop_during_plant_finishes_verification_before_stopping(self):
        farm = ProductionFarm()
        log = Recorder(self.root, notify=self.events.append, cancelled=lambda: bool(farm.land["B4"]["seed_id"]))
        with self.assertRaisesRegex(StopRun, "停止"):
            ProductionRunner(farm, self.model, log).run("在B4种防风草")
        self.assertFalse(farm.land["B4"]["watered"])
        done = ProductionRunner(farm, self.model, Recorder(self.root)).run("继续")
        self.assertEqual([s["skill"] for s in done], ["water_crop"])
        self.assertEqual(farm.bag[5]["Quantity"], 14)
