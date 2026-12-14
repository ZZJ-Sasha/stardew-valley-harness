import json
from dataclasses import replace
from unittest import TestCase

from agent.planning.watering import batch_request, read_strategy
from agent.tasks.watering import parse_task
from runtime.errors import StopRun
from tests.test_planner import answer, sample


class StrategyTests(TestCase):
    def test_one_request_per_batch(self):
        text = "把下排全部浇完"
        task = parse_task(text)
        req = batch_request(text, task, sample(), [], ["B1", "B2"])
        self.assertFalse(req["extra_body"]["enable_thinking"])
        fmt = req["response_format"]["json_schema"]
        self.assertTrue(fmt["strict"])
        self.assertNotIn("target", fmt["schema"]["properties"])
        self.assertEqual(fmt["schema"]["properties"]["quantity"], {"type": "null"})
        self.assertNotIn("SaveId", str(req))
        self.assertNotIn("ScreenShot", str(req))

    def test_invalid_route_or_constraint_never_accepted(self):
        task = parse_task("从右往左浇水，水壶至少保留 10 份水")
        ok = dict(action="water_crops", scope="all", quantity=None, minimum_stamina=1,
                  minimum_water=10, maximum_water=None, strategy="right_to_left", reason="从右侧开始")
        response = replace(answer(), content=json.dumps(ok))
        self.assertEqual(read_strategy(response, task).strategy, "right_to_left")
        for change in (dict(scope="A"), dict(quantity=3), dict(minimum_water=0), dict(minimum_stamina=True),
                       dict(strategy="snake"), dict(action="use"), dict(target="A1"), dict(reason="\x1b")):
            with self.subTest(change=change), self.assertRaises(StopRun):
                read_strategy(replace(response, content=json.dumps(ok | change)), task)
        for invalid in (replace(response, content="no"), replace(response, finish_reason="length")):
            with self.assertRaises(StopRun):
                read_strategy(invalid, task)
