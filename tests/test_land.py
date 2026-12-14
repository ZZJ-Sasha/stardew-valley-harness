from unittest import TestCase

from game.observation import inspect
from runtime.errors import StopRun
from runtime.recorder import summarize_observation
from tests.v5_fixture import frame5


class LandTests(TestCase):
    def test_layout_and_stacks(self):
        raw = frame5()
        bag = raw["Player"]["Inventory"]
        bag[9] = dict(bag[5], Quantity=1)
        s = inspect(raw)
        self.assertEqual(s.seeds(), {"472": 16, "477": 15})
        self.assertEqual([n for n, t in s.land.items() if t.tillable], ["A2", "A3", "B4"])
        self.assertEqual([n for n, t in s.land.items() if t.watered], ["B6"])
        self.assertEqual(len(s.crops), 6)
        self.assertEqual(summarize_observation(raw)["LandTiles"], raw["LandTiles"])

    def test_fail_closed(self):
        for mutate in (lambda r: r.pop("ProductionV5"), lambda r: r.update(LoadId=""),
                       lambda r: r["LandTiles"].pop(), lambda r: r["LandTiles"].append(r["LandTiles"][0]),
                       lambda r: r["LandTiles"][0].update(watered=True),
                       lambda r: r["LandTiles"][9].update(obstacle_id="130"),
                       lambda r: r["LandTiles"][1].update(plantable=True),
                       lambda r: r["LandTiles"][2].update(occupied=True),
                       lambda r: r["LandTiles"][0].update(seed_id="472"),
                       lambda r: r["LandTiles"][0].update(position="60, 18")):
            raw = frame5()
            mutate(raw)
            with self.assertRaises(StopRun):
                inspect(raw)
