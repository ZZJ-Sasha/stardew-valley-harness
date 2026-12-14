"""在模拟游戏上贯通 CLI、断点和实机判分；不连接游戏或百炼。"""

import io
import json
import sys
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import main
from game.observation import inspect
from runtime import paths
from runtime.errors import StopRun
from runtime.replay import replay
from tests import live_v6 as live
from tests.test_journey import JourneyFarm
from tests.test_production_runner import reply


class LiveV6Tests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runs = Path(folder.name) / "runs"
        self.game = JourneyFarm()
        for swap in (patch.object(paths, "RUNS", self.runs), patch.object(live, "RUNS", self.runs),
                     patch.object(main, "StarDojoAdapter", return_value=self.game), patch("time.sleep"),
                     patch("agent.runners.production.Bailian", return_value=Mock(complete=Mock(side_effect=reply)))):
            swap.start()
            self.addCleanup(swap.stop)
        live.check_initial(self.game.observe())

    def invoke(self, command, *texts):
        with patch.object(sys, "argv", ["main.py", command, *texts]), redirect_stdout(io.StringIO()) as output:
            code = main.main()
        self.assertEqual(code, 0, output.getvalue())
        return output.getvalue()

    def run_case(self, case, *, repeat=False, resume=None):
        before = self.game.observe()
        paths = []
        if resume:
            with redirect_stdout(io.StringIO()):
                paths.append(live.interrupt(self.game, case, resume == "partial-resume"))
        output = self.invoke("agent", "继续" if resume else case.text)
        paths.append(Path(output.splitlines()[0].removeprefix("[记录] ")))
        after = self.game.observe()
        report = live.verify(paths, case, before, after, repeat=repeat)
        self.assertFalse(report["failed"], report)
        return paths, before, after

    def test_complete_and_duplicate_against_real_scoring(self):
        for key, case in live.CASES.items():
            with self.subTest(key=key):
                self.game.__init__()
                self.game.raw["LoadId"] = format(list(live.CASES).index(key), "032x")
                self.run_case(case)
                self.run_case(case, repeat=True)

    def test_subtasks_keep_player_in_shop_then_return(self):
        for case in live.SPLIT:
            self.run_case(case)
            if case.bought:
                self.run_case(case, repeat=True)
                self.assertIn("SeedShop", self.invoke("observe"))
                self.assertIn("400 G", self.invoke("agent", "查看采购进度"))
        self.assertEqual(self.game.player["Money"], 400)

    def test_interruptions_use_real_checkpoint_and_zero_model_resume(self):
        for index, name in enumerate(live.RESUME):
            with self.subTest(name=name):
                self.game.__init__()
                self.game.raw["LoadId"] = format(index, "032x")
                self.run_case(live.CASES["auto"], resume=name)

    def test_stopped_before_send_cannot_hide_a_missing_receipt(self):
        case = live.CASES["auto"]
        folders, before, _ = self.run_case(case, resume="partial-resume")
        first, second = ([json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
                         for folder in folders)
        preview = deepcopy(next(event for event in second if event.get("phase") == "before_buy_seed"))
        first.insert(-1, preview)
        self.assertTrue(live._trades(first + second, case, before))
        preview["observation"]["Player"]["Money"] -= 20
        self.assertFalse(live._trades(first + second, case, before))
        preview["observation"]["Player"]["Money"] += 20
        first.insert(-1, dict(event="action", name="buy_seed", args=["472", 20], step=preview["step"]))
        self.assertFalse(live._trades(first + second, case, before))

    def test_replay_and_evidence_fail_on_corrupted_transaction_or_route(self):
        case = live.CASES["auto"]
        paths, before, after = self.run_case(case)
        with redirect_stdout(io.StringIO()) as out:
            replay(self.runs, paths[0].name)
        text = out.getvalue()
        for expected in ("金币 500 G", "金币 440 G", "SeedShop", "buy_seed", "任务结果"):
            self.assertIn(expected, text)
        self.assertNotIn("[其他事件]", text)
        log = paths[0] / "events.jsonl"
        events = [json.loads(line) for line in log.read_text().splitlines()]
        purchase = next(r for r in events if r.get("phase") == "after_buy_seed")
        self.assertNotIn("Name", purchase["observation"]["Player"])
        purchase["observation"]["Player"]["Money"] = 499
        arrival = next(r for r in events if r.get("phase") == "after_travel")
        arrival["observation"]["Player"]["Location"] = "Beach"
        log.write_text("\n".join(json.dumps(e) for e in events))
        failures = live.verify(paths, case, before, after)["failed"]
        self.assertIn("交易核验", failures)
        self.assertIn("往返路线", failures)

    def test_preview_never_writes_progress_or_moves(self):
        before = self.game.observe()
        self.assertIn("SeedShop", self.invoke("plan", "帮我种五格防风草"))
        self.assertEqual(before, self.game.observe())
        self.assertFalse((self.runs / "session.sqlite3").exists())

    def test_farm_guard_still_rejects_transit_and_mismatched_save(self):
        raw = self.game.observe()
        self.assertEqual(inspect(raw).money, 500)
        for change in ({"JourneyV6": False}, {"Transit": True}, {"PierreShop": True},
                       {"ProductionV5": False}, {"SaveId": "596780005"}):
            with self.assertRaises(StopRun):
                inspect(raw | change)
        for change in ({"Money": True}, {"Money": -1}, {"Location": "Town"}):
            with self.assertRaises(StopRun):
                inspect(raw | {"Player": raw["Player"] | change})

    def test_acceptance_does_not_exit_existing_game(self):
        game = Mock()
        game.observe.return_value = self.game.observe()
        with self.assertRaises(StopRun):
            live.load_sample(game)
        game._request.assert_not_called()
