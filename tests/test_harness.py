"""只使用合成的 StarDojo 观察，测试中不启动游戏或建立网络连接。"""

import unittest
from unittest.mock import Mock, call, patch

from runtime.errors import StopRun
from watering.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from watering.evaluator import inspect
from watering.harness import Harness
from watering.policy import Action, decide
from watering.recorder import Recorder


def frame(position=(64, 17), facing=2, slot=3, *, watered=False, other=False, busy=False):
    # 空槽不能被过滤掉，否则水壶的实际下标会变。
    items = ["Hoe", None, "Axe", "Watering Can"]
    return {
        "SaveId": "396780002",
        "WorldReady": True,
        "Multiplayer": False,
        "MenuOpen": False,
        "PlayerBusy": busy,
        "CurrentMenuData": {"type": "No Menu"},
        "GameState": {"Year": 1, "Season": "spring", "DayOfMonth": 2,
                      "Time": 610, "Weather": "Sunny"},
        "Player": {
            "Name": "Agent Farming", "Location": "Farm", "Stamina": 270.0,
            "Position": {"X": position[0], "Y": position[1]},
            "FacingDirection": facing,
            "Inventory": [{"Name": name} for name in items],
            "CurrentInventory": {"Index": slot, "CurrentItem": items[slot]},
        },
        "Crops": [
            {"position": {"X": 64.0, "Y": 18.0}, "id": "472",
             "isDead": False, "isWatered": watered},
            {"position": {"X": 65.0, "Y": 18.0}, "id": "472",
             "isDead": False, "isWatered": other},
        ],
    }


class ObservationTests(unittest.TestCase):
    def test_v2_requires_real_water_level_and_live_seed(self):
        self.assertIsNone(inspect(frame()).water_left)
        self.assertEqual(inspect(dict(frame(), WateringV2=True, WaterLeft=32)).water_left, 32)
        for value in (True, "5", None, -2):
            with self.assertRaises(StopRun):
                inspect(dict(frame(), WateringV2=True, WaterLeft=value))
        raw = frame()
        raw["Crops"][0]["id"] = None
        with self.assertRaises(StopRun):
            inspect(raw)

    def test_macos_vector2_string(self):
        raw = frame()
        raw["Crops"][0]["position"] = "64, 18"
        self.assertEqual(inspect(raw).crops[64, 18], ("472", False))
        for bad in ("64.5, 18", "64, 18, 0", "64, -18", "64, abc"):
            raw["Crops"][0]["position"] = bad
            with self.assertRaises(StopRun):
                inspect(raw)

    def test_missing_identity_or_unready_world(self):
        for field in ("SaveId", "WorldReady", "MenuOpen", "PlayerBusy", "Multiplayer"):
            with self.subTest(field=field):
                raw = frame()
                del raw[field]
                with self.assertRaises(StopRun):
                    inspect(raw)

    def test_invalid_observations(self):
        for group, key, value in (
            (None, "WorldReady", False), (None, "WorldReady", None),
            (None, "Multiplayer", True), (None, "MenuOpen", True),
            ("Player", "Name", "Different Farmer"), ("Player", "Location", "FarmHouse"),
            ("Player", "Position", {"X": 64.1, "Y": 17}),
            ("Player", "Stamina", float("nan")), ("Player", "FacingDirection", True),
            ("GameState", "DayOfMonth", 3), ("GameState", "Weather", "Raining"),
            ("GameState", "Time", 2400), ("CurrentMenuData", "type", "DialogueBox"),
        ):
            with self.subTest(group=group, key=key, value=value):
                raw = frame()
                target = raw[group] if group else raw
                target[key] = value
                with self.assertRaises(StopRun):
                    inspect(raw)

    def test_ambiguous_crop_data(self):
        for changes in ({"isWatered": 0}, {"position": {"X": 65, "Y": 18}}):
            with self.subTest(changes=changes):
                raw = frame()
                raw["Crops"][0].update(changes)
                with self.assertRaises(StopRun):
                    inspect(raw)


