"""用合成的连续观察验证原生动作只下发一次，独立检查土地与库存。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.skills.base import Unavailable
from agent.skills.executor import SkillExecutor
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from game.models import Goal, Stack
from game.observation import inspect
from runtime.errors import StopRun, Unreachable
from tests.test_farm_state import mixed_frame
from tests.test_runner import SimFarm
from tests.v5_fixture import frame5


def stand_at(state, name, slot):
    x, y = state.land[name].position
    return replace(state, position=(x, y - 1), facing=2, slot=slot, item=state.inventory[slot])


def change(state, name, **fields):
    return replace(state, land={**state.land, name: replace(state.land[name], **fields)})


def cleared(state, name):
    return change(state, name, obstacle=None, obstacle_id=None, occupied=False, tillable=True)


class ProductionFarm(SimFarm):
    """不依赖执行器的原始帧模拟，支持真实 WateringHarness 连续动作与断点测试。"""

    def __init__(self):
        self.raw = frame5()
        self.raw.update(ScreenShot="AAAA/w==", MetaData={"ViewportSize": [1, 1]})
        self.player = self.raw["Player"]
        self.bag = self.player["Inventory"]
        self.land = {t["id"]: t for t in self.raw["LandTiles"]}
        self.blocked = set()

    def _target(self, x, y, tool):
        pos = self.player["Position"]
        dx, dy = ((0, -1), (1, 0), (0, 1), (-1, 0))[self.player["FacingDirection"]]
        if (pos["X"] + dx, pos["Y"] + dy) != (x, y):
            raise AssertionError("站位或朝向不符")
        index = self.player["CurrentInventory"]["Index"]
        if self.bag[index]["ItemId"] != tool:
            raise AssertionError("所选工具或种子不符")
        return next(t for t in self.land.values() if t["position"] == f"{x}, {y}")

    def clear_tile(self, x, y, obstacle_id):
        tool = {"674": "47", "294": "Axe", "343": "Pickaxe"}[obstacle_id]
        tile = self._target(x, y, tool)
        if not tile["occupied"] or tile["obstacle_id"] != obstacle_id:
            raise AssertionError("障碍物不符")
        tile.update(obstacle=None, obstacle_id=None, occupied=False, tillable=True)
        self.player["Stamina"] -= 0 if tool == "47" else 2

    def till_soil(self, x, y):
        tile = self._target(x, y, "Hoe")
        if tile["occupied"] or not tile["tillable"]:
            raise AssertionError("地块不可锄")
        tile.update(tillable=False, tilled=True, plantable=True)
        self.player["Stamina"] -= 2

    def plant_seed(self, x, y, seed):
        tile = self._target(x, y, seed)
        if tile["occupied"] or not tile["plantable"]:
            raise AssertionError("地块不可播种")
        tile.update(occupied=True, seed_id=seed, plantable=False)
        self.raw["Crops"].append(dict(position=tile["position"], id=seed, isDead=False,
                                      isWatered=tile["watered"], current_phase=0, ready_to_harvest=False,
                                      needs_watering=not tile["watered"], can_store=True, regrows=False,
                                      harvest_method="scythe" if seed == "477" else "grab",
                                      harvest_item_id="250" if seed == "477" else "24"))
        index = self.player["CurrentInventory"]["Index"]
        self.bag[index]["Quantity"] -= 1
        if not self.bag[index]["Quantity"]:
            self.bag[index] = None
            self.player["CurrentInventory"]["CurrentItem"] = ""

    def water_crop(self, x, y, seed, *, v5=False):
        if not v5:
            raise AssertionError("缺少 V5 校验")
        tile = self._target(x, y, "WateringCan")
        super().water_crop(x, y, seed)
        tile["watered"] = True
        next(c for c in self.raw["Crops"] if c["position"] == tile["position"])["needs_watering"] = False


class LandSkillTests(TestCase):
    def setUp(self):
        self.initial = inspect(frame5())
        self.game = Mock(spec_set=StarDojoAdapter)
        self.executor = SkillExecutor(self.game, Mock())
        self.read = self.executor.context.observe = Mock()
        for target in ("time.sleep", "agent.skills.watering.print"):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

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

    def test_till_plant_and_dynamic_crop_protocol(self):
        client = StarDojoAdapter()
        client._ack = Mock()
        for invalid in (lambda: client.till_soil(66, 19), lambda: client.plant_seed(59, 17, "472"),
                        lambda: client.plant_seed(60, 18, "472%use"), lambda: client.water_crop(60, 18, "477"),
                        lambda: client.harvest_crop(60, 18, "477", v5=True)):
            with self.assertRaises((ValueError, AdapterError)):
                invalid()
        client.till_soil(60, 18)
        client.plant_seed(60, 18, "477")
        client.water_crop(60, 18, "477", v5=True)
        client.harvest_with_scythe(60, 18, "477", v5=True)
        self.assertEqual(client._ack.call_args_list, [call("till_soil%60%18"), call("plant_seed%60%18%477"),
                                                       call("water_crop%60%18%477"),
                                                       call("harvest_with_scythe%60%18%477")])

    def test_one_tile_complete_chain_with_dynamic_kale(self):
        farm = ProductionFarm()
        game = Mock(spec_set=StarDojoAdapter, wraps=farm)
        executor = SkillExecutor(game, Mock())
        before = inspect(farm.observe())
        goal = Goal((60, 19), "477")
        for step in ("clear_twig", "till_soil", "plant_seed", "water_crop"):
            outcome = executor.perform(step, goal, before)
            before = outcome.after
            self.assertEqual(outcome.inventory_delta, {"477": -1} if step == "plant_seed" else {})
        self.assertEqual(before.crops[goal.tile], ("477", True))
        self.assertEqual(before.water_left, 39)
        self.assertEqual(before.seeds(), {"472": 15, "477": 14})
        self.assertEqual(game.move.call_count, 1)
        game.water_crop.assert_called_once_with(60, 19, "477", v5=True)

    def test_last_seed_preserves_wet_soil_without_water(self):
        for second in (0, 3):
            farm = ProductionFarm()
            farm.bag[5]["Quantity"] = 1
            if second:
                farm.bag[7] = {**farm.bag[5], "Quantity": second}
            goal = Goal((64, 19), "472")
            result = SkillExecutor(farm, Mock()).perform("plant_seed", goal, inspect(farm.observe()))
            self.assertEqual(result.inventory_delta, {"472": -1})
            self.assertEqual(result.after.seeds()["472"], second)
            self.assertEqual(result.after.crops[goal.tile], ("472", True))
            self.assertEqual(result.after.water_left, 40)
            self.assertIsNone(result.after.bag[5])

    def test_inappropriate_soil_crops_or_missing_tool_do_not_send(self):
        for skill, name in (("till_soil", "B1"), ("till_soil", "B5"), ("plant_seed", "B4"),
                            ("plant_seed", "A1"), ("plant_seed", "B2")):
            with self.assertRaises(StopRun):
                self.executor.perform(skill, Goal(self.initial.land[name].position), self.initial)
        for skill, name in (("till_soil", "A2"), ("plant_seed", "A4")):
            with self.assertRaises(Unavailable):
                self.executor.perform(skill, Goal(self.initial.land[name].position), replace(self.initial, bag=()))
        self.assertEqual(self.game.method_calls, [])

    def test_invalid_seed_consumption_rejects_without_retry(self):
        for amount in (0, 2):
            farm = ProductionFarm()
            game = Mock(spec_set=StarDojoAdapter, wraps=farm)
            executor = SkillExecutor(game, Mock())

            def consume(x, y, seed):
                farm.plant_seed(x, y, seed)
                farm.bag[5]["Quantity"] = 15 - amount

            game.plant_seed.side_effect = consume
            with self.assertRaises(StopRun):
                executor.perform("plant_seed", Goal((63, 19)), inspect(farm.observe()))
            game.plant_seed.assert_called_once()
            game.water_crop.assert_not_called()

    def test_seed_consumption_and_wrong_crop_or_wrong_wetness_never_succeed(self):
        farm = ProductionFarm()
        initial = inspect(farm.observe())
        goal = Goal((64, 19), "472")
        executor = SkillExecutor(farm, Mock())
        after = executor.perform("plant_seed", goal, initial).after
        verify = executor.skills["plant_seed"].verify
        self.assertIsNone(verify(initial, replace(initial, bag=after.bag), goal))
        for bad in (change(after, "B6", watered=False), change(after, "B6", seed_id="477"),
                    change(after, "A4", watered=True), replace(after, water_left=39)):
            with self.assertRaises(StopRun):
                verify(initial, bad, goal)

    def test_water_verifies_surroundings_and_exact_water_debit(self):
        farm = ProductionFarm()
        game = Mock(spec_set=StarDojoAdapter, wraps=farm)
        executor = SkillExecutor(game, Mock())
        goal = Goal((63, 19), "477")
        before = executor.perform("plant_seed", goal, inspect(farm.observe())).after
        after = executor.perform("water_crop", goal, before).after
        verify = executor.skills["water_crop"].verify
        for bad in (replace(after, water_left=40), replace(after, water_left=38),
                    change(after, "B6", watered=False), replace(after, load_id="c" * 32)):
            with self.assertRaises(StopRun):
                verify(before, bad, goal)

    def test_till_and_plant_ack_losses_do_not_repeat(self):
        for skill, name in (("till_soil", "A2"), ("plant_seed", "A4")):
            farm = ProductionFarm()
            game = Mock(spec_set=StarDojoAdapter, wraps=farm)
            fn = getattr(game, skill)
            fn.side_effect = RequestTimeout("回执丢失")
            with self.assertRaises(RequestTimeout):
                SkillExecutor(game, Mock()).perform(skill, Goal(self.initial.land[name].position),
                                                    inspect(farm.observe()))
            fn.assert_called_once()
