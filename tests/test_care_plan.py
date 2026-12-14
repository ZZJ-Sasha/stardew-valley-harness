import json
from dataclasses import replace
from unittest import TestCase

from agent.planning.care import request, validate
from agent.tasks.care import parse_care
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun
from tests.test_farm_state import mixed_frame
from tests.test_planner import answer


class CarePlanTests(TestCase):
    def setUp(self):
        self.farm = Farm(inspect(mixed_frame()))

    def test_chinese_intents_and_limits(self):
        for text, expected in [
            ("帮我打理一下今天的农场", "A1 A2 A3 A4 A5 B1 B2 B3 B4 B5"),
            ("成熟的收获，缺水的浇水", "A1 A2 A3 A4 A5 B1 B2 B3 B4 B5"),
            ("只收获上排的防风草", "A2 A3"),
            ("把上排成熟的作物收获", "A1 A2 A3"),
            ("再收获下排的", "B1 B2 B3"),
            ("收获离我最近的两株成熟作物", "A3 A2"),
            ("把成熟的作物全部收获", "A1 A2 A3 B1 B2 B3"),
            ("收获羽衣甘蓝", "A1"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(list(parse_care(text).jobs(self.farm)), expected.split())
        for text in ("检查一下农场", "检查还有没有成熟的作物", "收获完成了吗？"):
            self.assertEqual(parse_care(text).mode, "survey")
        for text in ("剩下缺水的全部浇一下", "继续", "浇上排最右三株", "检查农场，把漏浇的补上"):
            self.assertIsNone(parse_care(text))
        for text in ("不要收获", "只收获西瓜", "收获B8", "收获未成熟作物", "收获后出售",
                     "收获番茄，缺水的浇水", "收获还没浇水的作物", "打理农场里的白菜"):
            with self.assertRaises(StopRun):
                parse_care(text)

    def test_planner_must_not_change_jobs_or_order(self):
        cmd = "先浇水，再收获"
        task = parse_care(cmd)
        jobs = task.jobs(self.farm)
        req = request(cmd, task, self.farm, jobs, [], [])
        self.assertNotIn("ScreenShot", str(req))
        self.assertNotIn("Agent V4", str(req))
        groups = json.loads(req["messages"][1]["content"])["eligible"]
        groups = [{"skill": k, "targets": v} for k, v in groups.items()][::-1]
        plan = dict(strategy="water_first", route="nearest_first", tasks=groups, reason="先浇水")

        def read(**changes):
            return validate(replace(answer(), content=json.dumps(plan | changes)), task, self.farm, jobs)
        self.assertEqual([s["skill"] for s in read().steps[:4]], ["water_crop"] * 4)
        for change in ({"strategy": "harvest_first"}, {"tasks": groups[::-1]}, {"tasks": groups[1:]},
                       {"tasks": [*groups, groups[0]]}, {"route": "unknown"}, {"extra": "ignored"},
                       {"tasks": [dict(skill="water_crop", targets=["A1"]), *groups[1:]]},
                       {"tasks": [dict(skill="water_crop", targets=["A4"] * 4), *groups[1:]]}):
            with self.assertRaises(StopRun):
                read(**change)

    def test_no_harvest_without_a_verified_plugin(self):
        raw = dict(mixed_frame(), SaveId="396780002", HarvestV4=False)
        raw["Player"]["Name"] = "Agent Farming"
        with self.assertRaises(StopRun):
            parse_care("帮我打理农场").jobs(Farm(inspect(raw)))
