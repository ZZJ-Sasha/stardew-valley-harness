from dataclasses import replace
from unittest import TestCase

from agent.preflight.journey import budget
from agent.preflight.production import max_batch
from agent.tasks.journey import handles, parse_journey
from game.farm import Farm
from game.observation import inspect
from game.world import inspect_world
from runtime.errors import StopRun
from tests.test_navigation import frame6


class JourneyPlanTests(TestCase):
    def setUp(self):
        raw = frame6()
        self.world = inspect_world(raw)
        self.farm = Farm(inspect(raw))

    def test_navigation_survey_and_existing_task_routing(self):
        for text in ("去皮埃尔杂货店", "返回农场", "查看当前地图和金币", "检查采购进度",
                     "检查一下农场", "继续", "买五颗防风草种子", "只清理下排杂物"):
            self.assertTrue(handles(text))
        for text in ("浇上排两株", "成熟的收获，缺水的浇水", "检查还有没有成熟的作物"):
            self.assertFalse(handles(text))

    def test_explicit_vs_automatic(self):
        for text, amount in (("帮我种五格防风草", 3), ("种五格防风草，最多花40金", 2),
                             ("买五颗防风草种子，回来种五格", 5), ("种两格防风草", 0),
                             ("种五格防风草，不买种子", 0), ("只播种防风草", 0)):
            with self.subTest(text=text):
                self.assertEqual(budget(parse_journey(text), self.world, self.farm).purchase, amount)
        self.assertEqual(parse_journey("去商店买三颗羽衣甘蓝种子，回来种植").production.quantity, 3)
        self.assertEqual(parse_journey("买两颗防风草种子然后返回农场").mode, "buy_return")
        self.assertEqual(parse_journey("买三颗防风草种子，最多花一百金").cap, 100)

    def test_invalid_authorizations(self):
        for text in ("别买五颗防风草种子", "买两颗防风草种子，回来种五格羽衣甘蓝", "买五颗白菜种子",
                     "买五颗羽衣甘蓝种子卖掉", "去商店买种子", "买0颗防风草种子",
                     "种五格防风草，最多花100金，不买", "去商店买五颗防风草种子\n再买三颗羽衣甘蓝"):
            with self.subTest(text=text), self.assertRaises(StopRun):
                parse_journey(text)

    def test_constraint_budget_no_invented_inventory(self):
        task = parse_journey("帮我种五格防风草")
        self.assertEqual(max_batch(self.farm.state, task.production.jobs(self.farm), task.seed), 2)
        for world, expected in ((replace(self.world, money=21), 3), (replace(self.world, time=1700), 2)):
            plan = budget(task, world, self.farm)
            self.assertEqual(plan.feasible, expected)
            self.assertEqual(plan.purchase, expected-2)
        limited = Farm(replace(self.farm.state, water_left=2, stamina=7))
        self.assertEqual(budget(task, self.world, limited).purchase, 1)
        self.assertEqual(self.world.seeds["472"], 2)
        self.assertEqual(budget(parse_journey("在 A1 种羽衣甘蓝"), self.world, self.farm).purchase, 0)
        no_room = replace(self.world, bag=tuple(s for s in self.world.bag if s))
        self.assertEqual(budget(parse_journey("买三颗羽衣甘蓝种子"), no_room, None).purchase, 0)
