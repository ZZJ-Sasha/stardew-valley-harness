from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from agent.routes import route
from agent.skills import SkillExecutor, Unavailable, WATER
from agent.world import Farm
from tests.test_farm_state import mixed_frame
from watering.evaluator import StopRun, inspect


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
        self.assertEqual(self.executor.harness.adapter.method_calls, [])

    def test_cannot_claim_water_success_after_a_save_change(self):
        goal = Farm(self.state).goal("A4")
        self.executor.harness.run = Mock(return_value=replace(self.state, save_id="396780002"))
        with self.assertRaises(StopRun):
            self.executor.perform(WATER, goal, self.state)
