"""在离线农场验证网页与 CLI 共用的任务入口、选择和停止边界。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from agent.dispatch import dispatch
from agent.runners.choices import select
from runtime import paths
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.recorder import Recorder
from tests.test_batch import reply as water_reply
from tests.test_care_runner import MixedFarm
from tests.test_care_runner import reply as care_reply
from tests.test_journey import JourneyFarm
from tests.test_runner import SimFarm


class PanelDispatchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        for swap in (patch("time.sleep"), patch("builtins.print"),
                     patch("sys.stdin.isatty", side_effect=AssertionError("网页不读取终端")),
                     patch("agent.runners.watering.Bailian", return_value=Mock(complete=Mock(side_effect=water_reply))),
                     patch("agent.runners.care.Bailian", return_value=Mock(complete=Mock(side_effect=care_reply)))):
            swap.start()
            self.addCleanup(swap.stop)

    def run_task(self, text, farm, *, choose=lambda labels: None, authorize=None, cancelled=None):
        self.events = []
        with game_lock(self.root):
            log = Recorder(self.root, notify=self.events.append, cancelled=cancelled)
            return dispatch(text, farm, log, authorize=authorize, choose=choose)

    def test_explicit_root_shares_cli_lock(self):
        with patch.object(paths, "RUNS", self.root), game_lock(), self.assertRaises(StopRun):
            with game_lock(self.root):
                self.fail("重复获得游戏锁")

    def test_web_choice_cannot_select_by_default_or_during_preview(self):
        log = Recorder(self.root)
        for invalid in (None, -1, True, "0", 2):
            choose = Mock(return_value=invalid)
            self.assertIsNone(select(["上排", "下排"], log, preview=False, choose=choose))
            choose.assert_called_once_with(["上排", "下排"])
        choose = Mock(return_value=0)
        self.assertIsNone(select(["上排"], log, preview=True, choose=choose))
        choose.assert_not_called()

    def test_v3_followup_waits_for_an_explicit_zero_based_choice(self):
        farm = SimFarm()
        text = "浇上排最右三株"
        self.assertEqual(self.run_task(text, farm), ["A9", "A8", "A7"])
        before = farm.observe()
        choose = Mock(return_value=None)
        self.assertEqual(self.run_task(text, farm, choose=choose), [])
        self.assertEqual(self.events[-1]["status"], "choice")
        self.assertEqual(farm.observe(), before)
        choose.assert_called_once_with(["继续往左浇三株（A6、A5、A4）", "浇完上排剩余六株", "浇完全部剩余十三株"])
        self.assertEqual(self.run_task(text, farm, choose=lambda labels: 0), ["A6", "A5", "A4"])

    def test_v4_followup_uses_the_recorder_history_and_only_waters_seedlings(self):
        farm = MixedFarm()
        self.run_task("只收获上排的防风草", farm)
        before = farm.observe()
        choose = Mock(return_value=None)
        self.assertEqual(self.run_task("继续", farm, choose=choose), [])
        self.assertEqual(farm.observe(), before)
        choose.assert_called_once_with(["收获剩余成熟作物", "只给缺水幼苗浇水", "打理全部剩余作物"])
        done = self.run_task("继续", farm, choose=lambda labels: 1)
        self.assertCountEqual([item["target"] for item in done], ["A4", "A5", "B4", "B5"])
        self.assertTrue(all(item["skill"] == "water_crop" for item in done))

    def test_v6_passes_approval_before_any_travel_or_trade(self):
        farm = JourneyFarm()
        before = farm.observe()
        authorize = Mock(return_value=0)
        self.run_task("买五颗防风草种子", farm, authorize=authorize)
        self.assertEqual(authorize.call_args.args[0].payable, 100)
        self.assertEqual(farm.observe(), before)
        self.assertFalse(any(row["event"] == "action" for row in self.events))

    def test_water_and_care_stop_before_planning_or_after_one_verified_job(self):
        for text, factory, event in (("浇上排最右三株", SimFarm, "progress"),
                                     ("打理农场", MixedFarm, "skill_result")):
            with self.subTest(text=text):
                farm = factory()
                before = farm.observe()
                with self.assertRaises(StopRun):
                    self.run_task(text, farm, cancelled=lambda: True)
                self.assertFalse(any(row["event"] == "model_request" for row in self.events))
                self.assertEqual(farm.observe(), before)
                with self.assertRaises(StopRun):
                    self.run_task(text, farm, cancelled=lambda: any(r["event"] == event for r in self.events))
                self.assertEqual(self.events[-1]["status"], "stopped")
                self.assertEqual(len(self.events[-1]["completed"]), 1)
