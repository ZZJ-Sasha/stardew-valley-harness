"""用实验档合成帧核实网页盘点、授权、只用库存和跨进程续作。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from agent.llm.bailian import Bailian
from agent.memory.journey import JourneyMemory
from agent.preflight.journey import analyze_journey
from agent.runners.journey import JourneyRunner
from agent.runners.production import ProductionRunner
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.test_farm_state import mixed_frame
from tests.test_journey import JourneyFarm
from tests.test_land_skills import ProductionFarm
from tests.test_navigation import frame6
from tests.test_production_runner import reply
from tests.test_runner import SimFarm
from tests.v5_fixture import frame5
from web.preflight import prepare, state


class PreflightTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.game = JourneyFarm()
        self.model = Mock(spec_set=Bailian)
        self.model.complete.side_effect = reply
        for swap in (patch("time.sleep"), patch("builtins.print")):
            swap.start()
            self.addCleanup(swap.stop)

    def setup_task(self, text="种五格防风草"):
        return prepare(text, self.game.observe(), self.root)

    def execute(self, plan, decision="execute", stop=None):
        self.events = []
        recorder = Recorder(self.root, notify=self.events.append,
                            cancelled=lambda: bool(stop and stop(self.events)))
        runner = JourneyRunner(self.game, self.model, recorder,
                               authorize=lambda a: plan.authorize(a, decision))
        runner.run(plan.text)
        return self.events[-1]["status"]

    def test_what_is_possible_in_each_save(self):
        for frame, totals, actions in (
                (frame6(), (1, 5, 10), {"grow", "water", "buy", "harvest", "care"}),
                (frame5(), (1, 5, 10), {"grow", "water", "harvest", "care"}),
                (mixed_frame(), (6, 4, 0), {"water", "harvest", "care"}),
                (SimFarm().observe(), (0, 16, 0), {"water"})):
            s = state(frame, self.root)
            self.assertEqual(tuple(s[n] for n in ("harvest", "thirsty", "available")), totals)
            self.assertEqual(set(s["actions"]) & {"grow", "water", "buy", "harvest", "care"}, actions)
        self.assertEqual(prepare("帮我打理农场", mixed_frame(), self.root).public["expected"], 10)
        self.assertEqual(prepare("种五格防风草", frame5(), self.root).public["purchase"], 0)
        self.assertFalse(list(self.root.iterdir()))

    def test_block_busy_menu_personal_and_title(self):
        for frame in ({"WorldReady": False}, {"WorldReady": True, "SaveId": "blocked"},
                      dict(frame6(), MenuOpen=True), dict(frame6(), PlayerBusy=True),
                      dict(frame6(), Transit=True), dict(frame6(), DropsPending=True)):
            s = state(frame, self.root)
            self.assertFalse(s["ready"])
            self.assertFalse(s["actions"])
            with self.assertRaises(StopRun):
                prepare("查看当前地图", frame, self.root)

    def test_only_seedlings_excludes_mature_dry_soil(self):
        self.assertEqual(self.setup_task("只浇缺水幼苗").text, "浇A6和A7和A8和A9和B7")
        self.assertEqual(self.setup_task("只浇下排缺水幼苗").text, "浇B7")
        self.assertEqual(prepare("只浇上排缺水幼苗", mixed_frame(), self.root).text, "浇A4和A5")
        for crop in self.game.raw["Crops"]:
            crop["needs_watering"] = False
        with self.assertRaisesRegex(StopRun, "幼苗"):
            self.setup_task("只浇缺水幼苗")

    def test_exact_vs_shortage_and_caps(self):
        for text, want, stock_count in (("种五格防风草", (5, 3, 20), 2),
                                        ("种五格防风草，不买种子", (2, 0, 20), None),
                                        ("种五格防风草，最多花40金", (4, 2, 20), 2),
                                        ("买五颗防风草种子，回来种五格", (5, 5, 20), None),
                                        ("在上排种三格羽衣甘蓝", (3, 3, 70), 0)):
            p = self.setup_task(text)
            self.assertEqual(p.text, text)
            self.assertEqual(tuple(p.public[k] for k in ("feasible", "purchase", "price")), want)
            self.assertEqual(p.public["stockFeasible"], stock_count)
        self.game.raw["GameState"]["Time"] = 1700
        self.assertEqual(self.setup_task().public["feasible"], 2)
        self.assertEqual(self.setup_task("买五颗防风草种子").public["purchase"], 0)
        self.assertFalse(list(self.root.iterdir()))

    def test_approval_binds_resources_load_plan_and_price(self):
        p = self.setup_task()
        with self.assertRaises(StopRun):
            self.execute(p)
        self.assertFalse(any(row["event"] == "action" for row in self.events))
        self.model.complete.assert_not_called()
        game = self.game.observe()
        game["GameState"]["Time"] += 10
        self.assertEqual(p.fingerprint, prepare(p.text, game, self.root).fingerprint)
        self.assertEqual(p.authorize(analyze_journey(p.text, game, self.root), "purchase"), 60)
        for change in (lambda f: f.update(LoadId="b" * 32), lambda f: f["Player"].update(Money=420),
                       lambda f: f["GameState"].update(Time=600), lambda f: f["Player"].update(Stamina=266),
                       lambda f: f["LandTiles"][1].update(tillable=False)):
            game = self.game.observe()
            change(game)
            with self.assertRaises(StopRun):
                p.authorize(analyze_journey(p.text, game, self.root), "purchase")
        with self.assertRaises(StopRun):
            p.authorize(analyze_journey("买三颗防风草种子", self.game.observe(), self.root), "purchase")

    def test_stock_preserves_request_and_repeat_never_buys(self):
        p = self.setup_task()
        self.assertEqual(self.execute(p, "stock"), "partial")
        self.assertEqual(self.game.player["Money"], 500)
        trip = JourneyMemory(self.root).latest(self.game.observe())
        self.assertEqual((trip.text, trip.bought), (p.text, 0))
        repeat = self.setup_task()
        self.assertEqual(repeat.public["kind"], "repeat")
        self.assertEqual(self.execute(repeat), "partial")
        self.assertFalse(any(r["event"] == "action" for r in self.events))
        self.assertEqual(self.setup_task("再种两格").public["purchase"], 2)

    def test_standalone_buy_and_return(self):
        p = self.setup_task("买五颗防风草种子")
        with self.assertRaises(StopRun):
            self.execute(p, "stock")
        self.assertEqual(self.execute(p, "purchase"), "success")
        s = state(self.game.observe(), self.root)
        self.assertEqual((s["location"], s["money"], s["seeds"]["472"]), ("SeedShop", 400, 7))
        self.assertEqual(set(s["actions"]), {"buy", "returning"})
        self.assertEqual(self.setup_task("买五颗防风草种子").public["purchase"], 0)
        with self.assertRaises(StopRun):
            self.setup_task("收获上排")
        self.assertEqual(self.execute(self.setup_task("回农场")), "success")

    def test_recheck_and_confirm_only_outstanding_purchase(self):
        with self.assertRaises(StopRun):
            self.execute(self.setup_task(), "purchase", lambda events: any(
                r["event"] == "journey_progress" and r["bought"] == 1 for r in events))
        s = state(self.game.observe(), self.root)
        self.assertEqual(set(s["actions"]), {"resume", "returning"})
        self.assertEqual((s["resume"]["bought"], s["resume"]["purchase"], s["resume"]["spent"]), (1, 3, 20))
        p = self.setup_task("继续")
        self.assertEqual((p.public["kind"], p.public["purchase"]), ("resume", 2))
        with self.assertRaises(StopRun):
            self.execute(p)
        self.assertEqual(self.game.player["Money"], 480)
        self.assertEqual(self.execute(p, "purchase"), "success")
        self.assertEqual(self.game.player["Money"], 440)
        self.assertFalse(state(self.game.observe(), self.root)["resume"])

    def test_unknown_receipt_blocks_resume_or_return(self):
        with patch.object(self.game, "buy_seed", side_effect=StopRun("未确认")):
            with self.assertRaises(StopRun):
                self.execute(self.setup_task(), "purchase")
        self.assertFalse(state(self.game.observe(), self.root)["ready"])
        for text in ("继续", "买两颗防风草种子", "回农场"):
            with self.assertRaises(StopRun):
                self.setup_task(text)

    def test_v5_recover_checkpoint_after_plant(self):
        game = ProductionFarm()
        events = []
        recorder = Recorder(self.root, notify=events.append, cancelled=lambda: any(
            r["event"] == "production_step" and r["skill"] == "plant_seed" for r in events))
        with self.assertRaises(StopRun):
            ProductionRunner(game, self.model, recorder).run("在B4种防风草")
        self.assertIn("resume", state(game.observe(), self.root)["actions"])
        self.assertEqual(prepare("继续", game.observe(), self.root).public["kind"], "resume")
        self.assertIsNone(state(frame5(), self.root)["resume"])
