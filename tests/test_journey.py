"""同一实验局反复启动执行器，模拟跨命令交易、续作和重复请求。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.llm.bailian import Bailian
from agent.memory.journey import JourneyMemory
from agent.runners.journey import JourneyRunner
from game.adapter import RequestTimeout, StarDojoAdapter
from game.world import inspect_world
from runtime.errors import StopRun
from runtime.recorder import Recorder
from runtime.replay import replay
from tests.test_land_skills import ProductionFarm
from tests.test_navigation import SimTravel
from tests.test_production_runner import AUTO, LOWER, reply


class JourneyFarm(ProductionFarm, SimTravel):
    def __init__(self):
        SimTravel.__init__(self)
        self.raw.update(ScreenShot="AAAA/w==", MetaData={"ViewportSize": [1, 1]})
        self.player = self.raw["Player"]
        self.bag = self.player["Inventory"]
        self.land = {t["id"]: t for t in self.raw["LandTiles"]}
        self.blocked = set()


class JourneyTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        for name in ("time.sleep", "builtins.print"):
            change = patch(name)
            change.start()
            self.addCleanup(change.stop)
        self.farm = JourneyFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock(spec_set=Bailian)
        self.model.complete.side_effect = reply

    def command(self, text, preview=False, status="success"):
        self.model.reset_mock()
        self.game.reset_mock()
        log = Recorder(self.root)
        self.directory = log.directory
        done = JourneyRunner(self.game, self.model, log).run(text, preview=preview)
        records = [json.loads(s) for s in (self.directory / "events.jsonl").read_text().splitlines()]
        self.assertEqual(records[0]["version"], 6)
        self.assertEqual(records[-1]["status"], "preview" if preview else status)
        return done

    def interrupt(self, text, condition):
        track = JourneyMemory.track

        def after(memory, raw, *, uncertain=False):
            track(memory, raw, uncertain=uncertain)
            if not uncertain and condition(memory.current):
                raise KeyboardInterrupt

        with patch.object(JourneyMemory, "track", after), self.assertRaises(KeyboardInterrupt):
            self.command(text)

    def readonly(self):
        self.assertTrue(all(c == call.observe() for c in self.game.method_calls))

    def test_preview_and_survey(self):
        self.command("检查采购进度")
        self.readonly()
        self.model.complete.assert_not_called()
        self.command(AUTO, preview=True)
        self.readonly()
        resources = json.loads(self.model.complete.call_args.args[0]["messages"][1]["content"])["resources"]
        self.assertEqual((resources["seed_count"], resources["purchase_before_planting"]), (2, 3))
        self.assertFalse((self.root / "session.sqlite3").exists())

    def test_entire_lower_round_trip_and_repeat(self):
        self.assertEqual(len(self.command(LOWER)), 18)
        replay(self.root, self.directory.name)
        self.assertEqual(self.game.travel.call_count, 6)
        self.assertEqual(self.game.buy_seed.call_args_list, [call("472", 20)] * 4)
        self.assertEqual(self.farm.player["Money"], 420)
        self.assertEqual(self.farm.player["Location"], "Farm")
        self.assertEqual(self.farm.player["Stamina"], 248)
        self.assertEqual(self.farm.raw["WaterLeft"], 35)
        self.assertEqual(inspect_world(self.farm.raw).seeds["472"], 0)
        self.model.complete.assert_called_once()
        self.command(LOWER)
        self.readonly()
        self.model.complete.assert_not_called()

    def test_standalone_purchase_stays_in_shop_and_repeat_and_extra(self):
        self.command("去皮埃尔杂货店")
        self.game.buy_seed.assert_not_called()
        self.command("买五颗防风草种子")
        self.model.complete.assert_not_called()
        self.assertFalse(self.farm.raw["MenuOpen"])
        self.assertEqual(self.farm.player["Location"], "SeedShop")
        self.assertEqual(self.farm.bag[5]["Quantity"], 7)
        self.command("买五颗防风草种子")
        self.readonly()
        self.command("再买两颗防风草种子")
        self.assertEqual(self.farm.bag[5]["Quantity"], 9)
        self.command("回农场")
        self.assertEqual(self.farm.player["Location"], "Farm")
        self.command(AUTO)
        self.game.travel.assert_not_called()
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.farm.bag[5]["Quantity"], 4)

    def test_buy_more_needs_verified_species(self):
        with self.assertRaises(StopRun):
            self.command("再买三颗")
        self.readonly()
        self.command("买两颗羽衣甘蓝种子")
        self.command("再买三颗")
        self.assertEqual(self.game.buy_seed.call_args_list, [call("477", 70)] * 3)
        self.assertEqual(inspect_world(self.farm.raw).seeds, {"472": 2, "477": 5})
        self.model.complete.assert_not_called()

    def test_budget_partial_and_duplicate(self):
        task = "种五格防风草，最多花40金"
        self.command(task, status="partial")
        self.assertEqual(self.game.buy_seed.call_count, 2)
        self.assertEqual(self.game.plant_seed.call_count, 4)
        self.command(task, status="partial")
        self.readonly()
        self.command("再种两格")
        self.assertEqual(self.game.buy_seed.call_count, 2)

    def test_no_buy_existing_only(self):
        self.command("种五格防风草，不买种子", status="partial")
        self.game.travel.assert_not_called()
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.game.plant_seed.call_count, 2)

    def test_late_shop_uses_inventory_and_reports_shortage(self):
        self.farm.raw["GameState"]["Time"] = 1700
        self.command(AUTO, status="partial")
        self.game.travel.assert_not_called()
        self.assertEqual(self.game.plant_seed.call_count, 2)
        self.command("买五颗防风草种子", status="partial")
        self.readonly()

    def test_no_free_plot_or_bag_does_not_start_an_errand(self):
        self.command("在A1种防风草", status="partial")
        self.readonly()
        self.farm.raw["MaxItems"] = 6
        self.command("种三格羽衣甘蓝", status="partial")
        self.readonly()
        self.model.complete.assert_not_called()

    def test_money_change_during_planning(self):
        def changed(request):
            self.farm.player["Money"] -= 1
            return reply(request)

        self.model.complete.side_effect = changed
        with self.assertRaisesRegex(StopRun, "规划期间"):
            self.command(AUTO)
        self.readonly()

    def test_changed_quote_does_not_authorize_spending(self):
        def changed():
            self.farm.shop_open()
            self.farm.raw["SeedPrices"]["472"] = 25

        self.game.shop_open.side_effect = changed
        with self.assertRaisesRegex(StopRun, "报价"):
            self.command(AUTO)
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.farm.player["Money"], 500)
        self.command("回农场")
        self.assertFalse(self.farm.raw["MenuOpen"])
        self.assertEqual(self.farm.player["Location"], "Farm")
        self.game.buy_seed.assert_not_called()

    def test_kale_explicit_purchase(self):
        self.command("去商店买三颗羽衣甘蓝种子，回来种植")
        self.assertEqual(self.game.buy_seed.call_args_list, [call("477", 70)] * 3)
        self.assertEqual(self.farm.player["Money"], 290)
        self.assertEqual(inspect_world(self.farm.raw).seeds, {"472": 2, "477": 0})

    def test_continue_from_town(self):
        self.interrupt(AUTO, lambda t: t.location == "Town")
        self.command("继续")
        self.model.complete.assert_not_called()
        self.assertEqual(self.game.travel.call_count, 4)
        self.assertEqual(self.game.buy_seed.call_count, 3)

    def test_interrupt_after_travel_but_before_arrival_callback(self):
        def accepted(origin, destination):
            self.farm.travel(origin, destination)
            raise KeyboardInterrupt

        self.game.travel.side_effect = accepted
        with self.assertRaises(KeyboardInterrupt):
            self.command(AUTO)
        self.game.travel.side_effect = None
        self.command("继续", preview=True)
        self.readonly()
        pending = JourneyMemory(self.root).latest(self.farm.raw)
        self.assertEqual((pending.location, pending.destination), ("Farm", "BusStop"))
        self.command("继续")
        self.model.complete.assert_not_called()
        self.assertEqual(self.game.travel.call_args_list[0], call("BusStop", "Town"))
        self.assertEqual(self.game.travel.call_count, 5)
        self.assertEqual(self.game.buy_seed.call_count, 3)
        completed = JourneyMemory(self.root).latest(self.farm.raw)
        self.assertEqual((completed.destination, completed.crossings), (None, 6))

    def test_lost_last_return_receipt_never_rebuys_or_repeats_return(self):
        def lost(origin, destination):
            self.farm.travel(origin, destination)
            if destination == "Farm":
                raise RequestTimeout("回到农场后连接断开")

        self.game.travel.side_effect = lost
        with self.assertRaises(RequestTimeout):
            self.command(AUTO)
        self.command("继续")
        self.model.complete.assert_not_called()
        self.game.travel.assert_not_called()
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.game.plant_seed.call_count, 5)

    def test_pending_map_checks_source_destination_transit_error_and_resources(self):
        def stopped(origin, destination):
            if destination == "Town":
                raise KeyboardInterrupt
            self.farm.travel(origin, destination)

        self.game.travel.side_effect = stopped
        with self.assertRaises(KeyboardInterrupt):
            self.command(AUTO)
        self.game.travel.side_effect = None
        pending = JourneyMemory(self.root).latest(self.farm.raw)
        self.assertEqual((pending.location, pending.destination), ("BusStop", "Town"))
        for group, key, bad in ((self.farm.player, "Location", "Farm"),  # 相邻但不是预期终点
                                (self.farm.raw, "Transit", True),
                                (self.farm.raw, "NavigationError", "unreachable"),
                                (self.farm.raw, "LoadId", "b" * 32),
                                (self.farm.player, "Money", 400),
                                (self.farm.bag[5], "Quantity", 1)):
            old, group[key] = group[key], bad
            with self.subTest(key=key), self.assertRaises(StopRun):
                self.command("继续")
            self.readonly()
            group[key] = old
        self.command("继续")
        self.assertEqual(self.game.travel.call_args_list[0], call("BusStop", "Town"))
        self.assertEqual(self.game.travel.call_count, 5)

    def test_confirmed_partial_purchase_resumes_without_rebuy(self):
        self.interrupt(AUTO, lambda t: t.bought == 2)
        self.assertTrue(self.farm.raw["PierreShop"])
        self.command("继续", preview=True)
        self.readonly()
        self.command(AUTO)
        self.game.buy_seed.assert_called_once_with("472", 20)
        self.assertEqual(self.farm.player["Money"], 440)
        self.model.complete.assert_not_called()

    def test_confirmed_purchase_resumes_return(self):
        self.interrupt(AUTO, lambda t: t.phase == "returning")
        self.command("继续")
        self.game.buy_seed.assert_not_called()
        self.assertEqual(self.game.travel.call_count, 3)
        self.assertEqual(self.game.plant_seed.call_count, 5)
        self.model.complete.assert_not_called()

    def test_resume_after_plant_only_water(self):
        self.interrupt("在B4种羽衣甘蓝", lambda t: "plant_seed" in t.production.done["B4"])
        done = self.command("继续")
        self.assertEqual([d["skill"] for d in done], ["water_crop"])
        self.game.travel.assert_not_called()
        self.game.buy_seed.assert_not_called()
        self.model.complete.assert_not_called()

    def test_unknown_purchase_result_blocks_new_and_resumed_requests(self):
        def lost(seed, price):
            self.farm.buy_seed(seed, price)
            raise RequestTimeout("回执丢失")

        self.game.buy_seed.side_effect = lost
        with self.assertRaises(RequestTimeout):
            self.command(AUTO)
        self.game.buy_seed.assert_called_once()
        for text in ("继续", AUTO, "再买一颗防风草种子"):
            with self.assertRaisesRegex(StopRun, "未确认"):
                self.command(text)
            self.readonly()
        self.command("查看采购进度")
        self.readonly()

    def test_conflict_on_return_does_not_replan_or_plant(self):
        self.interrupt(AUTO, lambda t: t.phase == "returning")
        self.farm.land["B6"]["watered"] = False
        with self.assertRaisesRegex(StopRun, "农田"):
            self.command("继续")
        self.game.buy_seed.assert_not_called()
        self.game.plant_seed.assert_not_called()
        self.model.complete.assert_not_called()

    def test_conflicting_money_clock_load_and_corrupt_sqlite(self):
        self.interrupt(AUTO, lambda t: t.bought == 1)
        for group, key, bad in ((self.farm.player, "Money", 500),
                                (self.farm.raw["GameState"], "Time", 600),
                                (self.farm.raw, "LoadId", "b" * 32)):
            old, group[key] = group[key], bad
            with self.assertRaises(StopRun):
                self.command("继续")
            self.readonly()
            group[key] = old
        with closing(sqlite3.connect(self.root / "session.sqlite3")) as db, db:
            db.execute("UPDATE journey_v6 SET context='{}'")
        with self.assertRaises(StopRun):
            self.command(AUTO)
        self.readonly()
