"""从固定版本的官方农场离线生成 V4 到 V6 独立样例，默认只写入临时目录。"""

import argparse
import hashlib
import tempfile
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET

SOURCE_NAME = "StarDojo_396780002"
SOURCE = Path.home() / ".config/StardewValley/Saves" / SOURCE_NAME
SAMPLE_ID = "496780004"
SAMPLE_NAME = f"AgentV4_{SAMPLE_ID}"
PLAYER = "Agent V4"
PRODUCTION_ID = "596780005"
PRODUCTION_NAME = f"AgentV5_{PRODUCTION_ID}"
PRODUCTION_PLAYER = "Agent V5"
JOURNEY_ID = "696780006"
JOURNEY_NAME = f"AgentV6_{JOURNEY_ID}"
JOURNEY_PLAYER = "Agent V6"
SOURCE_BLOBS = {
    "SaveGameInfo": "0a6394167e89be156ac396e1f24e7ff93fbf1e8e",
    SOURCE_NAME: "1667d4030584a8ba87c4d50a86f4898ba9e84e94",
}
FARM = './locations/GameLocation[@{http://www.w3.org/2001/XMLSchema-instance}type="Farm"]'
TILES = {(58 + i, y): f"{row}{i}" for row, y, n in (("A", 18, 9), ("B", 19, 7))
         for i in range(1, n + 1)}
MATURE = {"A1", "A2", "A3", "B1", "B2", "B3"}
WET = {"A3", "A6", "A8", "A9", "B3", "B6"}
EMPTY = {"A7", "B7"}
DEBRIS = {"B1": "674", "B2": "294", "B3": "343"}
BARE = {"A2", "A3", "B4"}
TILLED = {"A4", "A5", "B5", "B6"}
XSI = "http://www.w3.org/2001/XMLSchema-instance"


def _original(folder: Path, name: str) -> bytes:
    data = (folder / name).read_bytes()
    # 用官方 Git blob ID 拒绝玩家已推进过的存档及版本不一致的样例。
    digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if digest != SOURCE_BLOBS[name]:
        raise ValueError(f"原始样例校验不通过：{name}。请使用官方未修改的 save_farming。")
    return data


def _replace_once(data: bytes, old: bytes, new: bytes) -> bytes:
    if data.count(old) != 1:
        raise ValueError("无法唯一定位样例字段，停止生成。")
    return data.replace(old, new, 1)


def _rename(data: bytes, player: str = PLAYER) -> bytes:
    return _replace_once(data, b"<name>Agent Farming</name>", f"<name>{player}</name>".encode())


def _soil_xml(soil: ET.Element) -> bytes:
    # 仅替换目标地块的内部 XML，保留原始 BOM、xsi/xsd 声明和所有无关字节。
    return b"".join(ET.tostring(child, encoding="utf-8") for child in soil)


def _mixed_save(data: bytes) -> bytes:
    data = _replace_once(_rename(data), b"<uniqueIDForThisGame>396780002</uniqueIDForThisGame>",
                         f"<uniqueIDForThisGame>{SAMPLE_ID}</uniqueIDForThisGame>".encode())
    farm = ET.fromstring(data).find(FARM)
    if farm is None:
        raise ValueError("未找到原样例的农场地图。")
    seen = set()
    for soil in farm.findall("terrainFeatures/item/value/TerrainFeature[crop]"):
        point = (int(soil.findtext("Tile/X")), int(soil.findtext("Tile/Y")))
        name = TILES.get(point)
        if name is None:
            continue
        if name in seen:
            raise ValueError("同一目标格出现多次，停止生成。")
        seen.add(name)
        original = _soil_xml(soil)
        soil.find("state").text = "1" if name in WET else "0"
        if name in EMPTY:
            soil.remove(soil.find("crop"))
        elif name not in MATURE:
            soil.find("crop/currentPhase").text = "1"
        updated = _soil_xml(soil)
        if original != updated:
            data = _replace_once(data, original, updated)
    if seen != set(TILES.values()):
        raise ValueError("官方样例布局与预期不符。")
    return data


def _fragment(node: ET.Element) -> bytes:
    # 序列化子树时 ElementTree 会补充 xsi 声明，原存档已经在根元素声明过。
    return ET.tostring(node, encoding="utf-8").replace(f' xmlns:xsi="{XSI}"'.encode(), b"", 1)


def _add_seeds(data: bytes, bag: ET.Element, template: ET.Element, journey: bool) -> bytes:
    old = _fragment(bag)
    for slot, (item_id, name, price) in enumerate(
            (("472", "Parsnip Seeds", "10"), ("477", "Kale Seeds", "35")), start=5):
        if slot >= len(bag) or bag[slot].get(f"{{{XSI}}}nil") != "true":
            raise ValueError("样例背包的预留种子槽位非空。")
        if journey and item_id == "477":
            continue
        seed = deepcopy(template)
        for key, value in (("itemId", item_id), ("parentSheetIndex", item_id), ("name", name),
                           ("price", price), ("stack", "2" if journey else "15")):
            seed.find(key).text = value
        bag[slot] = seed
    return _replace_once(data, old, _fragment(bag))


def _point(item: ET.Element) -> tuple[int, int]:
    return int(item.findtext("key/Vector2/X")), int(item.findtext("key/Vector2/Y"))


