"""V3 批量任务离线验收。模拟游戏和模型，实际执行 WateringHarness、日志与 SQLite。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.llm.bailian import Bailian, Response
from agent.memory.session import SessionMemory
from agent.runners.watering import BatchRunner
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from game.observation import inspect
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.live_v3 import CASES, verify
from tests.test_runner import SimFarm


def reply(request, **overrides):
    limits = json.loads(request["messages"][1]["content"])["constraints"]
    fields = ("scope", "quantity", "minimum_stamina", "minimum_water", "maximum_water")
    data = {key: limits[key] for key in fields}
    data.update(action="water_crops", reason="按指定范围浇水。",
                strategy="snake" if limits["strategy"] == "auto" else limits["strategy"])
    data.update(overrides)
    return Response(request["model"], json.dumps(data, ensure_ascii=False), 21, 1200, 100, 0.00032, "stop")


class BatchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        for name in ("agent.skills.watering.time.sleep", "builtins.print"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.farm = SimFarm()
        self.farm.raw.update(ScreenShot="AAAA/w==", MetaData={"ViewportSize": [1, 1]})
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock(spec_set=Bailian)
        self.model.complete.side_effect = reply

    def command(self, text, *, preview=False):
        # 每条命令新建运行器与日志，只保留农场状态和同一目录的历史。
        self.game.reset_mock()
        self.model.reset_mock()
        recorder = Recorder(self.root)
        self.directory = recorder.directory
        return BatchRunner(self.game, self.model, recorder).run(text, preview=preview)

    def assert_read_only(self):
        self.assertTrue(all(c == call.observe() for c in self.game.method_calls))

    def test_six_commands_in_one_world(self):
        for (text, expected), count in zip(CASES, (3, 6, 6, 9, 16, 16), strict=True):
            with self.subTest(text=text):
                before = inspect(self.farm.observe())
                self.assertCountEqual(self.command(text), expected)
                after = inspect(self.farm.observe())
                # 复用实机验收的只读校验，检查湿格、资源差、动作、截图和任务结果。
                result = verify(self.directory, text, expected, before, after, 0)
                self.assertEqual(result["failed"], [])
                self.assertEqual(len(result["wet_after"]), count)
                if expected:
                    self.model.complete.assert_called_once()
                else:
                    self.model.complete.assert_not_called()
                    self.assert_read_only()

    def test_reload_blocks_continuation(self):
        starting_crops = self.farm.observe()["Crops"]
        self.command("浇上排最右边三株")
        self.farm.raw["Crops"] = starting_crops
        with self.assertRaises(StopRun):
            self.command("再浇三株")
        self.model.complete.assert_not_called()
        self.assert_read_only()

    def test_preview_cannot_replace_last_success(self):
        self.command("浇上排最右边三株")
        previous = SessionMemory(self.root).latest(self.farm.observe())
        self.assertEqual(previous["completed"], ["A9", "A8", "A7"])
        self.assertEqual(self.command("浇下排最左两株", preview=True), [])
        self.model.complete.assert_called_once()
        self.assert_read_only()
        self.assertEqual(SessionMemory(self.root).latest(self.farm.observe()), previous)
        self.assertEqual(self.command("再浇三株"), ["A6", "A5", "A4"])

    def test_fixed_targets_only_fill_one_dry_tile(self):
        self.command("浇上排最右边两株")
        self.assertEqual(self.command("浇上排最右边三株"), ["A7"])
        self.model.complete.assert_called_once()
        self.game.water_crop.assert_called_once_with(65, 18, "472")

    def test_water_use_capped_per_batch(self):
        done = self.command("优先浇离我最近的作物，最多使用 5 份水")
        self.assertEqual(len(set(done)), 5)
        self.assertEqual(self.farm.raw["WaterLeft"], 35)
        self.model.complete.assert_called_once()

    def test_stamina_and_water_reserves_are_both_respected(self):
        done = self.command("尽可能多浇水，保留 263 点体力，保留 38 份水")
        self.assertEqual(len(done), 2)
        self.assertEqual(self.farm.raw["WaterLeft"], 38)
        self.assertEqual(self.farm.player["Stamina"], 266)
        # 新指令只设体力底线，剩余三点空间最多再浇一株。
        self.assertEqual(len(self.command("尽可能多浇水，保留 263 点体力")), 1)
        self.assertEqual(self.farm.player["Stamina"], 264)

    def test_model_timeout_does_not_move_or_retry(self):
        self.model.complete.side_effect = StopRun("模型超时")
        with self.assertRaises(StopRun):
            self.command("把下排全部浇完")
        self.model.complete.assert_called_once()
        self.assert_read_only()
        self.assertIsNone(SessionMemory(self.root).latest(self.farm.observe()))

    def test_model_cannot_enlarge_the_water_budget(self):
        self.model.complete.side_effect = lambda request: reply(request, maximum_water=10)
        with self.assertRaises(StopRun):
            self.command("优先浇离我最近的作物，最多使用 2 份水")
        self.model.complete.assert_called_once()
        self.assert_read_only()

    def test_move_timeout_does_not_trigger_another_strategy(self):
        self.game.move.side_effect = RequestTimeout("移动超时")
        with self.assertRaises(AdapterError):
            self.command("浇上排最右边三株")
        self.game.move.assert_called_once()
        self.game.water_crop.assert_not_called()
        self.model.complete.assert_called_once()

    def test_at_most_three_plans_with_no_repeat_of_blocked_crop(self):
        self.game.move.return_value = False
        with self.assertRaisesRegex(StopRun, "3 次规划"):
            self.command("把下排全部浇完")
        self.assertEqual(self.model.complete.call_count, 3)
        payloads = [json.loads(c.args[0]["messages"][1]["content"]) for c in self.model.complete.call_args_list]
        self.assertEqual([len(item["eligible"]) for item in payloads], [7, 6, 5])
        self.assertEqual(len(payloads[-1]["world"]["unreachable"]), 2)
        self.game.water_crop.assert_not_called()

    def test_missing_resources_or_wrong_save_never_send_a_request(self):
        for invalid in (dict(WaterLeft=0), dict(SaveId="other")):
            with self.subTest(invalid=invalid), patch.dict(self.farm.raw, invalid):
                with self.assertRaises(StopRun):
                    self.command("把剩下的全部浇完")
                self.assert_read_only()
                self.model.complete.assert_not_called()

    def test_entire_remaining_field_one_call(self):
        self.command("浇上排最右三株")
        self.assertEqual(len(self.command("把所有缺水的作物浇完，尽量少走路")), 13)
        self.model.complete.assert_called_once()
        self.assertEqual(self.farm.raw["WaterLeft"], 24)
        self.assertEqual(self.farm.player["Stamina"], 238)

    def test_lost_ack_after_watering_stops_batch_even_when_wet(self):
        def lost_ack(*args):
            self.farm.water_crop(*args)
            raise RequestTimeout("第一株已浇湿，但回执丢失")

        self.game.water_crop.side_effect = lost_ack
        with self.assertRaises((StopRun, AdapterError)):
            self.command("浇上排最右边三株")
        self.model.complete.assert_called_once()
        self.game.water_crop.assert_called_once_with(67, 18, "472")
        self.assertIsNone(SessionMemory(self.root).latest(self.farm.observe()))
