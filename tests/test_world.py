import json
import unittest
from dataclasses import replace

from agent.world import Farm
from runtime.errors import StopRun
from watering.evaluator import Goal, Observation


class FarmTests(unittest.TestCase):
    def setUp(self):
        # 模拟插件返回乱序且缺株的观察，包含一株范围外作物。
        self.state = Observation(
            position=(64, 17), facing=2, inventory=("Axe", None, "Watering Can"),
            slot=0, item="Axe", stamina=248.5, busy=False,
            crops={(65, 19): ("472", False), (66, 19): ("472", False),
                   (65, 18): ("477", False), (64, 18): ("472", True)},
        )

    def test_full_map_stable_across_observation_order(self):
        tiles = [(x, 18) for x in range(59, 68)] + [(x, 19) for x in range(59, 66)]
        crops = {tile: ("472", False) for tile in reversed(tiles)}
        farm = Farm(replace(self.state, crops=crops))
        self.assertEqual(farm.dry, tuple("A1 A2 A3 A4 A5 A6 A7 A8 A9 B1 B2 B3 B4 B5 B6 B7".split()))
        self.assertEqual([farm.goal(name).tile for name in farm.dry], tiles)

    def test_missing_and_wet_tiles_leave_holes(self):
        farm = Farm(self.state)
        self.assertEqual(farm.dry, ("A7", "B7"))
        self.assertEqual(farm.goal("A7"), Goal((65, 18), "477"))
        self.assertEqual(farm.goal("B7"), Goal((65, 19), "472"))
        for invalid in ("A1", "A6", "A10", "B8", "a7", "A07", None, ["A7"]):
            with self.subTest(invalid=invalid), self.assertRaises(StopRun):
                farm.goal(invalid)

    def test_unreachable_is_still_dry(self):
        farm = Farm(self.state, unreachable=frozenset({"A7", "A6", "B8"}))
        self.assertEqual(farm.dry, ("A7", "B7"))
        self.assertEqual(farm.describe()["unreachable"], ["A7"])
        with self.assertRaises(StopRun):
            farm.goal("A7")
        self.assertEqual(farm.goal("B7").tile, (65, 19))

    def test_describe_is_compact_json_with_manhattan_distance(self):
        state = replace(self.state, water_left=0, v2=True)
        payload = Farm(state).describe()
        self.assertEqual(json.loads(json.dumps(payload)), payload)
        self.assertEqual(payload["map"], "Farm")
        self.assertEqual(payload["player"], {
            "position": [64, 17], "facing": "down", "stamina": 248.5,
            "tool": "Axe", "water_left": 0, "busy": False,
        })
        self.assertEqual(payload["crops"], [
            {"id": "A6", "seed": "472", "position": [64, 18], "watered": True, "distance": 1},
            {"id": "A7", "seed": "477", "position": [65, 18], "watered": False, "distance": 2},
            {"id": "B7", "seed": "472", "position": [65, 19], "watered": False, "distance": 3},
        ])

    def test_unknown_water_is_not_empty_and_empty_map_is_valid(self):
        farm = Farm(replace(self.state, crops={}))
        self.assertIsNone(farm.describe()["player"]["water_left"])
        self.assertEqual(farm.describe()["crops"], [])
        self.assertEqual(farm.dry, ())
        with self.assertRaises(StopRun):
            farm.goal("A6")