class HarnessTests(unittest.TestCase):
    def setUp(self):
        for name in ("watering.harness.time.sleep", "watering.harness.print"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def harness(self, *frames, policy=decide):
        self.game = Mock(spec_set=StarDojoAdapter)
        self.game.observe.side_effect = frames
        self.game.move.return_value = True
        self.log = Mock(spec_set=Recorder)
        return Harness(self.game, self.log, policy)

    def events(self):
        return [event.args[0] for event in self.log.record.call_args_list]

    def test_v2_timeout_only_reconciles_target(self):
        before = dict(frame(), WateringV2=True, WaterLeft=5)
        after = dict(frame(watered=True), WateringV2=True, WaterLeft=4)
        run = self.harness(before, before, after)
        self.game.water_crop.side_effect = RequestTimeout()
        self.assertEqual(run.run(expected=inspect(before)).water_left, 4)
        self.game.water_crop.assert_called_once_with(64, 18, "472")
        self.game.use.assert_not_called()

    def test_v2_stale_decision_rejected_before_movement(self):
        before = dict(frame(), WateringV2=True, WaterLeft=5)
        with self.assertRaises(StopRun):
            self.harness(dict(before, WaterLeft=4)).run(expected=inspect(before))
        self.assertEqual(self.game.method_calls, [call.observe()])

    def test_walk_select_turn_use_and_wait_for_animation(self):
        run = self.harness(
            frame((64, 15), 1, 0), frame(facing=1, slot=0), frame(facing=1),
            frame(), frame(), frame(busy=True), frame(watered=True, busy=True),
            frame(watered=True),
        )
        run.run()
        self.assertEqual(self.game.method_calls, [
            call.observe(), call.move(64, 17), call.observe(), call.choose_item(3),
            call.observe(), call.turn(2), call.observe(), call.observe(), call.use(),
            call.observe(), call.observe(), call.observe(),
        ])
        self.assertEqual(self.log.snapshot.call_count, self.game.observe.call_count)
        self.assertEqual(self.events().count("success"), 1)
        self.assertEqual(self.events()[-1], "success")
        result = self.log.record.call_args.kwargs
        self.assertEqual(result["tile"], (64, 18))
        self.assertIs(result["before"], False)
        self.assertIs(result["after"], True)
        self.assertEqual(result["watered"], 1)

    def test_missing_can_wet_dead_wrong_seed_busy_or_low_stamina(self):
        no_can = frame(slot=0)
        no_can["Player"]["Inventory"][3] = None
        dead, replaced, depleted = frame(), frame(), frame()
        dead["Crops"][0]["isDead"] = True
        replaced["Crops"][0]["id"] = "477"
        depleted["Player"]["Stamina"] = 2
        for raw in (no_can, frame(watered=True), dead, replaced, frame(busy=True), depleted):
            with self.subTest(raw=raw), self.assertRaises(StopRun):
                self.harness(raw).run()
            self.assertEqual(self.game.method_calls, [call.observe()])
            self.assertEqual(self.events()[-1], "stopped")

    def test_wrong_save_id_even_with_expected_player_name_never_recorded(self):
        wrong = {**frame(), "SaveId": "123"}
        with self.assertRaises(StopRun):
            self.harness(wrong).run()
        self.log.snapshot.assert_not_called()
        self.assertEqual(self.game.method_calls, [call.observe()])

    def test_incorrect_position_even_after_positive_move_ack(self):
        with self.assertRaises(StopRun):
            self.harness(frame((64, 15)), frame((65, 18))).run()
        self.assertEqual(self.game.method_calls, [call.observe(), call.move(64, 17), call.observe()])

    def test_fallback_approach_uses_new_direction_only_after_failed_move(self):
        start = frame((64, 15))
        right = frame((65, 18), 3)
        run = self.harness(start, start, frame((65, 18)), right, right,
                           frame((65, 18), 3, watered=True))
        self.game.move.side_effect = [False, True]
        run.run()
        self.assertEqual(self.game.move.call_args_list, [call(64, 17), call(65, 18)])
        self.game.turn.assert_called_once_with(3)
        self.game.use.assert_called_once_with()

    def test_four_blocked_approaches_stop(self):
        run = self.harness(*[frame((64, 15)) for _ in range(5)])
        self.game.move.return_value = False
        with self.assertRaises(StopRun):
            run.run()
        self.assertEqual(self.game.move.call_args_list, [
            call(64, 17), call(65, 18), call(64, 19), call(63, 18),
        ])
        self.game.use.assert_not_called()

    def test_bad_selection_or_turn_ack(self):
        for state in (frame(slot=0), frame(facing=1)):
            with self.subTest(state=state), self.assertRaises(StopRun):
                self.harness(state, state).run()
            self.game.use.assert_not_called()

    def test_recheck_before_use_blocks_stale_actions(self):
        for changed in (
            {**frame(), "MenuOpen": True}, {**frame(), "SaveId": "123"},
            frame(other=True), frame((65, 18), 3), frame(facing=1), frame(slot=0),
            frame(watered=True),
        ):
            with self.subTest(changed=changed), self.assertRaises(StopRun):
                self.harness(frame(), changed).run()
            self.assertEqual(self.game.method_calls, [call.observe(), call.observe()])

    def test_other_crop_change_or_disappearance_never_scores(self):
        missing = frame(watered=True)
        missing["Crops"].pop()
        for after in (frame(other=True), frame(watered=True, other=True), missing):
            with self.subTest(after=after), self.assertRaises(StopRun):
                self.harness(frame(), frame(), after).run()
            self.game.use.assert_called_once_with()
            self.assertNotIn("success", self.events())

    def test_disconnect_after_command(self):
        with self.assertRaises(AdapterError):
            self.harness(frame(), frame(), AdapterError("connection closed")).run()
        self.game.use.assert_called_once_with()
        self.assertEqual(self.events()[-1], "stopped")

    def test_use_timeout_reconciles_without_resending(self):
        run = self.harness(frame(), frame(), frame(), frame(watered=True))
        self.game.use.side_effect = RequestTimeout()
        run.run()
        self.assertEqual(self.game.method_calls, [
            call.observe(), call.observe(), call.use(), call.observe(), call.observe(),
        ])
        self.assertIn("timeout", self.events())
        self.assertEqual(self.events()[-1], "success")

    def test_use_timeout_and_no_change_never_resends(self):
        run = self.harness()
        self.game.observe.side_effect = None
        self.game.observe.return_value = frame()
        self.game.use.side_effect = RequestTimeout()
        with self.assertRaises(StopRun):
            run.run()
        self.game.use.assert_called_once_with()
        self.assertGreater(self.game.observe.call_count, 2)
        self.assertEqual(self.events()[-1], "stopped")

    def test_uncertain_move_never_triggers_fallback(self):
        run = self.harness(frame((64, 15)))
        self.game.move.side_effect = RequestTimeout()
        with self.assertRaises(RequestTimeout):
            run.run()
        self.assertEqual(self.game.method_calls, [call.observe(), call.move(64, 17)])

    def test_policy_cannot_bypass_action_validation(self):
        for action in (Action("use"), Action("move", (4, 4)), Action("interact")):
            with self.subTest(action=action), self.assertRaises(StopRun):
                self.harness(frame((64, 15)), policy=Mock(return_value=action)).run()
            self.assertEqual(self.game.method_calls, [call.observe()])
