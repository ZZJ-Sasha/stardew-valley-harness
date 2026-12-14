from unittest import TestCase

from agent.tasks import parse_task, targets
from tests.test_planner import sample
from watering.evaluator import StopRun


class TaskTests(TestCase):
    def setUp(self):
        self.farm = sample()

    def wet(self, *names):
        for name in names:
            goal = self.farm.goal(name)
            self.farm.state.crops[goal.tile] = (goal.seed, True)

    def test_spatial_selection(self):
        for text, expected in [
            ("浇上排最左边三株", "A1 A2 A3"),
            ("浇下排最右边两株", "B7 B6"),
            ("浇离我最近的三株干作物", "A6 A5 A7"),
            ("浇上排中间三株", "A4 A5 A6"),
            ("隔一株浇一株，从上排左边开始", "A1 A3 A5 A7 A9"),
            ("浇 A3 和 B5", "A3 B5"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(targets(parse_task(text), self.farm).dry, tuple(expected.split()))

    def test_fixed_area_vs_continuation(self):
        task = parse_task("浇上排最右边的三株作物")
        self.wet("A9", "A8")
        self.assertEqual(targets(task, self.farm).dry, ("A7",))
        self.wet("A7")
        fixed = targets(task, self.farm)
        self.assertFalse(fixed.dry)
        self.assertEqual(fixed.satisfied, ("A9", "A8", "A7"))
        for text in ("继续", "再浇三株"):
            previous = dict(scope="A", strategy="right_to_left", quantity=3)
            next_task = parse_task(text).continuation(previous)
            self.assertEqual(targets(next_task, self.farm).dry, ("A6", "A5", "A4"))
        with self.assertRaises(StopRun):
            parse_task("继续").continuation(None)

    def test_survey_and_fill(self):
        self.wet("A9", "A8", "A7")
        for text in ["检查有没有漏浇的", "检查农场还有多少株没有浇水"]:
            self.assertEqual(parse_task(text).mode, "report")
        for text, count in [("把上排剩下的全部浇完", 6), ("把下排全部浇完", 7),
                            ("把所有缺水的作物浇完", 13), ("检查农场，把漏浇的补上", 13)]:
            self.assertEqual(len(targets(parse_task(text), self.farm).dry), count)

    def test_resource_constraints(self):
        self.assertEqual(parse_task("帮我浇水，但是至少保留 250 点体力。").minimum_stamina, 250)
        near = parse_task("优先浇离我最近的作物，最多使用 5 份水。")
        self.assertEqual((near.strategy, near.maximum_water), ("nearest_first", 5))
        right = parse_task("从右往左浇水，水壶至少保留 10 份水。")
        self.assertEqual((right.strategy, right.minimum_water), ("right_to_left", 10))
        self.assertEqual(parse_task("在不耗尽体力的情况下，尽可能多浇一些作物。").minimum_stamina, 1)

    def test_unsupported_targets(self):
        for text in ("不要浇水", "浇第三排一株", "浇十七株", "浇 A10", "浇 A1 和 A1", "浇B8",
                     "浇上排中间两株", "去买种子", "浇三株再采收", "浇1.5株", "浇水至少保留一些体力"):
            with self.subTest(text=text), self.assertRaises(StopRun):
                parse_task(text)
