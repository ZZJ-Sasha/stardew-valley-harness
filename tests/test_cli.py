import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import main
from runtime import paths
from runtime.errors import StopRun
from runtime.lock import game_lock


class CommandTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for change in (patch.object(paths, "RUNS", Path(temporary.name)), patch("builtins.print")):
            change.start()
            self.addCleanup(change.stop)

    def invoke(self, *args):
        with patch.object(sys, "argv", ["main.py", *args]):
            return main.main()

    def test_preview_and_live_routes_are_distinct(self):
        with patch("agent.runners.watering.BatchRunner") as runner:
            for command in ("plan", "agent"):
                self.assertEqual(self.invoke(command, "浇两株"), 0)
                runner.return_value.run.assert_called_with("浇两株", preview=command == "plan")
            self.assertEqual(runner.call_count, 2)

    def test_replay_needs_no_game_or_model(self):
        with patch("main.StarDojoAdapter") as game, patch("agent.llm.bailian.Bailian") as model, \
                patch("runtime.replay.replay") as replay:
            self.assertEqual(self.invoke("replay", "sample"), 0)
            replay.assert_called_once_with(paths.RUNS, "sample")
            game.assert_not_called()
            model.assert_not_called()

    def test_production_does_not_fall_through_to_watering(self):
        from tests.test_farm_state import mixed_frame
        with patch("main.StarDojoAdapter") as adapter, patch("agent.runners.watering.BatchRunner") as water, \
                patch("agent.runners.care.CareRunner") as care, patch("agent.runners.production.Bailian") as model:
            adapter.return_value.observe.return_value = mixed_frame()
            for text in ("种五格防风草并浇水", "种五格白菜并浇水", "只清理下排的杂物"):
                self.assertEqual(self.invoke("agent", text), 1)
            model.assert_not_called()
            water.assert_not_called()
            care.assert_not_called()
            self.assertTrue(all(c[0] == "observe" for c in adapter.return_value.method_calls))

    def test_v5_cli_plan_survey_resume_and_extra(self):
        from tests.test_land_skills import ProductionFarm
        from tests.test_production_runner import reply
        game = ProductionFarm()
        with patch("main.StarDojoAdapter", return_value=game), patch("time.sleep"), \
                patch("agent.runners.production.Bailian") as model, patch("agent.runners.watering.BatchRunner") as water:
            model.return_value.complete.side_effect = reply
            self.assertEqual(self.invoke("plan", "在B4种羽衣甘蓝"), 0)
            self.assertIsNone(game.land["B4"]["seed_id"])
            self.assertEqual(self.invoke("agent", "在B4种羽衣甘蓝"), 0)
            self.assertTrue(game.land["B4"]["watered"])
            self.assertEqual(game.bag[6]["Quantity"], 14)
            for text in ("检查一下农场", "检查还有哪些没种完", "继续", "在 B4 种羽衣甘蓝"):
                self.assertEqual(self.invoke("agent", text), 0)
            self.assertEqual(model.return_value.complete.call_count, 2)
            self.assertEqual(self.invoke("agent", "再种一格"), 0)
            self.assertEqual(game.bag[6]["Quantity"], 13)
            self.assertEqual(game.bag[5]["Quantity"], 15)
            water.assert_not_called()

    def test_farm_management_and_water_use_separate_paths(self):
        with patch("agent.runners.watering.BatchRunner") as water, patch("agent.runners.care.CareRunner") as care:
            self.assertEqual(self.invoke("plan", "成熟的收获，缺水的浇水"), 0)
            care.return_value.run.assert_called_once_with("成熟的收获，缺水的浇水", preview=True)
            water.assert_not_called()
            self.assertEqual(self.invoke("agent", "把上排剩下的全部浇完"), 0)
            water.return_value.run.assert_called_once_with("把上排剩下的全部浇完", preview=False)

    def test_inspect_mixed_farm_without_a_key_or_action(self):
        from tests.test_farm_state import mixed_frame
        with patch("main.StarDojoAdapter") as game, patch("agent.runners.care.Bailian") as model:
            game.return_value.observe.return_value = mixed_frame()
            self.assertEqual(self.invoke("agent", "检查还有没有成熟的作物"), 0)
            model.assert_not_called()
            self.assertEqual([c[0] for c in game.return_value.method_calls], ["observe"])

    def test_v1_and_agent_share_the_same_lock(self):
        with game_lock(), patch("agent.llm.bailian.Bailian") as model, patch("main.WateringHarness") as skill:
            self.assertEqual(self.invoke("agent", "浇一株"), 1)
            self.assertEqual(self.invoke("water-one"), 1)
            model.assert_not_called()
            skill.assert_not_called()

    def test_v1_works_without_key(self):
        from tests.test_runner import SimFarm
        with patch("agent.llm.bailian.project_key", side_effect=StopRun("无密钥")), patch("main.WateringHarness") as skill, \
                patch("main.StarDojoAdapter", return_value=SimFarm()):
            self.assertEqual(self.invoke("water-one"), 0)
            skill.return_value.run.assert_called_once_with()
            self.assertEqual(self.invoke("agent", "检查有没有漏浇"), 0)
            self.assertEqual(self.invoke("agent", "浇一株"), 1)
