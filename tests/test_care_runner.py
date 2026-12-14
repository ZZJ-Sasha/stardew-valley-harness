"""照料任务离线联测。只模拟游戏和模型，使用真实执行器、日志和临时数据库。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.llm.bailian import Bailian, Response
from agent.memory.session import SessionMemory
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.live_v4 import GRAB, HARVEST, TASK, WATER, cells, products, verify
from tests.test_farm_state import mixed_frame
from tests.test_runner import SimFarm


class MixedFarm(SimFarm):
    def __init__(self):
        self.raw = mixed_frame()
        self.raw.update(ScreenShot="AAAA/w==", MetaData={"ViewportSize": [1, 1]})
        self.player = self.raw["Player"]
        self.bag = self.player["Inventory"]
        self.blocked = set()

    def _crop(self, x, y, seed):
        for crop in self.raw["Crops"]:
            if crop["position"] == f"{x}, {y}" and crop["id"] == seed:
                return crop
        raise AssertionError("目标格为空或作物类型错误")

    def water_crop(self, x, y, seed):
        crop = self._crop(x, y, seed)
        if crop["ready_to_harvest"] or not crop["needs_watering"]:
            raise AssertionError("不应给成熟或健康的作物浇水")
        super().water_crop(x, y, seed)
        crop["needs_watering"] = False

    def harvest_crop(self, x, y, seed):
        self._harvest(x, y, seed, "grab")

    def harvest_with_scythe(self, x, y, seed):
        if self.player["CurrentInventory"]["CurrentItem"] != "Scythe":
            raise AssertionError("镰刀未选中")
        self._harvest(x, y, seed, "scythe")

    def _harvest(self, x, y, seed, method):
        crop = self._crop(x, y, seed)
        pos = self.player["Position"]
        dx, dy = ((0, -1), (1, 0), (0, 1), (-1, 0))[self.player["FacingDirection"]]
        if (pos["X"] + dx, pos["Y"] + dy) != (x, y):
            raise AssertionError("采收站位或朝向不符")
        if not crop["ready_to_harvest"] or crop["harvest_method"] != method or not crop["can_store"]:
            raise AssertionError("未成熟、技能不符或背包已满")
        # 真实的采收证据同时包含地块清空和背包增加，已有同品质产物优先堆叠。
        self.raw["Crops"].remove(crop)
        product = crop["harvest_item_id"]
        for item in self.bag:
            if item and item["ItemId"] == product and item["Quality"] == 0:
                item["Quantity"] += 1
                return
        name = {"24": "Parsnip", "250": "Kale"}[product]
        self.bag[self.bag.index(None)] = dict(Name=name, ItemId=product, Quantity=1, Quality=0)


def reply(request, *, invalid=None):
    data = json.loads(request["messages"][1]["content"])
    order = "harvest_first" if data["order"] == "auto" else data["order"]
    skills = ["harvest_crop", "harvest_with_scythe", "water_crop"]
    if order == "water_first":
        skills.reverse()
    tasks = [dict(skill=s, targets=data["eligible"][s]) for s in skills if data["eligible"].get(s)]
    if invalid == "omit":
        tasks.pop()
    elif invalid == "swap":
        tasks[0]["targets"], tasks[1]["targets"] = tasks[1]["targets"], tasks[0]["targets"]
    plan = dict(strategy=order, route="nearest_first", tasks=tasks, reason="按指令处理当前农场。")
    return Response(request["model"], json.dumps(plan, ensure_ascii=False), 15, 1200, 120, 0.00034, "stop")


class CareRunnerTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        for name in ("time.sleep", "builtins.print"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.farm = MixedFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock(spec_set=Bailian)
        self.model.complete.side_effect = reply

    def command(self, text=TASK, *, preview=False):
        from agent.runners.care import CareRunner
        from main import terminal_choice

        self.game.reset_mock()
        self.model.reset_mock()
        log = Recorder(self.root)
        self.directory = log.directory
        return CareRunner(self.game, self.model, log, choose=terminal_choice).run(text, preview=preview)

    def assert_end(self, status):
        last = json.loads((self.directory / "events.jsonl").read_text().splitlines()[-1])
        self.assertEqual((last["event"], last["status"]), ("task_end", status))
        self.assertEqual(last["calls"], self.model.complete.call_count)

    def assert_read_only(self):
        self.assertTrue(all(c == call.observe() for c in self.game.method_calls))

    def assert_partial(self, expected):
        done = self.command()
        self.assertCountEqual([item["target"] for item in done], expected)
        self.assert_end("partial")
        self.assertIsNone(SessionMemory(self.root).latest(self.farm.observe()))

    def test_care_then_repeat_without_actions_or_model(self):
        before = self.farm.observe()
        done = self.command()
        after = self.farm.observe()
        # 复用实机的只读验收函数，独立核对每个目标、产物增量、资源和记录。
        self.assertEqual(verify(self.directory, before, after, 0, False)["failed"], [])
        self.assertEqual(products(after), {"24": 5, "250": 1})
        self.model.complete.assert_called_once()
        self.assertEqual(SessionMemory(self.root).latest(after)["completed"], done)
        self.assertEqual(self.command(), [])
        self.assertEqual(verify(self.directory, after, self.farm.observe(), 0, True)["failed"], [])
        self.model.complete.assert_not_called()
        self.assert_read_only()

    def test_rescan_after_some_crops_were_taken_or_watered(self):
        by_id = cells(self.farm.raw)
        self.farm.raw["Crops"].remove(by_id["A2"])
        by_id["B4"].update(isWatered=True, needs_watering=False)
        self.farm.bag[5] = dict(Name="Parsnip", ItemId="24", Quantity=7, Quality=0)
        done = self.command()
        self.assertCountEqual([d["target"] for d in done], (HARVEST | WATER) - {"A2", "B4"})
        self.assertEqual(products(self.farm.raw), {"24": 11, "250": 1})
        self.assertEqual(self.farm.raw["WaterLeft"], 37)
        self.assert_end("success")

    def test_missing_scythe_only_blocks_kale(self):
        self.farm.bag[4] = None
        self.assert_partial(GRAB | WATER)
        self.game.harvest_with_scythe.assert_not_called()
        self.assertEqual(products(self.farm.raw), {"24": 5, "250": 0})

    def test_full_bag_still_allows_watering(self):
        for index in range(5, len(self.farm.bag)):
            self.farm.bag[index] = dict(Name="Wood", ItemId="388", Quantity=999, Quality=0)
        for crop in self.farm.raw["Crops"]:
            crop["can_store"] = False
        self.assert_partial(WATER)
        self.game.harvest_crop.assert_not_called()
        self.game.harvest_with_scythe.assert_not_called()

    def test_missing_watering_can_still_allows_harvest(self):
        self.farm.bag[2] = None
        self.farm.raw["WaterLeft"] = -1
        self.assert_partial(HARVEST)
        self.game.water_crop.assert_not_called()
        self.assertEqual(products(self.farm.raw), {"24": 5, "250": 1})

    def test_harvest_one_row_only(self):
        done = self.command("只收获上排成熟的作物")
        self.assertCountEqual([item["target"] for item in done], ["A1", "A2", "A3"])
        self.game.water_crop.assert_not_called()
        self.assertEqual(products(self.farm.raw), {"24": 2, "250": 1})
        self.assert_end("success")

    def test_nearest_two_of_one_kind(self):
        done = self.command("收获最近的两株防风草")
        self.assertCountEqual([item["target"] for item in done], ["A2", "A3"])
        self.game.harvest_with_scythe.assert_not_called()
        self.game.water_crop.assert_not_called()
        self.assertEqual(products(self.farm.raw), {"24": 2, "250": 0})

    def test_insufficient_quantity_or_missing_history_never_broadens_scope(self):
        for text in ("收获上排三株防风草", "收获八株成熟作物", "再收获三株", "继续收获"):
            with self.subTest(text=text), self.assertRaises(StopRun):
                self.command(text)
            self.model.complete.assert_not_called()
            self.assert_read_only()

    def test_harvest_continuation_preserves_original_row_and_count(self):
        first = self.command("收获上排一株防风草")
        second = self.command("继续收获")
        self.assertCountEqual([r["target"] for r in first + second], ["A2", "A3"])
        with self.assertRaises(StopRun):
            self.command("继续收获")
        self.assert_read_only()

    def test_follow_up_harvest_and_no_implicit_actions_after_care(self):
        first = self.command("只收获上排的防风草")
        self.assertCountEqual([r["target"] for r in first], ["A2", "A3"])
        next_row = self.command("再收获下排的")
        self.assertCountEqual([r["target"] for r in next_row], ["B1", "B2", "B3"])
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input") as ask:
            self.assertEqual(self.command("继续"), [])
            ask.assert_not_called()
        self.assert_read_only()
        self.assert_end("choice")
        self.model.complete.assert_not_called()
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="2"):
            done = self.command("继续")
        self.assertCountEqual([r["target"] for r in done], WATER)
        self.game.harvest_with_scythe.assert_not_called()

    def test_v3_water_context_cannot_authorize_harvest(self):
        self.farm.water_crop = Mock(side_effect=AssertionError("不允许误发浇水"))
        by_id = cells(self.farm.raw)
        by_id["A4"]["isWatered"] = True
        SessionMemory(self.root).remember(self.farm.observe(), "浇一株",
            {"scope": "A", "strategy": "right_to_left", "quantity": 1}, ["A4"], "v3")
        with self.assertRaises(StopRun):
            self.command("继续")
        self.assert_read_only()
        self.model.complete.assert_not_called()

    def test_water_first(self):
        done = self.command("先浇水，再收获成熟的作物")
        self.assertCountEqual([item["target"] for item in done[:4]], WATER)
        self.assertCountEqual([item["target"] for item in done[4:]], HARVEST)
        self.assert_end("success")

    def test_interleaving_preserves_every_job_once(self):
        done = self.command("打理农场，穿插收获和浇水")
        self.assertCountEqual([item["target"] for item in done], HARVEST | WATER)
        self.assertEqual(self.game.water_crop.call_count, len(WATER))
        self.assertEqual(products(self.farm.raw), {"24": 5, "250": 1})
        context = SessionMemory(self.root).latest(self.farm.observe())
        self.assertEqual(context["strategy"]["order"], "interleave")

    def test_preview_does_not_move_or_remember(self):
        self.assertEqual(self.command(preview=True), [])
        self.model.complete.assert_called_once()
        self.assert_read_only()
        self.assert_end("preview")
        self.assertIsNone(SessionMemory(self.root).latest(self.farm.observe()))

    def test_model_must_cover_every_target_with_the_correct_skill(self):
        for invalid in ("omit", "swap"):
            with self.subTest(invalid=invalid):
                self.model.complete.side_effect = lambda req: reply(req, invalid=invalid)
                with self.assertRaises(StopRun):
                    self.command()
                self.assert_read_only()
                self.assert_end("stopped")

    def test_changed_world_during_inference_invalidates_plan(self):
        def change(request):
            self.farm.raw["MenuOpen"] = True
            return reply(request)

        self.model.complete.side_effect = change
        with self.assertRaises(StopRun):
            self.command()
        self.assert_read_only()
        self.assert_end("stopped")

    def test_lost_ack_after_actual_harvest_stops_without_retry(self):
        def timeout(x, y, seed):
            self.farm.harvest_crop(x, y, seed)
            raise RequestTimeout("收获回执丢失")

        self.game.harvest_crop.side_effect = timeout
        with self.assertRaises(AdapterError):
            self.command("收获下排成熟的作物")
        self.game.harvest_crop.assert_called_once()
        self.assertEqual(products(self.farm.raw)["24"], 1)
        self.assert_end("stopped")
        self.assertIsNone(SessionMemory(self.root).latest(self.farm.observe()))

    def test_removed_crop_without_inventory_gain_is_not_success(self):
        def disappear(x, y, seed):
            self.farm.raw["Crops"].remove(self.farm._crop(x, y, seed))

        self.game.harvest_crop.side_effect = disappear
        with self.assertRaises(StopRun):
            self.command("收获下排成熟的作物")
        self.game.harvest_crop.assert_called_once()
        self.assert_end("stopped")

    def test_unreachable_replans_only_for_the_remaining_targets(self):
        # 封住首个手摘站位周围四格，其他目标仍可通过不同站位采收。
        self.farm.blocked = {(61, 17), (62, 18), (61, 19), (60, 18)}
        done = self.command("只收获上排的防风草")
        self.assertEqual([item["target"] for item in done], ["A2"])
        self.assertEqual(self.model.complete.call_count, 2)
        payload = json.loads(self.model.complete.call_args.args[0]["messages"][1]["content"])
        self.assertEqual(payload["eligible"], {"harvest_crop": ["A2"]})
        self.assertEqual(payload["skipped"][0]["target"], "A3")
        self.assert_end("partial")

    def test_never_ask_more_than_three_times(self):
        self.game.move.return_value = False
        with self.assertRaisesRegex(StopRun, "三次规划"):
            self.command("把成熟的作物全部收获")
        self.assertEqual(self.model.complete.call_count, 3)
        self.game.harvest_crop.assert_not_called()
        self.game.harvest_with_scythe.assert_not_called()
        self.assert_end("stopped")
