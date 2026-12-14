import base64
import copy
import json
import struct
import tempfile
import unittest
import zlib
from datetime import datetime
from pathlib import Path

from watering.recorder import Recorder


class RecorderTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name) / "runs"
        self.recorder = Recorder(self.root)
        self.log = self.recorder.directory / "events.jsonl"
        self.raw = {
            "Player": {
                "Name": "DO_NOT_LOG",
                "Location": "Farm",
                "Position": {"X": 64, "Y": 17},
                "FacingDirection": 2,
                "Inventory": [None, {"Name": "Watering Can", "Quantity": 1}],
                "CurrentInventory": {"Index": 1, "CurrentItem": "Watering Can"},
            },
            "GameState": {"Year": 1, "Season": "spring", "DayOfMonth": 2, "Time": 600},
            "CurrentMenuData": {"type": "No Menu", "message": "DO_NOT_LOG"},
            "Crops": [{"position": {"X": 64, "Y": 18}, "id": "472", "isWatered": False}],
            "NPCs": ["DO_NOT_LOG"],
            "MetaData": {"ViewportSize": [2, 2]},
            "ScreenShot": base64.b64encode(bytes(range(16))).decode(),
        }

    def events(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_runs_are_unique_and_records_are_appended(self):
        self.assertNotEqual(self.recorder.directory, Recorder(self.root).directory)
        self.recorder.record("action", step=1, action="浇水")
        self.recorder.snapshot(self.raw, step=1)
        action, snapshot = self.events()
        self.assertEqual(action["event"], "action")
        self.assertEqual(action["action"], "浇水")
        self.assertIsNotNone(datetime.fromisoformat(action["time"]).tzinfo)
        self.assertEqual(snapshot["event"], "snapshot")
        self.assertEqual(snapshot["step"], action["step"])

    def test_whitelist_preserves_slots_and_does_not_mutate_game_data(self):
        original = copy.deepcopy(self.raw)
        self.recorder.snapshot(self.raw)
        self.assertEqual(original, self.raw)
        self.assertNotIn("DO_NOT_LOG", self.log.read_text(encoding="utf-8"))
        self.assertNotIn(self.raw["ScreenShot"], self.log.read_text(encoding="utf-8"))
        obs = self.events()[0]["observation"]
        self.assertEqual(obs["Crops"], original["Crops"])
        self.assertEqual(obs["Player"]["Inventory"], original["Player"]["Inventory"])
        self.assertEqual(obs["CurrentMenuData"], {"type": "No Menu"})

    def test_macos_string_coordinate_survives_recording(self):
        self.raw["Crops"][0]["position"] = "64, 18"
        self.recorder.snapshot(self.raw)
        self.assertEqual(self.events()[0]["observation"]["Crops"][0]["position"], "64, 18")

    def test_png_has_valid_chunks_and_scanlines(self):
        self.recorder.snapshot(self.raw)
        self.recorder.snapshot(self.raw)
        first, second = self.events()
        self.assertNotEqual(first["screenshot"], second["screenshot"])
        self.assertFalse(Path(first["screenshot"]).is_absolute())
        png = (self.recorder.directory / first["screenshot"]).read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        chunks = {}
        offset = 8
        while offset < len(png):
            size, kind = struct.unpack_from(">I4s", png, offset)
            end = offset + 8 + size
            chunks[kind] = png[offset + 8:end]
            checksum = struct.unpack_from(">I", png, end)[0]
            self.assertEqual(checksum, zlib.crc32(kind + chunks[kind]))
            offset = end + 4
        self.assertEqual(list(chunks), [b"IHDR", b"IDAT", b"IEND"])
        self.assertEqual(struct.unpack(">IIBBBBB", chunks[b"IHDR"]), (2, 2, 8, 6, 0, 0, 0))
        pixels = zlib.decompress(chunks[b"IDAT"])
        self.assertEqual(pixels, b"\0" + bytes(range(8)) + b"\0" + bytes(range(8, 16)))

    def test_malformed_or_missing_screenshot_keeps_observation(self):
        for change in (
            {"ScreenShot": None},
            {"ScreenShot": "!" * 24},
            {"MetaData": {}},
            {"MetaData": {"ViewportSize": [0, 8]}},
            {"MetaData": {"ViewportSize": [3, 3]}},
        ):
            with self.subTest(change=change):
                self.recorder.snapshot({**self.raw, **change})
                entry = self.events()[-1]
                self.assertIsNone(entry["screenshot"])
                self.assertTrue(entry["screenshot_error"])
                self.assertEqual(entry["observation"]["Crops"], self.raw["Crops"])
