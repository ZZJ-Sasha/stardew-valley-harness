import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent.memory.session import SessionMemory
from runtime.errors import StopRun
from runtime.recorder import summarize_observation
from tests.test_farm_state import mixed_frame
from tests.test_harness import frame


class SessionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "模拟 runs"
        self.memory = SessionMemory(self.root)
        self.db = self.root / "session.sqlite3"
        self.raw = dict(frame(watered=True), WateringV2=True, WaterLeft=39,
                        ScreenShot="RAW_PIXELS_MUST_NOT_BE_SAVED")
        self.plan = dict(scope="A", strategy="left_to_right", quantity=1, optional={"order": ["A6"]})
        self.entry = dict(task="浇上排一株", strategy=self.plan, completed=["A6"], run_id="task-1")

    def legacy(self, name, status="success", raw=None, row="A", priority="right"):
        path = self.root / name / "events.jsonl"
        path.parent.mkdir(parents=True)
        records = [
            dict(event="task_start", task="浇一株", mode="plan" if status == "preview" else "agent"),
            dict(event="snapshot", observation=summarize_observation(frame())),
            dict(event="decision", row=row, priority=priority, quantity=1, target="A6", action="water_crop"),
            dict(event="snapshot", observation=summarize_observation(raw or self.raw)),
            dict(event="task_end", status=status, completed=["A6"]),
        ]
        path.write_text("".join(json.dumps(e) + "\n" for e in records), encoding="utf-8")
        return path

    def test_reopen_with_clock_advance_and_reordered_crops(self):
        self.assertIsNone(self.memory.latest(self.raw))
        self.memory.remember(self.raw, **self.entry)
        self.assertTrue(self.db.is_file())
        self.assertNotIn(b"RAW_PIXELS", self.db.read_bytes())
        self.assertNotIn(b"Agent Farming", self.db.read_bytes())
        self.raw["GameState"]["Time"] = 810
        self.raw["Player"]["Position"]["X"] += 3
        self.raw["Crops"][0]["position"] = "64, 18"
        self.raw["Crops"].reverse()
        self.assertEqual(SessionMemory(self.root).latest(self.raw), self.entry)

    def test_all_or_resource_limited_quantity(self):
        self.plan.update(minimum_stamina=250, minimum_water=0, maximum_water=None)
        for quantity in (None, 4):
            with self.subTest(quantity=quantity):
                self.plan["quantity"] = quantity
                self.memory.remember(self.raw, **self.entry)
                self.assertEqual(self.memory.latest(self.raw), self.entry)

    def test_invalid_resource_limits_and_quantity(self):
        for key, value in (("minimum_stamina", None), ("minimum_water", False),
                           ("maximum_water", -1), ("maximum_water", 3.5), ("quantity", 17)):
            with self.subTest(key=key), self.assertRaises(StopRun):
                strategy = dict(self.plan, **{key: value})
                self.memory.remember(self.raw, **dict(self.entry, strategy=strategy))
        self.assertFalse(self.db.exists())

    def test_rollback_and_any_crop_or_world_difference_invalidate(self):
        self.memory.remember(self.raw, **self.entry)
        for path, value in [
            (("SaveId",), "123"), (("Player", "Location"), "Town"),
            (("GameState", "Time"), 600), (("GameState", "DayOfMonth"), 3),
            (("Crops", 1, "id"), "477"), (("Crops", 1, "position"), "66, 18"),
            (("Crops", 1, "isWatered"), True), (("Crops", 1, "isDead"), True),
            (("Crops",), self.raw["Crops"][:1]),
        ]:
            with self.subTest(path=path):
                changed = deepcopy(self.raw)
                obj = changed
                for key in path[:-1]:
                    obj = obj[key]
                obj[path[-1]] = value
                self.assertIsNone(self.memory.latest(changed))

    def test_latest_database_entry_prevents_older_matches(self):
        self.legacy("initial")
        self.memory.remember(self.raw, **self.entry)
        later = deepcopy(self.raw)
        later["Crops"][1]["isWatered"] = True
        updated = dict(self.entry, run_id="task-2", completed=["A7"])
        self.memory.remember(later, **updated)
        self.assertEqual(self.memory.latest(later), updated)
        self.assertIsNone(self.memory.latest(self.raw))

    def test_invalid_write_does_not_replace_valid_context(self):
        self.memory.remember(self.raw, **self.entry)
        for change in (dict(strategy=dict(self.plan, strategy="move")), dict(completed=["A7"]),
                       dict(completed=[]), dict(completed=["A6", "A6"]), dict(run_id="../outside"),
                       dict(strategy=dict(self.plan, data={"ScreenShot": "private"}))):
            with self.subTest(change=change), self.assertRaises(StopRun):
                self.memory.remember(self.raw, **dict(self.entry, **change))
        self.assertEqual(self.memory.latest(self.raw), self.entry)

    def test_corrupt_database_never_resurrects_old_log(self):
        self.legacy("initial")
        self.memory.remember(self.raw, **self.entry)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE sessions SET context='not-json'")
        self.assertIsNone(self.memory.latest(self.raw))

    def test_read_only_legacy_uses_last_frame_ignores_preview_and_failure(self):
        log = self.legacy("01")
        before = log.read_bytes()
        self.legacy("02", "preview")
        self.legacy("03", "stopped")
        self.assertEqual(self.memory.latest(self.raw), {
            "task": "浇一株", "strategy": dict(scope="A", strategy="right_to_left", quantity=1),
            "completed": ["A6"], "run_id": "01",
        })
        self.assertEqual(log.read_bytes(), before)
        self.assertFalse(self.db.exists())

    def test_legacy_priorities(self):
        for index, (priority, expected) in enumerate([
            ("left", "left_to_right"), ("nearest", "nearest_first"), ("any", "snake"),
        ]):
            self.legacy(str(index), row="any", priority=priority)
            self.assertEqual(self.memory.latest(self.raw)["strategy"],
                             dict(scope="all", strategy=expected, quantity=1))

    def test_mismatched_latest_success_blocks_legacy_backtracking(self):
        self.legacy("01")
        latest = deepcopy(self.raw)
        latest["GameState"]["Time"] = 620
        self.legacy("02", raw=latest)
        self.assertIsNone(self.memory.latest(self.raw))
        self.assertEqual(self.memory.latest(latest)["run_id"], "02")

    def test_links_cannot_import_external_state(self):
        log = self.legacy("initial")
        outside = self.root.parent / "outside"
        log.rename(outside)
        log.symlink_to(outside)
        self.assertIsNone(self.memory.latest(self.raw))
        self.db.symlink_to(outside)
        with self.assertRaises(StopRun):
            self.memory.remember(self.raw, **self.entry)


class CareSessionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.memory = SessionMemory(self.root)
        self.raw = mixed_frame()
        # A1 用镰刀收羽衣甘蓝，A2 收防风草，A4 浇水。
        self.raw["Crops"] = [c for c in self.raw["Crops"] if c["position"] not in ("59, 18", "60, 18")]
        self.watered = next(c for c in self.raw["Crops"] if c["position"] == "62, 18")
        self.watered.update(isWatered=True, needs_watering=False)
        self.bag = self.raw["Player"]["Inventory"]
        self.bag[5] = dict(Name="Kale", ItemId="250", Quantity=1, Quality=0)
        self.bag[6] = dict(Name="Parsnip", ItemId="24", Quantity=4, Quality=0)
        plan = dict(mode="care", scope="A", quantity=None, order="harvest_first",
                    route="left_to_right", seed=None)
        self.done = [
            dict(target="A1", skill="harvest_with_scythe", result="success", inventory_delta={"250": 1}),
            dict(target="A2", skill="harvest_crop", result="success", inventory_delta={"24": 1}),
            dict(target="A4", skill="water_crop", result="success", inventory_delta={}),
        ]
        self.entry = dict(task="照料上排", strategy=plan, completed=self.done, run_id="care-1")

    def test_care_reopens_after_stacks_move_and_clock_advances(self):
        self.memory.remember_care(self.raw, **self.entry)
        self.raw["GameState"]["Time"] = 900
        self.raw["Crops"].reverse()
        self.bag[5], self.bag[8] = None, self.bag[5]
        self.bag[6]["Quantity"] = 1
        self.bag[9] = dict(self.bag[6], Quantity=3)
        self.assertEqual(SessionMemory(self.root).latest(self.raw), dict(self.entry, version=4))
        self.assertNotIn(b"Parsnip", self.memory.path.read_bytes())

    def test_harvest_only_for_single_seed(self):
        plan = dict(self.entry["strategy"], mode="harvest", quantity=1, seed="477")
        entry = dict(self.entry, strategy=plan, completed=self.done[:1])
        self.memory.remember_care(self.raw, **entry)
        self.assertEqual(self.memory.latest(self.raw), dict(entry, version=4))

    def test_identity_time_inventory_and_maturity_must_match(self):
        self.memory.remember_care(self.raw, **self.entry)
        for path, value in [
            (("GameState", "Time"), 600),
            (("Player", "Inventory", 6, "Quantity"), 3),
            (("Player", "Inventory", 5), None),
            (("Crops", 0, "ready_to_harvest"), not self.raw["Crops"][0]["ready_to_harvest"]),
            (("Crops", 0, "needs_watering"), not self.raw["Crops"][0]["needs_watering"]),
            (("Crops", 0, "current_phase"), 7), (("Crops", 0, "regrows"), True),
            (("Crops", 0, "position"), "59, 18"),
        ]:
            with self.subTest(path=path):
                changed = deepcopy(self.raw)
                obj = changed
                for key in path[:-1]:
                    obj = obj[key]
                obj[path[-1]] = value
                self.assertIsNone(self.memory.latest(changed))
        self.raw.update(SaveId="396780002")
        self.raw["Player"]["Name"] = "Agent Farming"
        self.assertIsNone(self.memory.latest(self.raw))

    def test_empty_harvested_tiles_and_live_wet_plants_are_required(self):
        harvested = next(c for c in mixed_frame()["Crops"] if c["position"] == "59, 18")
        for dead in (False, True):
            self.raw["Crops"].append(dict(harvested, isDead=dead))
            with self.subTest(dead=dead), self.assertRaises(StopRun):
                self.memory.remember_care(self.raw, **self.entry)
            self.raw["Crops"].pop()
        self.watered["isWatered"] = False
        with self.assertRaises(StopRun):
            self.memory.remember_care(self.raw, **self.entry)
        self.assertFalse(self.memory.path.exists())

    def test_failed_or_forged_completion_does_not_replace_last_success(self):
        self.memory.remember_care(self.raw, **self.entry)
        for change in (dict(result="failed"), dict(skill="water_crop"), dict(target="A2"),
                       dict(inventory_delta={"250": True}), dict(inventory_delta={"24": 1}),
                       dict(inventory_delta={"250": 2})):
            bad = [dict(self.done[0], **change), *self.done[1:]]
            with self.subTest(change=change), self.assertRaises(StopRun):
                self.memory.remember_care(self.raw, **dict(self.entry, completed=bad))
        self.assertEqual(self.memory.latest(self.raw), dict(self.entry, version=4))

    def test_append_preserves_original_v3_row_and_never_backtracks(self):
        # 固定旧版格式生成历史行，避免新版读写同时改错仍能互相验证。
        state = ["396780002", "Farm", 1, "spring", 2,
                 [(64, 18, "472", False, True), (65, 18, "472", False, False)]]
        digest = sha256(json.dumps(state).encode()).hexdigest()
        old = dict(task="浇一株", strategy=dict(scope="A", strategy="snake", quantity=1),
                   completed=["A6"], run_id="watering-1")
        with closing(sqlite3.connect(self.memory.path)) as db, db:
            db.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, signature TEXT NOT NULL, "
                       "clock INTEGER NOT NULL, context TEXT NOT NULL, world TEXT NOT NULL)")
            db.execute("INSERT INTO sessions VALUES (1, ?, 610, ?, '{}')", (digest, json.dumps(old)))
        self.assertEqual(self.memory.latest(frame(watered=True)), old)
        self.memory.remember_care(self.raw, **self.entry)
        self.assertIsNone(self.memory.latest(frame(watered=True)))
        self.assertEqual(self.memory.latest(self.raw), dict(self.entry, version=4))
        with closing(sqlite3.connect(self.memory.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM sessions ORDER BY id").fetchone(),
                             (1, digest, 610, json.dumps(old), "{}"))
