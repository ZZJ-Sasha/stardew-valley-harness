import json
from dataclasses import replace
from unittest import TestCase

from agent.planning.production import request, validate
from agent.tasks.production import ProductionTask, parse_production
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun
from tests.test_planner import answer
from tests.v5_fixture import frame5


class ProductionIntentTests(TestCase):
    def test_natural_language(self):
        for text, expected in [
            ("帮我种五格防风草", ProductionTask("grow", "472", quantity=5)),
            ("先种两格防风草再浇水", ProductionTask("grow", "472", quantity=2)),
            ("把下排六格可用土地全部种上防风草", ProductionTask("grow", "472", "B", 6)),
            ("在上排种三格羽衣甘蓝", ProductionTask("grow", "477", "A", 3)),
            ("种五格防风草，尽量节省体力", ProductionTask("grow", "472", quantity=5, preference="save_energy")),
            ("种3格防风草，尽量少走路", ProductionTask("grow", "472", quantity=3, preference="short_walk")),
            ("只清理下排的杂物", ProductionTask("clear", scope="B")),
            ("把已经清理好的土地锄好", ProductionTask("till")),
            ("只在已锄好的土地播种防风草", ProductionTask("plant", "472")),
            ("只播种", ProductionTask("plant", "472")),
            ("只播种羽衣甘蓝", ProductionTask("plant", "477")),
            ("再种两格防风草", ProductionTask("grow", "472", quantity=2, extra=True)),
            ("再种五格", ProductionTask("grow", quantity=5, extra=True)),
            ("检查还有哪些土地没有种完", ProductionTask("survey")),
            ("继续种植", ProductionTask("resume")),
            ("在 a2 和 B4 种羽衣甘蓝并浇水", ProductionTask("grow", "477", quantity=2, ids=("A2", "B4"))),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_production(text), expected)

    def test_other_routes_and_unsupported_commands(self):
        for text in ("继续", "检查一下农场", "打理一下今天的农场", "浇上排最右三株", "浇所有地块",
                     "检查有没有漏浇", "先浇水，再收获", "成熟的收获，缺水的浇水", "收获防风草"):
            with self.subTest(text=text):
                self.assertIsNone(parse_production(text))
        for text in ("种五格", "种0格防风草", "种半格防风草", "禁止种植防风草并浇水", "种五格白菜再浇水",
                     "在上排种三格防风草和下排两格羽衣甘蓝", "种五格防风草，不浇水", "只播种并浇水",
                     "只清理下排的杂草", "种五格防风草后收获", "种A2和A2防风草", "在上排B3种防风草",
                     "在A2到A5种羽衣甘蓝", "种A10防风草", "种B8防风草", "先浇水再种两格防风草",
                     "种两格防风草，然后过夜", "清理全部树桩", "购买种子再浇水", "种两格番茄并浇水",
                     "种五格防风草，最多用一份水", "种两格防风草，尽量省体力并少走路", "再种八格未知作物"):
            with self.subTest(text=text), self.assertRaises(StopRun):
                parse_production(text)


class ProductionPlanTests(TestCase):
    def setUp(self):
        self.farm = Farm(inspect(frame5()))
        self.text = "在下排种两格羽衣甘蓝"
        self.task = parse_production(self.text)
        self.jobs = self.task.jobs(self.farm)

    @staticmethod
    def reply(**changes):
        data = dict(strategy="balanced", route="left_to_right", targets=["B6", "B3"], reason="先处理近处")
        return replace(answer(), content=json.dumps(data | changes))

    def test_schema_limits_targets_and_excludes_private_observation(self):
        req = request(self.text, self.task, self.farm, self.jobs, 2)
        for field in ("Agent V5", "SaveId", "LoadId", "ScreenShot", "ALIYUN_API_KEY", self.farm.state.load_id):
            self.assertNotIn(field, str(req))
        body = json.loads(req["messages"][1]["content"])
        self.assertEqual(body["seed_id"], "477")
        self.assertEqual(body["resources"]["seed_count"], 15)
        self.assertEqual(body["quantity"], 2)
        self.assertEqual(body["candidates"][-1]["water"], 0)
        self.assertEqual(body["candidates"][2]["tools"], ["Pickaxe", "Hoe", "Watering Can"])
        schema = req["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertFalse(schema["schema"]["additionalProperties"])
        field = schema["schema"]["properties"]["targets"]
        self.assertEqual((field["minItems"], field["maxItems"]), (2, 2))
        self.assertEqual(field["items"]["enum"], list(self.jobs))

    def test_selection_and_route(self):
        for path in ("left_to_right", "right_to_left", "nearest_first", "snake"):
            plan = validate(self.reply(route=path), self.task, self.farm, self.jobs, 2)
            self.assertEqual(plan.targets, ["B3", "B6"] if path == "left_to_right" else ["B6", "B3"])
        for change in (dict(targets=["B2", "A2"]), dict(targets=["B6"]), dict(targets=["B1", "B1"]),
                       dict(targets=["B1", "B2", "B3"]), dict(seed_id="472"), dict(targets=["B2", []]),
                       dict(targets=["B1", "B7"]), dict(strategy="skip"), dict(reason="  "),
                       dict(reason="abc\x1b"), dict(route="bad"), dict(steps=["clear_twig"])):
            with self.subTest(change=change), self.assertRaises(StopRun):
                validate(self.reply(**change), self.task, self.farm, self.jobs, 2)
        for invalid in (replace(self.reply(), finish_reason="length"), replace(self.reply(), content="{}"),
                        replace(self.reply(), content="{")):
            with self.assertRaises(StopRun):
                validate(invalid, self.task, self.farm, self.jobs, 2)
        with self.assertRaises(StopRun):
            validate(self.reply(targets=["B6", "B3"]), self.task, self.farm,
                     {"B6": self.jobs["B6"], "B5": self.jobs["B5"]}, 2)

    def test_locked_preferences(self):
        task = replace(self.task, preference="short_walk")
        req = request(self.text, task, self.farm, self.jobs, 2)
        fields = req["response_format"]["json_schema"]["schema"]["properties"]
        self.assertEqual(fields["route"]["enum"], ["nearest_first"])
        self.assertEqual(fields["strategy"]["enum"], ["short_walk"])
        for choice in (dict(strategy="short_walk"), dict(route="nearest_first")):
            with self.assertRaises(StopRun):
                validate(self.reply(**choice), task, self.farm, self.jobs, 2)

    def test_candidate_budget_and_total_budget(self):
        raw = frame5()
        raw["Player"]["Inventory"][0] = None
        raw["WaterLeft"] = 1
        farm = Farm(inspect(raw))
        req = request(self.text, self.task, farm, self.jobs, 2)
        candidates = json.loads(req["messages"][1]["content"])["candidates"]
        self.assertNotIn("B2", [c["id"] for c in candidates])
        self.assertEqual(validate(self.reply(), self.task, farm, self.jobs, 2).targets, ["B3", "B6"])
        for pair in (["B2", "B6"], ["B3", "B4"]):
            with self.assertRaises(StopRun):
                validate(self.reply(targets=pair), self.task, farm, self.jobs, 2)
        with self.assertRaises(StopRun):
            request(self.text, self.task, Farm(replace(farm.state, water_left=0)), self.jobs, 2)
