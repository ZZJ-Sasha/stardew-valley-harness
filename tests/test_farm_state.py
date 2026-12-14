"""V4 原始观察夹具，混合布局与实机样例相同。"""

from unittest import TestCase

from game.constants import MIXED_ID
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun
from runtime.recorder import summarize_observation
from tests.test_runner import SimFarm


def mixed_frame():
    raw = SimFarm().observe()
    raw.update(HarvestV4=True, SaveId=MIXED_ID, MaxItems=12)
    player = raw["Player"]
    player["Name"] = "Agent V4"
    items = [("Axe", "Axe"), ("Hoe", "Hoe"), ("Watering Can", "WateringCan"),
             ("Pickaxe", "Pickaxe"), ("Scythe", "47")]
    player["Inventory"] = [dict(Name=name, ItemId=item, Quantity=1, Quality=0)
                           for name, item in items] + [None] * 7
    player["CurrentInventory"] = dict(Index=0, CurrentItem="Axe")
    raw["Crops"] = [c for c in raw["Crops"] if not c["position"].startswith("65,")]
    for c in raw["Crops"]:
        x = int(c["position"].split(",")[0])
        ready, wet = x <= 61, x in (61, 64, 66, 67)
        kale = c["id"] == "477"
        c.update(isWatered=wet, current_phase=4 if ready else 1,
                 ready_to_harvest=ready, needs_watering=not ready and not wet,
                 harvest_method="scythe" if kale else "grab",
                 harvest_item_id="250" if kale else "24", can_store=True, regrows=False)
    return raw


class FarmStateTests(TestCase):
    def test_maturity_wins_and_empty_slots_remain_numbered(self):
        farm = Farm(inspect(mixed_frame()))
        self.assertEqual(farm.survey(), {
            "harvest_with_scythe": ["A1"], "harvest_crop": ["A2", "A3", "B1", "B2", "B3"],
            "water_crop": ["A4", "A5", "B4", "B5"], "healthy": ["A6", "A8", "A9", "B6"],
            "empty": ["A7", "B7"], "dead": []})
        self.assertEqual(farm.goal("A3", require_dry=False).tile, (61, 18))
        self.assertEqual(farm.state.scythe_slot(), 4)
        self.assertNotIn("Agent V4", str(farm.describe()))

    def test_phase_is_not_readiness(self):
        raw = mixed_frame()
        for c in raw["Crops"]:
            c["current_phase"] = 4
            if c["id"] == "477":
                c["isDead"] = True
        survey = Farm(inspect(raw)).survey()
        self.assertEqual(survey["dead"], ["A1"])
        self.assertEqual(len(survey["water_crop"]), 4)

    def test_stack_totals_and_capture(self):
        raw = mixed_frame()
        for i in (5, 6):
            raw["Player"]["Inventory"][i] = dict(Name="Parsnip", ItemId="24", Quantity=2, Quality=i-5)
        self.assertEqual(inspect(raw).products(), {"24": 4, "250": 0})
        self.assertTrue(summarize_observation(raw)["HarvestV4"])
        self.assertEqual(summarize_observation(raw)["Player"]["Inventory"][6]["Quality"], 1)

    def test_wrong_identity_or_unknown_harvest_data_rejected(self):
        for change in ({"SaveId": "396780002"}, {"HarvestV4": False}, {"MaxItems": 48}):
            with self.assertRaises(StopRun):
                inspect(mixed_frame() | change)
        for key in ("ready_to_harvest", "needs_watering", "harvest_item_id", "harvest_method"):
            raw = mixed_frame()
            raw["Crops"][0][key] = None
            with self.assertRaises(StopRun):
                inspect(raw)