def _production_save(info: bytes, save: bytes, *, journey: bool = False) -> tuple[bytes, bytes]:
    player, sample_id = (JOURNEY_PLAYER, JOURNEY_ID) if journey else (PRODUCTION_PLAYER, PRODUCTION_ID)
    info = _rename(info, player)
    save = _replace_once(_rename(save, player), b"<uniqueIDForThisGame>396780002</uniqueIDForThisGame>",
                         f"<uniqueIDForThisGame>{sample_id}</uniqueIDForThisGame>".encode())
    if journey:
        # 只在生成 V6 副本时设置起始本金，标题页与主存档保持一致。
        info = _replace_once(info, b"<money>50000</money>", b"<money>500</money>")
        save = _replace_once(save, b"<money>50000</money>", b"<money>500</money>")
    root = ET.fromstring(save)
    farm = root.find(FARM)
    if farm is None:
        raise ValueError("未找到原样例的农场地图。")

    # 从箱子里的防风草种子复制完整的物品结构，保留箱子和五件工具。
    seed = root.find(".//Item[itemId='472']")
    bag, metadata_bag = root.find("player/items"), ET.fromstring(info).find("items")
    if seed is None or bag is None or metadata_bag is None:
        raise ValueError("原样例缺少种子或背包。")
    info = _add_seeds(info, metadata_bag, seed, journey)
    save = _add_seeds(save, bag, seed, journey)

    terrain, objects = farm.find("terrainFeatures"), farm.find("objects")
    if terrain is None or objects is None or any(_point(item) in TILES for item in objects):
        raise ValueError("原样例地图缺失或实验区域已被占用。")
    old_terrain, old_objects = _fragment(terrain), _fragment(objects)
    seen = set()
    for item in list(terrain):
        x, y = _point(item)
        tile = TILES.get((x, y))
        if tile is None:
            continue
        soil = item.find("value/TerrainFeature")
        if tile in seen or soil is None or soil.get(f"{{{XSI}}}type") != "HoeDirt" or soil.find("crop") is None:
            raise ValueError("原实验田缺少作物或地块冲突。")
        seen.add(tile)
        if tile in BARE or tile in DEBRIS:
            terrain.remove(item)
        else:
            soil.find("state").text = "1" if tile == "B6" else "0"
            if tile in TILLED:
                soil.remove(soil.find("crop"))
            elif tile != "A1":
                soil.find("crop/currentPhase").text = "1"
        if tile in DEBRIS:
            template = next((obj for obj in objects if obj.findtext("value/Object/itemId") == DEBRIS[tile]), None)
            if template is None:
                raise ValueError(f"缺少 {tile} 所需的杂物模板。")
            obstacle = deepcopy(template)
            # 字典键、物品格坐标、像素碰撞框必须一致。
            for path, scale in (("key/Vector2", 1), ("value/Object/tileLocation", 1),
                                ("value/Object/boundingBox", 64), ("value/Object/boundingBox/Location", 64)):
                obstacle.find(f"{path}/X").text = str(x * scale)
                obstacle.find(f"{path}/Y").text = str(y * scale)
            objects.append(obstacle)
    if seen != set(TILES.values()):
        raise ValueError("官方样例布局与预期不符。")
    save = _replace_once(save, old_terrain, _fragment(terrain))
    return info, _replace_once(save, old_objects, _fragment(objects))


def prepare(source: Path, output_root: Path, *, version: int = 4) -> Path:
    info = _original(source, "SaveGameInfo")
    save = _original(source, SOURCE_NAME)
    if version == 4:
        sample_id, sample_name, player = SAMPLE_ID, SAMPLE_NAME, PLAYER
        info, save = _rename(info), _mixed_save(save)
    elif version == 5:
        sample_id, sample_name, player = PRODUCTION_ID, PRODUCTION_NAME, PRODUCTION_PLAYER
        info, save = _production_save(info, save)
    elif version == 6:
        sample_id, sample_name, player = JOURNEY_ID, JOURNEY_NAME, JOURNEY_PLAYER
        info, save = _production_save(info, save, journey=True)
    else:
        raise ValueError("仅支持生成 V4、V5 或 V6 样例。")
    if output_root.is_symlink() or output_root.resolve().is_relative_to(source.resolve()):
        raise ValueError("拒绝写入原始样例或符号链接目录。")
    if (output_root / "SaveGameInfo").exists():
        raise ValueError("请指定存档父目录，不要在已有存档内部生成。")
    output_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in output_root.iterdir():
        if entry.name.endswith("_" + sample_id):
            raise FileExistsError(f"V{version} 存档 ID 已被占用，未覆盖任何文件。")
        metadata = entry / "SaveGameInfo"
        if entry.is_dir() and not entry.is_symlink() and metadata.is_file() and not metadata.is_symlink():
            if ET.parse(metadata).findtext("name") == player:
                raise FileExistsError(f"已有同名角色 {player}，未覆盖任何文件。")

    # 目录和文件均排他创建。最后写入 SaveGameInfo，避免游戏提前识别半成品。
    dest = output_root / sample_name
    dest.mkdir(mode=0o700)
    for filename, content in ((sample_name, save), ("SaveGameInfo", info)):
        with (dest / filename).open("xb") as stream:
            stream.write(content)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", type=int, choices=(4, 5, 6), default=4, help="样例版本，默认 4")
    parser.add_argument("--source", type=Path, default=SOURCE, help="未改动的官方样例目录")
    parser.add_argument("--output-root", type=Path, help="新存档的父目录，默认新建临时目录")
    args = parser.parse_args()
    root = args.output_root or Path(tempfile.mkdtemp(prefix=f"stardew-v{args.version}-"))
    try:
        dest = prepare(args.source, root, version=args.version)
    except (OSError, ValueError, ET.ParseError) as exc:
        raise SystemExit(f"生成失败：{exc}") from None
    print(f"已生成独立样例 {dest}")
    for filename in ("SaveGameInfo", dest.name):
        print(hashlib.sha256((dest / filename).read_bytes()).hexdigest(), filename)


if __name__ == "__main__":
    main()
