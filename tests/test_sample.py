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
BAG = b'<items>' + b'<Item xsi:type="Tool" />' * 5 + b'<Item xsi:nil="true" />' * 31 + b'</items>'


def fake_save():
    soils = []
    for y, width in [(18, 9), (19, 7)]:
        for x in range(59, 59 + width):
            seed = "477" if (x, y) == (59, 18) else "472"
            soils.append(f'<item><key><Vector2><X>{x}</X><Y>{y}</Y></Vector2></key>'
                         f'<value><TerrainFeature xsi:type="HoeDirt"><state>0</state>'
                         f'<Tile><X>{x}</X><Y>{y}</Y></Tile><crop><currentPhase>4</currentPhase>'
                         f'<seedIndex>{seed}</seedIndex></crop></TerrainFeature></value></item>')
    objects = []
    for x, item_id in enumerate(("674", "294", "343")):
        pos = f"<X>{x}</X><Y>1</Y>"
        objects.append(f'<item><key><Vector2>{pos}</Vector2></key><value><Object>'
                       f'<itemId>{item_id}</itemId><tileLocation>{pos}</tileLocation>'
                       f'<boundingBox>{pos}<Location>{pos}</Location></boundingBox></Object></value></item>')
    return (DECLARATION + b'<player><name>Agent Farming</name><money>50000</money><stamina>270</stamina>'
            b'<WaterLeft>40</WaterLeft>' + BAG + b'</player><dayOfMonth>2</dayOfMonth>'
            b'<uniqueIDForThisGame>396780002</uniqueIDForThisGame><chest>'
            b'<Item xsi:type="Object"><itemId>472</itemId><parentSheetIndex>472</parentSheetIndex>'
            b'<name>Parsnip Seeds</name><stack>15</stack><price>10</price></Item></chest>'
            b'<locations><GameLocation xsi:type="Farm"><terrainFeatures>' +
            ''.join(soils).encode() + b'</terrainFeatures><objects>' +
            ''.join(objects).encode() + b'</objects></GameLocation></locations></SaveGame>')


class SampleTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / sample.SOURCE_NAME
        self.source.mkdir()
        self.data = {"SaveGameInfo": (DECLARATION.replace(b"SaveGame ", b"Farmer ") +
                                      b"<name>Agent Farming</name><money>50000</money>" + BAG + b"</Farmer>"),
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
            for version in (4, 5, 6):
                with self.assertRaisesRegex(ValueError, "校验"):
                    sample.prepare(self.source, self.root, version=version)
            self.assertEqual(list(self.root.iterdir()), [self.source])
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

    def test_production_layout_and_seeds_preserve_v4_and_original(self):
        mixed = sample.prepare(self.source, self.root)
        v4 = (mixed / mixed.name).read_bytes()
        dest = sample.prepare(self.source, self.root, version=5)
        self.assertEqual(dest.name, "AgentV5_596780005")
        body = (dest / dest.name).read_bytes()
        self.assertTrue(body.startswith(DECLARATION))
        root, info = ET.fromstring(body), ET.parse(dest / "SaveGameInfo")
        self.assertEqual(root.findtext("uniqueIDForThisGame"), "596780005")
        self.assertEqual(root.findtext("player/name"), "Agent V5")
        self.assertEqual(info.findtext("name"), "Agent V5")
        self.assertEqual(ET.tostring(root.find("player/items")), ET.tostring(info.find("items")))
        bag = root.findall("player/items/Item")
        self.assertEqual(len(bag), 36)
        self.assertEqual([(i.findtext("itemId"), i.findtext("parentSheetIndex"),
                           i.findtext("name"), i.findtext("stack")) for i in bag if i.find("itemId") is not None],
                         [("472", "472", "Parsnip Seeds", "15"), ("477", "477", "Kale Seeds", "15")])
        self.assertEqual(root.findtext("chest/Item/itemId"), "472")
        self.assertEqual((mixed / mixed.name).read_bytes(), v4)
        for name, data in self.data.items():
            self.assertEqual((self.source / name).read_bytes(), data)

        farm = root.find(sample.FARM)
        soils = {}
        for soil in farm.findall("terrainFeatures/item/value/TerrainFeature"):
            tile = sample.TILES[int(soil.findtext("Tile/X")), int(soil.findtext("Tile/Y"))]
            soils[tile] = soil.findtext("crop/seedIndex"), soil.findtext("crop/currentPhase"), soil.findtext("state")
        self.assertEqual(soils, {
            "A1": ("477", "4", "0"),
            **{tile: ("472", "1", "0") for tile in ("A6", "A7", "A8", "A9", "B7")},
            **{tile: (None, None, "0") for tile in ("A4", "A5", "B5")},
            "B6": (None, None, "1"),
        })
        objects = farm.findall("objects/item")
        self.assertEqual(len(objects), 6)
        for entry, (x, item_id) in zip(objects[3:], enumerate(("674", "294", "343"), 59)):
            self.assertEqual(entry.findtext("value/Object/itemId"), item_id)
            for path, scale in (("key/Vector2", 1), ("value/Object/tileLocation", 1),
                                ("value/Object/boundingBox", 64), ("value/Object/boundingBox/Location", 64)):
                self.assertEqual(entry.findtext(path + "/X"), str(x * scale))
                self.assertEqual(entry.findtext(path + "/Y"), str(19 * scale))

    def test_production_rejects_occupied_slots_or_missing_debris(self):
        info, save = self.data["SaveGameInfo"], self.data[sample.SOURCE_NAME]
        with self.assertRaisesRegex(ValueError, "槽位"):
            sample._production_save(info, save.replace(b'<Item xsi:nil="true" />', b'<Item />', 1))
        with self.assertRaisesRegex(ValueError, "杂物"):
            sample._production_save(info, save.replace(b'<itemId>343</itemId>', b'<itemId>999</itemId>'))

    def test_journey_preserves_layout_and_starts_with_limited_funds_and_seeds(self):
        original = sample.prepare(self.source, self.root, version=5)
        body = (original / original.name).read_bytes()
        dest = sample.prepare(self.source, self.root, version=6)
        self.assertEqual(dest.name, "AgentV6_696780006")
        root, info = ET.parse(dest / dest.name), ET.parse(dest / "SaveGameInfo")
        self.assertEqual(root.findtext("uniqueIDForThisGame"), "696780006")
        for player in (root.find("player"), info.getroot()):
            self.assertEqual(player.findtext("name"), "Agent V6")
            self.assertEqual(player.findtext("money"), "500")
            bag = player.findall("items/Item")
            self.assertEqual(len(bag), 36)
            self.assertEqual([(i.findtext("itemId"), i.findtext("stack")) for i in bag[5:]
                              if i.find("itemId") is not None], [("472", "2")])
        self.assertEqual(ET.tostring(root.find(sample.FARM)), ET.tostring(ET.fromstring(body).find(sample.FARM)))
        self.assertEqual((original / original.name).read_bytes(), body)
        for name, data in self.data.items():
            self.assertEqual((self.source / name).read_bytes(), data)
        with self.assertRaises(FileExistsError):
            sample.prepare(self.source, self.root, version=6)
        dest.rename(self.root / "AgentV6_123")
        with self.assertRaisesRegex(FileExistsError, "同名"):
            sample.prepare(self.source, self.root, version=6)

    def test_production_rejects_id_or_name_collision_and_preserves_progress(self):
        existing = self.root / "Another_596780005"
        existing.mkdir()
        with self.assertRaisesRegex(FileExistsError, "ID"):
            sample.prepare(self.source, self.root, version=5)
        existing = existing.rename(self.root / "Another_123")
        (existing / "SaveGameInfo").write_bytes(b"<Farmer><name>Agent V5</name></Farmer>")
        with self.assertRaisesRegex(FileExistsError, "同名"):
            sample.prepare(self.source, self.root, version=5)
        self.assertFalse((self.root / "AgentV5_596780005").exists())
        dest = sample.prepare(self.source, self.root / "other", version=5)
        (dest / dest.name).write_bytes(b"new progress")
        with self.assertRaises(FileExistsError):
            sample.prepare(self.source, dest.parent, version=5)
        self.assertEqual((dest / dest.name).read_bytes(), b"new progress")
