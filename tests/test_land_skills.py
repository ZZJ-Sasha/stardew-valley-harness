"""用合成的连续观察验证原生动作只下发一次，独立检查土地与库存。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.skills import SkillExecutor, Unavailable
from tests.test_farm_state import mixed_frame
from tests.v5_fixture import frame5
from watering.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from watering.evaluator import Goal, Stack, StopRun, inspect
from watering.policy import Unreachable


def stand_at(state, name, slot):
    x, y = state.land[name].position
    return replace(state, position=(x, y - 1), facing=2, slot=slot, item=state.inventory[slot])


def change(state, name, **fields):
    return replace(state, land={**state.land, name: replace(state.land[name], **fields)})


def cleared(state, name):
    return change(state, name, obstacle=None, obstacle_id=None, occupied=False, tillable=True)


class LandSkillTests(TestCase):
    def setUp(self):
        self.initial = inspect(frame5())
        self.game = Mock(spec_set=StarDojoAdapter)
        self.executor = SkillExecutor(self.game, Mock())
        self.read = self.executor.harness.observe = Mock()
        sleep = patch("time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_clear_protocol(self):
        client = StarDojoAdapter()
        client._ack = Mock()
        for args in ((59, 19, "674%use"), (59, 19, "130"), (66, 19, "294"), (59.5, 19, "343")):
            with self.assertRaises((ValueError, AdapterError)):
                client.clear_tile(*args)
        client.clear_tile(59, 19, "674")
        client._ack.assert_called_once_with("clear_tile%59%19%674")

    def test_each_obstacle_needs_its_own_tool(self):
        for name, skill, slot in (("B1", "clear_weeds", 4), ("B2", "clear_twig", 0),
                                  ("B3", "clear_stone", 3)):
            self.game.reset_mock()
            before = stand_at(self.initial, name, slot)
            tile = before.land[name]
            after = cleared(before, name)
            self.read.side_effect = [before, before, before, after, after]
            outcome = self.executor.perform(skill, Goal(tile.position, ""), before)
            self.assertEqual(outcome.after, after)
            self.assertEqual(outcome.inventory_delta, {})
            self.assertEqual(self.game.method_calls, [call.clear_tile(*tile.position, tile.obstacle_id)])

    def test_walk_and_wait_until_random_drops_stop_changing(self):
        start = replace(self.initial, position=(59, 17))
        moved = replace(start, position=(59, 18), facing=1)
        selected = replace(moved, slot=4, item="Scythe")
        ready = replace(selected, facing=2)
        bare = cleared(ready, "B1")
        bag = list(bare.bag)
        bag[bag.index(None)] = Stack("771", 1, 0)
        after = replace(bare, bag=tuple(bag))
        self.read.side_effect = [start, moved, selected, ready, ready, replace(bare, drops_pending=True),
                                 bare, after, after]
        outcome = self.executor.perform("clear_weeds", Goal((59, 19), ""), start)
        self.assertEqual(outcome.inventory_delta, {"771": 1})
        self.assertEqual(self.game.method_calls, [call.move(59, 18), call.choose_item(4), call.turn(2),
                                                  call.clear_tile(59, 19, "674")])

    def test_refuse_other_archives_unknown_obstacles_and_occupied_tiles(self):
        for state in (inspect(mixed_frame()), change(self.initial, "B2", obstacle="unknown"),
                      change(self.initial, "B2", obstacle_id="343"), replace(self.initial, drops_pending=True)):
            with self.assertRaises(StopRun):
                self.executor.perform("clear_twig", Goal((60, 19)), state)
        for target in ("A1", "B1", "B4", "B5"):
            with self.assertRaises(StopRun):
                self.executor.perform("clear_twig", Goal(self.initial.land[target].position), self.initial)
        for state in (replace(self.initial, stamina=2), replace(self.initial, bag=())):
            with self.assertRaises(Unavailable):
                self.executor.perform("clear_twig", Goal((60, 19)), state)
        self.assertEqual(self.game.method_calls, [])

    def test_stop_on_inconsistent_or_unsettled_observation(self):
        before = stand_at(self.initial, "B2", 0)
        valid = cleared(before, "B2")
        for bad in (change(valid, "B6", watered=False), replace(valid, load_id="b" * 32),
                    replace(valid, water_left=39), replace(valid, bag=()),
                    replace(valid, drops_pending=True), replace(valid, position=(68, 19))):
            self.game.reset_mock()
            self.read.side_effect = [before, before] + [bad] * 28
            with self.assertRaises(StopRun):
                self.executor.perform("clear_twig", Goal((60, 19)), before)
            self.game.clear_tile.assert_called_once()

    def test_positioning_change_or_blocked_all_approaches(self):
        start = self.initial
        self.read.side_effect = [start, change(start, "B6", watered=False)]
        with self.assertRaises(StopRun):
            self.executor.perform("clear_weeds", Goal((59, 19)), start)
        self.game.reset_mock()
        self.game.move.return_value = False
        self.read.side_effect = [start] * 5
        with self.assertRaises(Unreachable):
            self.executor.perform("clear_weeds", Goal((59, 19)), start)
        self.assertEqual(self.game.move.call_count, 4)
        self.game.clear_tile.assert_not_called()

    def test_lost_ack_or_stale_precondition_stops_immediately(self):
        before = stand_at(self.initial, "B3", 3)
        self.read.side_effect = [before, replace(before, facing=1)]
        with self.assertRaises(StopRun):
            self.executor.perform("clear_stone", Goal((61, 19)), before)
        self.game.clear_tile.assert_not_called()
        self.read.side_effect = [before, before]
        self.game.clear_tile.side_effect = RequestTimeout("回执丢失")
        with self.assertRaises(RequestTimeout):
            self.executor.perform("clear_stone", Goal((61, 19)), before)
        self.game.clear_tile.assert_called_once()
