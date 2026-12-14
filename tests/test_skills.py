from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from agent.planning.farm_routes import route
from agent.skills.base import Unavailable
from agent.skills.executor import SkillExecutor
from game.constants import GRAB, SCYTHE, WATER
from game.farm import Farm
from game.models import Stack
from game.observation import inspect
from runtime.errors import StopRun
from tests.test_farm_state import mixed_frame


class SkillTests(TestCase):
    def setUp(self):
        self.state = inspect(mixed_frame())
        self.executor = SkillExecutor(Mock(), Mock())

    def test_route_allows_wet_harvest_only_when_requested(self):
        farm = Farm(self.state)
        with self.assertRaises(StopRun):
            route(farm, ["A3"], "nearest_first")
        self.assertEqual(route(farm, ["A3"], "nearest_first", require_dry=False), ["A3"])

    def test_invalid_action_or_missing_can_is_blocked(self):
        goal = Farm(self.state).goal("A4")
        with self.assertRaises(StopRun):
            self.executor.perform("give_item", goal, self.state)
        with self.assertRaises(Unavailable):
            self.executor.perform(WATER, goal, replace(self.state, water_left=0))
        self.assertEqual(self.executor.context.adapter.method_calls, [])

    def test_cannot_claim_water_success_after_a_save_change(self):
        goal = Farm(self.state).goal("A4")
        self.executor.skills[WATER].execute = Mock(return_value=replace(self.state, save_id="396780002"))
        with self.assertRaises(StopRun):
            self.executor.perform(WATER, goal, self.state)

    def test_harvest_requires_both_crop_and_inventory_evidence(self):
        goal = Farm(self.state).goal("A3", require_dry=False)
        verify = self.executor.skills[GRAB].verify
        raw = mixed_frame()
        raw["Crops"] = [c for c in raw["Crops"] if c["position"] != "61, 18"]
        empty = inspect(raw)
        self.assertIsNone(verify(self.state, empty, goal))
        stack = Stack("24", 1, 0)
        before = replace(self.state, bag=(*self.state.bag[:5], stack))
        after = replace(empty, bag=(*empty.bag[:5], Stack("24", 2, 0), Stack("24", 1, 2)))
        self.assertIsNone(verify(before, replace(before, bag=after.bag), goal))
        self.assertEqual(verify(before, after, goal), {"24": 2})
        changed = after.crops.copy()
        del changed[60, 18]
        with self.assertRaises(StopRun):
            verify(before, replace(after, crops=changed), goal)
        with self.assertRaises(StopRun):
            verify(before, replace(after, bag=(Stack("250", 1, 0),)), goal)

    def test_never_send_an_action_when_preconditions_fail(self):
        goal = Farm(self.state).goal("A1")
        with self.assertRaises(Unavailable):
            self.executor.perform(SCYTHE, goal, replace(self.state, bag=()))
        with self.assertRaises(StopRun):
            self.executor.perform(GRAB, goal, self.state)
        with self.assertRaises(StopRun):
            self.executor.perform(GRAB, Farm(self.state).goal("A4"), self.state)
        crop = self.state.details[goal.tile]
        self.state.details[goal.tile] = replace(crop, can_store=False)
        with self.assertRaises(Unavailable):
            self.executor.perform(SCYTHE, goal, self.state)
        self.assertEqual(self.executor.context.adapter.method_calls, [])
