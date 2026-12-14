"""离线联测模型决策、任务记忆、真实 WateringHarness 和游戏状态回读。"""

import json
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.llm.bailian import Bailian
from agent.runners.single import AgentRunner
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.test_harness import frame
from tests.test_planner import answer, sample

TASK = "浇上排最右三株"


class SimFarm:
    """模拟插件原始帧，只有实际执行的命令才改变下一帧。"""

    def __init__(self):
        self.raw = dict(frame((64, 15), 1, 0), WateringV2=True, WaterLeft=40)
        self.raw["Crops"] = [
            dict(position=f"{x}, {y}", id=seed, isDead=False, isWatered=wet)
            for (x, y), (seed, wet) in reversed(sample().state.crops.items())
        ]
        self.player = self.raw["Player"]
        self.blocked = set()

    def observe(self):
        return deepcopy(self.raw)

    def move(self, x, y):
        if (x, y) in self.blocked:
            return False
        self.player["Position"] = {"X": x, "Y": y}
        return True

    def choose_item(self, index):
        name = self.player["Inventory"][index]["Name"]
        self.player["CurrentInventory"] = {"Index": index, "CurrentItem": name}

    def turn(self, direction):
        self.player["FacingDirection"] = direction

    def use(self):
        raise AssertionError("V2 不应发出无坐标的 use")

    def water_crop(self, x, y, seed):
        pos = self.player["Position"]
        dx, dy = ((0, -1), (1, 0), (0, 1), (-1, 0))[self.player["FacingDirection"]]
        if (pos["X"] + dx, pos["Y"] + dy) != (x, y):
            raise AssertionError("未站在正确的相邻格或朝向错误")
        if self.player["CurrentInventory"]["CurrentItem"] != "Watering Can":
            raise AssertionError("未选水壶")
        for crop in self.raw["Crops"]:
            if crop["position"] == f"{x}, {y}" and crop["id"] == seed and not crop["isWatered"]:
                crop["isWatered"] = True
                self.raw["WaterLeft"] -= 1
                self.player["Stamina"] -= 2
                return
        raise AssertionError("目标不存在、种子不符或已浇水")


