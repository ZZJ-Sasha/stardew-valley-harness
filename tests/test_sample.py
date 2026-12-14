"""只用临时目录和合成 XML，离线测试不会接触本机游戏存档。"""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

from plugin import prepare_sample as sample


DECLARATION = (b'\xef\xbb\xbf<?xml version="1.0" encoding="utf-8"?>'
               b'<SaveGame xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
               b'xmlns:xsd="http://www.w3.org/2001/XMLSchema">')


def fake_save():
    soils = []
    for y, width in [(18, 9), (19, 7)]:
        for x in range(59, 59 + width):
            seed = "477" if (x, y) == (59, 18) else "472"
            soils.append(f'<item><value><TerrainFeature xsi:type="HoeDirt"><state>0</state>'
                         f'<Tile><X>{x}</X><Y>{y}</Y></Tile><crop><currentPhase>4</currentPhase>'
                         f'<seedIndex>{seed}</seedIndex></crop></TerrainFeature></value></item>')
    return (DECLARATION + b'<player><name>Agent Farming</name><stamina>270</stamina>'
            b'<WaterLeft>40</WaterLeft></player><dayOfMonth>2</dayOfMonth>'
            b'<uniqueIDForThisGame>396780002</uniqueIDForThisGame>'
            b'<locations><GameLocation xsi:type="Farm"><terrainFeatures>' +
            ''.join(soils).encode() + b'</terrainFeatures></GameLocation></locations></SaveGame>')


class SampleTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / sample.SOURCE_NAME
        self.source.mkdir()
        self.data = {"SaveGameInfo": b"<Farmer><name>Agent Farming</name></Farmer>",
                     sample.SOURCE_NAME: fake_save()}
        hashes = {}
        for name, data in self.data.items():
            (self.source / name).write_bytes(data)
            hashes[name] = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        replace_source = patch.dict(sample.SOURCE_BLOBS, hashes)
        replace_source.start()
        self.addCleanup(replace_source.stop)

    def test_preserves_source_and_makes_exact_layout(self):
        dest = sample.prepare(self.source, self.root)
        self.assertEqual(dest.name, "AgentV4_496780004")
        for name, data in self.data.items():
            self.assertEqual((self.source / name).read_bytes(), data)
        body = (dest / dest.name).read_bytes()
        self.assertTrue(body.startswith(DECLARATION))
        root = ET.fromstring(body)
        self.assertEqual(root.findtext("player/name"), "Agent V4")
        self.assertEqual(ET.parse(dest / "SaveGameInfo").findtext("name"), "Agent V4")
        self.assertEqual(root.findtext("uniqueIDForThisGame"), "496780004")
        self.assertEqual(root.findtext("player/stamina"), "270")
        self.assertEqual(root.findtext("player/WaterLeft"), "40")
        self.assertEqual(root.findtext("dayOfMonth"), "2")
        tiles = {}
        for soil in root.find(sample.FARM).findall("terrainFeatures/item/value/TerrainFeature"):
            x, y = int(soil.findtext("Tile/X")), int(soil.findtext("Tile/Y"))
            tile = ("A" if y == 18 else "B") + str(x - 58)
            tiles[tile] = (soil.findtext("crop/currentPhase"), soil.findtext("state"))
            if tile not in ("A7", "B7"):
                self.assertEqual(soil.findtext("crop/seedIndex"), "477" if tile == "A1" else "472")
        self.assertEqual(len(tiles), 16)
        for state, names in [
            (("4", "0"), "A1 A2 B1 B2"), (("4", "1"), "A3 B3"),
            (("1", "0"), "A4 A5 B4 B5"), (("1", "1"), "A6 A8 A9 B6"),
            ((None, "0"), "A7 B7"),
        ]:
            self.assertEqual({k for k, v in tiles.items() if v == state}, set(names.split()))

    def test_refuses_changed_source_before_output(self):
        for name, data in self.data.items():
            path = self.source / name
            path.write_bytes(data + b" ")
            with self.assertRaisesRegex(ValueError, "校验"):
                sample.prepare(self.source, self.root)
            self.assertFalse((self.root / sample.SAMPLE_NAME).exists())
            path.write_bytes(data)

    def test_refuses_existing_id_or_role(self):
        existing = self.root / "Other_496780004"
        existing.mkdir()
        with self.assertRaisesRegex(FileExistsError, "ID"):
            sample.prepare(self.source, self.root)
        existing = existing.rename(self.root / "Other_123")
        (existing / "SaveGameInfo").write_bytes(b"<Farmer><name>Agent V4</name></Farmer>")
        with self.assertRaisesRegex(FileExistsError, "同名"):
            sample.prepare(self.source, self.root)
        self.assertFalse((self.root / sample.SAMPLE_NAME).exists())

    def test_never_overwrites_or_writes_inside_a_save(self):
        with self.assertRaises(ValueError):
            sample.prepare(self.source, self.source)
        dest = sample.prepare(self.source, self.root)
        path = dest / dest.name
        path.write_bytes(b"new progress")
        with self.assertRaises(FileExistsError):
            sample.prepare(self.source, self.root)
        self.assertEqual(path.read_bytes(), b"new progress")
        with self.assertRaises(ValueError):
            sample.prepare(self.source, dest)
