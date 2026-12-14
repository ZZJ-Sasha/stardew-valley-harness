import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent.memory.production import Checkpoint, ProductionMemory
from agent.memory.session import SessionMemory
from agent.tasks.production import parse_production
from runtime.errors import StopRun
from tests.test_farm_state import mixed_frame
from tests.test_harness import frame
from tests.test_land_skills import ProductionFarm


class ProductionMemoryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "实验记录"
        self.memory = ProductionMemory(self.root)
        self.game = ProductionFarm()
        self.game.move(60, 18)
        self.game.turn(2)
        self.raw = self.game.observe()
        text = "在 B2 种羽衣甘蓝"
        self.chain = ["clear_twig", "till_soil", "plant_seed", "water_crop"]
        self.cp = Checkpoint(text, parse_production(text), {"B2": self.chain}, {"B2": []}, "task-1", 1)

    def test_every_verified_prefix_reopens_and_unconfirmed_action_blocks_fallback(self):
        self.assertIsNone(self.memory.latest(self.raw))
        self.assertIsNone(self.memory.previous_text(self.raw))
        self.assertFalse(self.root.exists())
        self.memory.save(self.raw, self.cp)
        game = self.game
        actions = [
            (0, lambda: game.clear_tile(60, 19, "294")),
            (1, lambda: game.till_soil(60, 19)),
            (6, lambda: game.plant_seed(60, 19, "477")),
            (2, lambda: game.water_crop(60, 19, "477", v5=True)),
        ]
        for step, (slot, act) in zip(self.chain, actions):
            self.memory.save(game.observe(), self.cp, uncertain=True)
            self.assertEqual(self.memory.previous_text(game.observe()), self.cp.text)
            with self.assertRaises(StopRun):
                ProductionMemory(self.root).latest(game.observe())
            game.choose_item(slot)
            act()
            self.cp.done["B2"].append(step)
            self.memory.save(game.observe(), self.cp)
            latest = ProductionMemory(self.root).latest(game.observe())
            self.assertEqual(latest, self.cp)
            if step == "plant_seed":
                self.assertEqual(latest.steps["B2"][len(latest.done["B2"]):], ["water_crop"])
        with closing(sqlite3.connect(self.memory.path)) as db:
            rows = db.execute("SELECT status FROM production_v5 ORDER BY id").fetchall()
        self.assertEqual(rows, [("partial",)] + [("uncertain",), ("partial",)] * 3
                         + [("uncertain",), ("success",)])

    def test_scoped_to_game_load_and_allows_reordering_inventory_and_clock_advance(self):
        self.memory.save(self.raw, self.cp)
        self.assertIsNone(self.memory.latest(self.raw | {"LoadId": "b" * 32}))
        self.assertIsNone(self.memory.previous_text(self.raw | {"LoadId": "b" * 32}))
        self.assertIsNone(self.memory.latest(mixed_frame()))
        self.raw["GameState"]["Time"] = 800
        self.raw["Player"]["Position"]["Y"] += 1
        bag = self.raw["Player"]["Inventory"]
        bag[8] = dict(bag[6], Quantity=5)
        bag[6]["Quantity"] -= 5
        self.raw["Crops"].reverse()
        self.raw["LandTiles"].reverse()
        self.assertEqual(self.memory.latest(self.raw), self.cp)

    def test_conflicting_farm_state_never_reactivates_an_old_task(self):
        self.memory.save(self.raw, self.cp)
        changed = self.game.observe()
        changed["Player"]["Inventory"][5]["Quantity"] -= 1
        self.assertEqual(self.memory.previous_text(changed), self.cp.text)
        with self.assertRaises(StopRun):
            self.memory.latest(changed)
        next_task = replace(self.cp, run_id="task-2")
        self.memory.save(changed, next_task)
        with self.assertRaises(StopRun):
            self.memory.latest(self.raw)
        self.assertEqual(self.memory.latest(changed), next_task)

    def test_identity_clock_neighbor_crop_and_soil_checked(self):
        self.memory.save(self.raw, self.cp)
        for path, value in [
            (("GameState", "Time"), 600), (("GameState", "Time"), 860),
            (("GameState", "DayOfMonth"), 3), (("Player", "Location"), "Town"),
            (("Player", "Name"), "Agent V4"), (("Crops", 1, "current_phase"), 7),
            (("LandTiles", 1, "tillable"), False), (("LandTiles", 14, "watered"), False),
            (("LandTiles", 10, "obstacle_id"), "295"), (("PlayerBusy",), True),
            (("DropsPending",), True),
        ]:
            with self.subTest(path=path), self.assertRaises(StopRun):
                changed = self.game.observe()
                target = changed
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                self.memory.latest(changed)

    def test_refuse_unverified_or_out_of_scope_progress(self):
        self.memory.save(self.raw, self.cp)
        for change in [
            dict(run_id="../bad"), dict(expected=True), dict(expected=2),
            dict(task=replace(self.cp.task, seed="472")), dict(text="种一格防风草"),
            dict(text="sk-invalid"), dict(done={}), dict(done={"B2": ["till_soil"]}),
            dict(steps={"B2": ["clear_twig", "plant_seed"]}),
            dict(steps={"B2": ["clear_stone", *self.chain[1:]]}),
            dict(steps={"B4": self.chain[1:]}, done={"B4": []}),
            dict(steps={"B8": self.chain}, done={"B8": []}),
            *(dict(done={"B2": self.chain[:count]}) for count in range(1, 5)),
        ]:
            with self.subTest(change=change), self.assertRaises(StopRun):
                self.memory.save(self.raw, replace(self.cp, **change))
        self.assertEqual(self.memory.latest(self.raw), self.cp)
        for private in (b"ScreenShot", b"Inventory", b"Agent V5", b"Parsnip", b"Position"):
            self.assertNotIn(private, self.memory.path.read_bytes())

    def test_unqualified_extra_and_partial_capacity(self):
        text = "再种两格"
        cp = replace(self.cp, text=text, task=replace(parse_production(text), seed="477"), expected=2)
        self.memory.save(self.raw, cp)
        self.assertEqual(self.memory.latest(self.raw), cp)

    def test_legacy_sessions_are_independent(self):
        old = SessionMemory(self.root)
        raw = frame(watered=True)
        old.remember(raw, "浇一格", dict(strategy="snake", scope="A", quantity=1), ["A6"], "v3")
        self.assertIsNone(self.memory.latest(self.raw))
        self.memory.save(self.raw, self.cp)
        self.assertEqual(old.latest(raw)["run_id"], "v3")
        self.assertIsNone(old.latest(self.raw))
        self.assertEqual(self.memory.latest(self.raw), self.cp)

    def test_corrupt_latest_row_blocks_resume_and_preserves_text_for_comparison(self):
        self.memory.save(self.raw, self.cp)
        self.memory.save(self.raw, self.cp, uncertain=True)
        with closing(sqlite3.connect(self.memory.path)) as db, db:
            db.execute("UPDATE production_v5 SET status='partial', context='{}' WHERE id=2")
        self.assertEqual(self.memory.previous_text(self.raw), self.cp.text)
        with self.assertRaises(StopRun):
            self.memory.latest(self.raw)

    def test_database_symlink_not_followed(self):
        self.root.mkdir()
        self.memory.path.symlink_to(self.root.parent / "other.sqlite3")
        with self.assertRaises(StopRun):
            self.memory.save(self.raw, self.cp)
        with self.assertRaises(StopRun):
            self.memory.latest(self.raw)
        self.assertFalse((self.root.parent / "other.sqlite3").exists())