class RunnerTests(TestCase):
    def setUp(self):
        for name in ("agent.skills.watering.time.sleep", "builtins.print"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.farm = SimFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock(spec_set=Bailian)
        self.log = Mock(spec_set=Recorder)
        self.runner = AgentRunner(self.game, self.model, self.log)

    def requests(self):
        return [json.loads(c.args[0]["messages"][1]["content"])
                for c in self.model.complete.call_args_list]

    def events(self, event):
        return [c.kwargs for c in self.log.record.call_args_list if c.args[0] == event]

    def assert_end(self, status, completed):
        end = self.log.record.call_args
        self.assertEqual(end.args, ("task_end",))
        self.assertEqual(end.kwargs["status"], status)
        self.assertEqual(end.kwargs["completed"], completed)
        self.assertEqual(end.kwargs["calls"], self.model.complete.call_count)
        return end.kwargs

    def assert_read_only(self):
        self.assertTrue(all(c == call.observe() for c in self.game.method_calls))

    def test_three_successive_crops_feed_back_actual_state(self):
        targets = ["A9", "A8", "A7"]
        self.model.complete.side_effect = [
            answer(observation_id=i, target=name) for i, name in enumerate(targets, 1)
        ]
        self.assertEqual(self.runner.run(TASK), targets)
        self.assertEqual(self.game.water_crop.call_args_list, [
            call(67, 18, "472"), call(66, 18, "472"), call(65, 18, "472"),
        ])
        self.game.choose_item.assert_called_once_with(3)
        self.game.turn.assert_called_once_with(2)
        first, second, third = self.requests()
        self.assertEqual(len(first["world"]["crops"]), 16)
        self.assertIsNone(first["locked"])
        self.assertEqual(second["locked"], {"quantity": 3, "row": "A", "priority": "right"})
        self.assertEqual(second["completed"], ["A9"])
        self.assertEqual(third["candidates"], ["A7"])
        self.assertEqual(third["world"]["player"]["water_left"], 38)
        self.assertEqual({c["id"] for c in third["world"]["crops"] if c["watered"]}, {"A9", "A8"})
        self.assertEqual([p["completed"] for p in self.events("progress")], [targets[:i] for i in (1, 2, 3)])
        end = self.assert_end("success", targets)
        self.assertEqual((end["input_tokens"], end["output_tokens"]), (4500, 300))
        self.assertAlmostEqual(end["cost_yuan"], 0.00114)

    def test_preview_only_selects_one_crop(self):
        self.model.complete.return_value = answer()
        self.assertEqual(self.runner.run(TASK, preview=True), [])
        self.model.complete.assert_called_once()
        self.assertEqual([d["target"] for d in self.events("decision")], ["A9"])
        self.assert_read_only()
        self.assert_end("preview", [])

    def test_five_crops_and_four_crops(self):
        for qty in (4, 5):
            with self.subTest(qty=qty):
                self.farm = SimFarm()
                self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
                self.model.reset_mock()
                targets = [f"B{i}" for i in range(1, qty + 1)]
                self.model.complete.side_effect = [
                    answer(observation_id=i, target=target, row="B", priority="left", quantity=qty)
                    for i, target in enumerate(targets, 1)
                ]
                runner = AgentRunner(self.game, self.model, self.log)
                self.assertEqual(runner.run(f"浇下排最左{qty}株"), targets)
                self.assertEqual(self.farm.raw["WaterLeft"], 40 - qty)
                self.assert_end("success", targets)

    def test_budget_stops_unreachable_targets(self):
        # 故意封住全部站位，每轮模型都选择新的目标，最多收费十次。
        self.farm.blocked = {(x, y) for x in range(58, 69) for y in range(17, 21)}
        self.model.complete.side_effect = [
            answer(observation_id=i, target=target, row="any", priority="any", quantity=1)
            for i, target in enumerate(sample().dry, 1)
        ]
        with self.assertRaisesRegex(StopRun, "10 次"):
            self.runner.run("浇一株")
        self.assertEqual(self.model.complete.call_count, 10)
        self.game.water_crop.assert_not_called()
        self.assert_end("stopped", [])

    def test_preview_checks_supplies(self):
        self.farm.raw["WaterLeft"] = 1
        self.model.complete.return_value = answer()
        with self.assertRaises(StopRun):
            self.runner.run(TASK, preview=True)
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_personal_save_rejected_before_snapshot_or_request(self):
        self.farm.raw["SaveId"] = "1234"
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.log.snapshot.assert_not_called()
        self.model.complete.assert_not_called()
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_v1_plugin_cannot_start_model_run(self):
        del self.farm.raw["WateringV2"], self.farm.raw["WaterLeft"]
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.model.complete.assert_not_called()
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_timeout_partial_completion_no_retry_or_assumed_price(self):
        timeout = StopRun("百炼请求超时，未自动重发。")
        self.model.complete.side_effect = [answer(), timeout]
        with self.assertRaises(StopRun) as ctx:
            self.runner.run(TASK)
        self.assertIs(ctx.exception, timeout)
        self.game.water_crop.assert_called_once_with(67, 18, "472")
        self.assertEqual(self.model.complete.call_count, 2)
        self.assertIsNone(self.assert_end("stopped", ["A9"])["cost_yuan"])

    def test_second_decision_cannot_change_quantity(self):
        self.model.complete.side_effect = [answer(), answer(observation_id=2, target="A8", quantity=2)]
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.game.water_crop.assert_called_once_with(67, 18, "472")
        self.assert_end("stopped", ["A9"])

    def test_insufficient_water_for_entire_task(self):
        self.farm.raw["WaterLeft"] = 2
        self.model.complete.return_value = answer()
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_invalid_response_or_wrong_row_never_moves(self):
        for response in (replace(answer(), content="invalid"), answer(target="B7"),
                         answer(target="B7", row="B"), answer(action="use")):
            with self.subTest(response=response):
                self.model.reset_mock()
                self.model.complete.return_value = response
                with self.assertRaises(StopRun):
                    self.runner.run(TASK)
                self.assert_read_only()
                self.assert_end("stopped", [])

    def test_wet_boundary_cannot_be_replaced(self):
        for crop in self.farm.raw["Crops"]:
            if crop["position"] == "67, 18":
                crop["isWatered"] = True
        self.model.complete.return_value = answer(target="A8")
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_state_change_during_inference_invalidates_choice(self):
        def delayed_reply(request):
            self.farm.player["Position"]["X"] += 1
            return answer()

        self.model.complete.side_effect = delayed_reply
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.assert_read_only()
        self.assert_end("stopped", [])

    def test_no_progress_on_ack_without_state_change(self):
        self.model.complete.return_value = answer()
        self.game.water_crop.return_value = None
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.game.water_crop.assert_called_once_with(67, 18, "472")
        self.assertEqual(self.events("progress"), [])
        self.assert_end("stopped", [])

    def test_blocked_explicit_range_cannot_expand(self):
        self.farm.blocked = {(67, 17), (68, 18), (67, 19), (66, 18)}
        self.model.complete.return_value = answer()
        with self.assertRaises(StopRun):
            self.runner.run(TASK)
        self.assertEqual(self.game.move.call_count, 4)
        self.model.complete.assert_called_once()
        self.game.water_crop.assert_not_called()
        self.assert_end("stopped", [])

    def test_unreachable_feedback_allows_reselection_for_open_task(self):
        self.farm.blocked = {(67, 17), (68, 18), (67, 19), (66, 18)}
        options = dict(quantity=1, row="any", priority="any")
        self.model.complete.side_effect = [answer(**options), answer(observation_id=2, target="A1", **options)]
        self.assertEqual(self.runner.run("浇一株"), ["A1"])
        second = self.requests()[1]
        self.assertEqual(second["world"]["unreachable"], ["A9"])
        self.assertNotIn("A9", second["candidates"])
        self.assertEqual(second["completed"], [])
        self.game.water_crop.assert_called_once_with(59, 18, "477")
        self.assert_end("success", ["A1"])

    def test_move_timeout_is_not_unreachable_feedback(self):
        self.model.complete.return_value = answer()
        error = RequestTimeout("等待移动超时")
        self.game.move.side_effect = error
        with self.assertRaises(AdapterError) as ctx:
            self.runner.run(TASK)
        self.assertIs(ctx.exception, error)
        self.model.complete.assert_called_once()
        self.assertEqual(self.events("unreachable"), [])
        self.game.water_crop.assert_not_called()
        self.assert_end("stopped", [])
