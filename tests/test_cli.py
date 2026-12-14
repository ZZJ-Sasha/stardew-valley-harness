import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import main
from watering.evaluator import StopRun


class CommandTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for change in (patch.object(main, "RUNS", Path(temporary.name)), patch("builtins.print")):
            change.start()
            self.addCleanup(change.stop)

    def invoke(self, *args):
        with patch.object(sys, "argv", ["main.py", *args]):
            return main.main()

    def test_preview_and_live_routes_are_distinct(self):
        with patch("agent.batch.BatchRunner") as runner:
            for command in ("plan", "agent"):
                self.assertEqual(self.invoke(command, "浇两株"), 0)
                runner.return_value.run.assert_called_with("浇两株", preview=command == "plan")
            self.assertEqual(runner.call_count, 2)

    def test_replay_needs_no_game_or_model(self):
        with patch("main.StarDojoAdapter") as game, patch("agent.model.Bailian") as model, \
                patch("agent.replay.replay") as replay:
            self.assertEqual(self.invoke("replay", "sample"), 0)
            replay.assert_called_once_with(main.RUNS, "sample")
            game.assert_not_called()
            model.assert_not_called()

    def test_v1_and_agent_share_the_same_lock(self):
        with main.game_lock(), patch("agent.model.Bailian") as model, patch("main.Harness") as skill:
            self.assertEqual(self.invoke("agent", "浇一株"), 1)
            self.assertEqual(self.invoke("water-one"), 1)
            model.assert_not_called()
            skill.assert_not_called()

    def test_v1_works_without_key(self):
        from tests.test_runner import SimFarm
        with patch("agent.model.project_key", side_effect=StopRun("无密钥")), patch("main.Harness") as skill, \
                patch("main.StarDojoAdapter", return_value=SimFarm()):
            self.assertEqual(self.invoke("water-one"), 0)
            skill.return_value.run.assert_called_once_with()
            self.assertEqual(self.invoke("agent", "检查有没有漏浇"), 0)
            self.assertEqual(self.invoke("agent", "浇一株"), 1)
