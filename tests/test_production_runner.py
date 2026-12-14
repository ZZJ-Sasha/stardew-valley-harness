import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.model import Bailian, Response
from agent.production_runner import ProductionRunner
from tests.test_land_skills import ProductionFarm
from watering.adapter import RequestTimeout, StarDojoAdapter
from watering.evaluator import StopRun
from watering.recorder import Recorder


LOWER = "把下排六格可用土地全部种上防风草"
AUTO = "帮我种五格防风草"


def reply(req):
    data = json.loads(req["messages"][1]["content"])
    ordered = sorted(data["candidates"], key=lambda c: c["stamina"])
    targets = [c["id"] for c in ordered[:data["quantity"]]]
    plan = dict(strategy="balanced", route="left_to_right", targets=targets, reason="减少整地消耗")
    return Response(req["model"], json.dumps(plan), 20, 800, 91, .00023, "stop")


class ProductionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        for name in ("time.sleep", "builtins.print"):
            change = patch(name)
            change.start()
            self.addCleanup(change.stop)
        self.farm = ProductionFarm()
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.farm)
        self.model = Mock(spec_set=Bailian)
        self.model.complete.side_effect = reply

    def command(self, text, preview=False):
        self.model.reset_mock()
        self.game.reset_mock()
        log = Recorder(self.root)
        self.directory = log.directory
        return ProductionRunner(self.game, self.model, log).run(text, preview=preview)

    def end(self, status):
        records = [json.loads(s) for s in (self.directory / "events.jsonl").read_text().splitlines()]
        self.assertEqual(records[-1]["event"], "task_end")
        self.assertEqual(records[-1]["status"], status)
        self.assertEqual(records[-1]["calls"], self.model.complete.call_count)
        return records[-1]

    def readonly(self):
        self.assertTrue(all(c == call.observe() for c in self.game.method_calls))

    def test_each_cell_finishes_before_next(self):
        done = self.command(LOWER)
        self.assertEqual(len(done), 18)
        self.assertEqual([d["skill"] for d in done[:4]],
                         ["clear_weeds", "till_soil", "plant_seed", "water_crop"])
        self.assertEqual([d["target"] for d in done if d["skill"] == "plant_seed"],
                         ["B1", "B2", "B3", "B4", "B5", "B6"])
        self.assertEqual(self.farm.raw["WaterLeft"], 35)
        self.end("success")

    def test_survey_and_preview(self):
        self.command("检查还有哪些没种完")
        self.readonly()
        self.model.complete.assert_not_called()
        self.command(LOWER, True)
        self.readonly()
        self.model.complete.assert_called_once()
        self.end("preview")
        self.assertFalse((self.root / "session.sqlite3").exists())

    def test_clear_till_then_plant(self):
        for task, act, count in (("只清理下排的杂物", "clear_", 3),
                                 ("把已经清理好的土地锄好", "till_soil", 6),
                                 ("只播种羽衣甘蓝", "plant_seed", 10)):
            done = self.command(task)
            self.assertEqual(len(done), count)
            self.assertTrue(all(d["skill"].startswith(act) for d in done))
            self.end("success")
        self.assertEqual(self.farm.raw["WaterLeft"], 40)

    def test_partial_reserves_whole_chain(self):
        self.farm.bag[5]["Quantity"] = 1
        done = self.command(LOWER)
        self.end("partial")
        self.assertEqual([d["target"] for d in done], ["B6"])
        self.assertTrue(self.farm.land["B1"]["occupied"])

    def test_missing_tool_other_cells_continue(self):
        self.farm.bag[0] = None
        done = self.command(LOWER)
        self.end("partial")
        self.assertEqual({d["target"] for d in done}, {"B1", "B3", "B4", "B5", "B6"})

    def test_no_water_only_pre_wet_and_no_spare_seed(self):
        self.farm.raw["WaterLeft"] = 0
        done = self.command(AUTO)
        self.assertEqual([d["target"] for d in done], ["B6"])
        self.end("partial")
        self.farm.bag[5] = None
        self.assertFalse(self.command("种一格防风草"))
        self.readonly()
        self.model.complete.assert_not_called()
        self.end("partial")

    def test_unreachable_only_reorders_remaining_locked_cells(self):
        self.farm.blocked.update({(59, 18), (59, 20), (58, 19), (60, 19)})
        done = self.command("在B1和B4种防风草")
        self.assertEqual({d["target"] for d in done}, {"B4"})
        self.assertEqual(self.model.complete.call_count, 2)
        self.end("partial")

    def test_unknown_result_stops_once(self):
        self.game.plant_seed.side_effect = RequestTimeout("丢失回执")
        with self.assertRaises(RequestTimeout):
            self.command("在B4和B5种防风草")
        self.game.plant_seed.assert_called_once()
        self.game.water_crop.assert_not_called()
        self.end("stopped")

    def test_changes_during_planning(self):
        def changed(request):
            self.farm.land["B6"]["watered"] = False
            return reply(request)
        self.model.complete.side_effect = changed
        with self.assertRaises(StopRun):
            self.command("在B2种防风草")
        self.readonly()
        self.end("stopped")
