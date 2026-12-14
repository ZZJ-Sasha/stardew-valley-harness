from dataclasses import replace
from unittest import TestCase

from agent.preflight.production import cost, max_batch, unavailable
from agent.tasks.production import ProductionTask
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun
from tests.test_farm_state import mixed_frame
from tests.v5_fixture import frame5


class ProductionTests(TestCase):
    def setUp(self):
        self.state = inspect(frame5())
        self.farm = Farm(self.state)
        self.task = ProductionTask("grow", "472", quantity=5)
        self.jobs = self.task.jobs(self.farm)

    def test_one_chain_per_plot_no_preselection(self):
        self.assertEqual(len(self.jobs), 10)
        full = ["till_soil", "plant_seed", "water_crop"]
        self.assertEqual(replace(self.task, scope="B").jobs(self.farm), {
            "B1": ["clear_weeds", *full], "B2": ["clear_twig", *full],
            "B3": ["clear_stone", *full], "B4": full, "B5": full[1:], "B6": full[1:2],
        })
        self.assertEqual(replace(self.task, ids=("A1", "A2", "B7")).jobs(self.farm), {"A2": full})
        self.assertEqual(ProductionTask("clear").jobs(self.farm),
                         {"B1": ["clear_weeds"], "B2": ["clear_twig"], "B3": ["clear_stone"]})
        self.assertEqual(ProductionTask("till").jobs(self.farm),
                         {k: ["till_soil"] for k in ("A2", "A3", "B4")})
        self.assertEqual(ProductionTask("plant", "477").jobs(self.farm),
                         {k: ["plant_seed"] for k in ("A4", "A5", "B5", "B6")})

    def test_unknown_obstacles_and_protected_plots(self):
        raw = frame5()
        tiles = {t["id"]: t for t in raw["LandTiles"]}
        tiles["B1"].update(obstacle="unknown", obstacle_id="130")
        tiles["B4"].update(tillable=False)
        tiles["B5"].update(plantable=False)
        raw["Crops"][0]["isDead"] = True
        farm = Farm(inspect(raw), frozenset({"A4"}))
        self.assertEqual(set(self.task.jobs(farm)), {"A2", "A3", "A5", "B2", "B3", "B6"})
        for task in (ProductionTask("grow", "999"), ProductionTask("resume")):
            with self.assertRaises(StopRun):
                task.jobs(self.farm)
        with self.assertRaises(StopRun):
            self.task.jobs(Farm(inspect(mixed_frame())))

    def test_missing_tools_do_not_block_other_land(self):
        raw = frame5()
        for i, name in enumerate(("B2", "B4", "B5", "B3", "B1")):
            with self.subTest(name=name):
                bag = raw["Player"]["Inventory"]
                prev, bag[i] = bag[i], None
                state = inspect(raw)
                self.assertIn(name, self.task.jobs(Farm(state)))
                self.assertTrue(unavailable(state, self.jobs[name], "472"))
                self.assertIsNone(unavailable(state, self.jobs["B6"], "472"))
                bag[i] = prev

    def test_resource_budget_checks_whole_jobs_and_preserves_one_stamina(self):
        self.assertEqual(max_batch(self.state, self.jobs, "472", 5), 5)
        self.assertEqual(max_batch(self.state, self.jobs, "472"), 10)
        self.assertEqual(max_batch(replace(self.state, water_left=1), self.jobs, "472"), 2)
        self.assertEqual(max_batch(replace(self.state, stamina=1), self.jobs, "472"), 1)
        self.assertEqual(max_batch(replace(self.state, stamina=4), self.jobs, "472"), 2)
        steps = self.jobs["B2"]
        self.assertEqual(cost(steps), 6)
        self.assertTrue(unavailable(replace(self.state, stamina=6), steps, "472"))
        self.assertIsNone(unavailable(replace(self.state, stamina=7), steps, "472"))
        raw = frame5()
        bag = raw["Player"]["Inventory"]
        bag[5]["Quantity"] = 1
        bag[7] = dict(bag[5])
        state = inspect(raw)
        self.assertEqual(max_batch(state, self.jobs, "472"), 2)
        self.assertEqual(max_batch(state, self.jobs, "477"), 10)
        self.assertTrue(unavailable(state, ["plant_seed"] * 3, "472"))
        self.assertEqual(max_batch(state, self.jobs | {"A1": ["water_crop"]}, "472"), 3)
