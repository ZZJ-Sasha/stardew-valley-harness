"""用合成帧和本地临时轨迹测试 V5 计分与停止条件，不连接游戏或模型。"""

import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import live_v5 as live
from tests.v5_fixture import frame5
from watering.evaluator import StopRun
from watering.recorder import Recorder


class AcceptanceTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.raw = frame5()
        self.raw.update(MetaData={"ViewportSize": [1, 1]}, ScreenShot="AAAAAA==")

    def simulate(self, key, names):
        case = live.CASES[key]
        before = deepcopy(self.raw)
        log = Recorder(self.root)
        log.record("task_start", version=5, task=case.text, mode="agent")
        log.snapshot(before)
        calls = int(bool(names))
        if calls:
            log.record("model_request")
            log.record("model_response")
        done = []

        def action(skill, *args, delta=None):
            if skill not in ("clear_weeds", "plant_seed"):
                self.raw["Player"]["Stamina"] -= 2
            cmd = "clear_tile" if skill.startswith("clear_") else skill
            log.record("action", name=cmd, args=[*live.TILES[name], *args])
            done.append(dict(target=name, skill=skill, result="success", inventory_delta=delta or {}))

        for name in names:
            tile = next(f for f in self.raw["LandTiles"] if f["id"] == name)
            if tile["obstacle"]:
                action("clear_" + tile["obstacle"], tile["obstacle_id"])
            if not tile["tilled"]:
                action("till_soil")
            action("plant_seed", case.seed, delta={case.seed: -1})
            self.raw["Player"]["Inventory"][5 if case.seed == "472" else 6]["Quantity"] -= 1
            if not tile["watered"]:
                action("water_crop", case.seed)
                self.raw["WaterLeft"] -= 1
            tile.update(seed_id=case.seed, obstacle=None, obstacle_id=None, occupied=True,
                        watered=True, tilled=True, plantable=False, tillable=False)
            crop = next(c for c in self.raw["Crops"] if c["id"] == case.seed)
            self.raw["Crops"].append(dict(crop, position=tile["position"], current_phase=0,
                                          isWatered=True, ready_to_harvest=False, needs_watering=False))
            log.snapshot(self.raw)
        log.record("task_end", completed=done, calls=calls, status="success", elapsed_ms=100, cost_yuan=0)
        return log.directory, case, before, deepcopy(self.raw), 0, not names

    def test_lower_six_and_repeat(self):
        live.check_initial(self.raw)
        report = live.verify(*self.simulate("lower", ["B6", "B5", "B4", "B3", "B2", "B1"]))
        self.assertEqual(report["failed"], [])
        self.assertEqual(report["skills"], dict(plant_seed=6, water_crop=5, till_soil=4,
                                               clear_weeds=1, clear_twig=1, clear_stone=1))
        self.assertEqual(report["water_left"], [40, 35])
        again = live.verify(*self.simulate("lower", []))
        self.assertEqual((again["calls"], again["failed"]), (0, []))

    def test_any_five(self):
        self.assertFalse(live.verify(*self.simulate("auto", ["A3", "B2", "A4", "B6", "B4"]))["failed"])

    def test_kale_then_append(self):
        self.assertFalse(live.verify(*self.simulate("kale", ["A2", "A4", "A3"]))["failed"])
        extra = live.verify(*self.simulate("extra", ["B5", "A5"]))
        self.assertEqual(extra["seeds"][-1], {"472": 13, "477": 12})
        self.assertFalse(extra["failed"])

    def test_wrong_resources_neighbors_new_load_or_wrong_scope(self):
        args = self.simulate("kale", ["A2", "A4", "B5"])
        result = args[3]
        result["Player"]["Inventory"][5]["Quantity"] -= 1
        result["WaterLeft"] += 1
        result["LoadId"] = "e" * 32
        next(t for t in result["LandTiles"] if t["id"] == "B6")["watered"] = False
        self.assertEqual(set(live.verify(*args)["failed"]),
                         {"同局观察", "目标数量与范围", "种子消耗", "水量消耗", "非目标地块"})

    def test_mismatched_command_skill_sequence_and_screenshot(self):
        args = self.simulate("auto", ["A2", "B4", "B5", "B6", "A4"])
        path = args[0] / "events.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        next(r for r in records if r["event"] == "action")["args"][0] = 61
        records[-1]["completed"].reverse()
        records[1]["screenshot"] = "../outside.png"
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.assertEqual(set(live.verify(*args)["failed"]), {"实际动作", "技能顺序", "截图"})

    def test_repeat_rejects_action_or_stale_observation(self):
        args = self.simulate("auto", [])
        path = args[0] / "events.jsonl"
        lines = path.read_text().splitlines()
        lines.insert(1, '{"event":"action","name":"move","args":[60,19]}')
        path.write_text("\n".join(lines))
        self.assertIn("重复任务零动作", live.verify(*args)["failed"])

    def test_reject_unexpected_layout_or_loaded_game(self):
        game = Mock()
        game.observe.return_value = self.raw
        with self.assertRaises(StopRun):
            live.load_sample(game)
        game._request.assert_not_called()
        next(t for t in self.raw["LandTiles"] if t["id"] == "B1")["obstacle_id"] = "675"
        with self.assertRaises(StopRun):
            live.check_initial(self.raw)

    @patch("tests.live_v5.game_lock", new=nullcontext)
    @patch("tests.live_v5.time.sleep")
    @patch("builtins.print")
    def test_failing_verification_keeps_scene(self, *_):
        game = Mock()
        game.observe.side_effect = [{"WorldReady": False}, self.raw]
        game._request.return_value = b"true"
        with patch.object(live, "execute", side_effect=StopRun("失败")), self.assertRaises(StopRun):
            live.run(game, "lower", 1)
        game._request.assert_called_once_with("load_game_record%AgentV5_596780005", timeout=15)
