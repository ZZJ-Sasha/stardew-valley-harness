from dataclasses import replace
from unittest import TestCase

from agent.planning.farm_routes import STRATEGIES, route
from agent.skills.watering import Action, decide, decide_nearby
from game.farm import Farm
from game.models import Observation
from runtime.errors import StopRun, Unreachable


def sample(position=(64, 15)):
    crops = {(x, y): ("472", False)
             for y, last in ((18, 67), (19, 65)) for x in range(59, last + 1)}
    return Farm(Observation(position, 2, ("Axe", "Watering Can"), 0, "Axe",
                            270, False, crops, 40, True))


class RouteTests(TestCase):
    def test_horizontal_routes_keep_rows_and_skip_unselected_targets(self):
        names = ["B3", "A6", "B1", "A9", "A1"]
        self.assertEqual(route(sample(), names, "left_to_right"), ["A1", "A6", "A9", "B1", "B3"])
        self.assertEqual(route(sample(), names, "right_to_left"), ["A9", "A6", "A1", "B3", "B1"])

    def test_nearest_reuses_position_then_breaks_ties_by_distance_and_id(self):
        farm = sample((64, 18))
        # A6 是脚下作物，需要先移动。当前站位能直接浇 A5、A7 和 B6。
        self.assertEqual(route(farm, ["B6", "A6", "A5", "A7"], "nearest_first"),
                         ["A5", "A7", "B6", "A6"])
        # 两个目标都需要移动一格时，优先离角色更近的作物。
        self.assertEqual(route(farm, ["A4", "A6"], "nearest_first"), ["A6", "A4"])

    def test_nearest_updates_estimated_position_after_each_crop(self):
        # 起点到 A4 和 A8 距离相同，浇 A7 后从 (65, 17) 出发明显更靠近 A8。
        self.assertEqual(route(sample(), ["A4", "A7", "A8"], "nearest_first"),
                         ["A7", "A8", "A4"])

    def test_snake_starts_at_nearest_end_and_reverses_on_the_other_row(self):
        names = ["A9", "B7", "A1", "B1", "A5"]
        for position, expected in (
            ((59, 17), ["A1", "A5", "A9", "B7", "B1"]),
            ((67, 17), ["A9", "A5", "A1", "B1", "B7"]),
            ((59, 20), ["B1", "B7", "A9", "A5", "A1"]),
            ((65, 20), ["B7", "B1", "A1", "A5", "A9"]),
        ):
            with self.subTest(position=position):
                self.assertEqual(route(sample(position), names, "snake"), expected)
        self.assertEqual(route(sample(), ["A2", "A6", "A9"], "snake"), ["A9", "A6", "A2"])

    def test_every_strategy_is_deterministic_and_preserves_all_targets(self):
        farm = sample()
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                names = list(farm.dry)
                ordered = route(farm, names, strategy)
                self.assertEqual(names, list(farm.dry))
                self.assertCountEqual(ordered, names)
                self.assertEqual(route(farm, names[::-1], strategy), ordered)
                self.assertEqual(route(farm, [], strategy), [])
                self.assertEqual(route(farm, ["A3"], strategy), ["A3"])

    def test_rejects_bad_locked_set_instead_of_changing_the_task(self):
        farm = replace(sample(), unreachable=frozenset({"B7"}))
        farm.state.crops[64, 18] = ("472", True)
        del farm.state.crops[59, 18]
        for names in (["A6"], ["B7"], ["A1"], ["C1"], ["A7", "A7"]):
            with self.subTest(names=names), self.assertRaises(StopRun):
                route(farm, names, "nearest_first")
        with self.assertRaises(StopRun):
            route(farm, ["A7"], "unknown")


class NearbyPolicyTests(TestCase):
    def test_nearby_only_changes_the_order_of_standing_tiles(self):
        farm = sample((67, 19))
        goal, state = farm.goal("A6"), farm.state
        self.assertEqual(decide(goal, state, []), Action("move", (64, 17)))
        history = []
        for position in ((65, 18), (64, 19), (64, 17), (63, 18)):
            action = decide_nearby(goal, state, history)
            self.assertEqual(action, Action("move", position))
            history.append(action)
        with self.assertRaises(Unreachable):
            decide_nearby(goal, state, history)

    def test_both_policies_share_tool_turn_use_and_safety_rules(self):
        farm = sample((63, 18))
        goal = farm.goal("A6")
        selected = replace(farm.state, slot=1, item="Watering Can")
        for policy in (decide, decide_nearby):
            self.assertEqual(policy(goal, farm.state, []), Action("choose_item", (1,)))
            self.assertEqual(policy(goal, selected, []), Action("turn", (1,)))
            self.assertEqual(policy(goal, replace(selected, facing=1), []), Action("use"))
            with self.assertRaises(StopRun):
                policy(goal, replace(selected, busy=True), [])
