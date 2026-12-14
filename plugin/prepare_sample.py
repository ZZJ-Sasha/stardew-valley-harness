"""从固定版本的官方农场离线生成独立 V4 样例，默认只写入临时目录。"""

import argparse
import hashlib
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

SOURCE_NAME = "StarDojo_396780002"
SOURCE = Path.home() / ".config/StardewValley/Saves" / SOURCE_NAME
SAMPLE_ID = "496780004"
SAMPLE_NAME = f"AgentV4_{SAMPLE_ID}"
PLAYER = "Agent V4"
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


def _rename(data: bytes) -> bytes:
    return _replace_once(data, b"<name>Agent Farming</name>", f"<name>{PLAYER}</name>".encode())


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


def prepare(source: Path, output_root: Path) -> Path:
    info = _rename(_original(source, "SaveGameInfo"))
    save = _mixed_save(_original(source, SOURCE_NAME))
    if output_root.is_symlink() or output_root.resolve().is_relative_to(source.resolve()):
        raise ValueError("拒绝写入原始样例或符号链接目录。")
    if (output_root / "SaveGameInfo").exists():
        raise ValueError("请指定存档父目录，不要在已有存档内部生成。")
    output_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in output_root.iterdir():
        if entry.name.endswith("_" + SAMPLE_ID):
            raise FileExistsError("V4 存档 ID 已被占用，未覆盖任何文件。")
        metadata = entry / "SaveGameInfo"
        if entry.is_dir() and not entry.is_symlink() and metadata.is_file() and not metadata.is_symlink():
            if ET.parse(metadata).findtext("name") == PLAYER:
                raise FileExistsError("已有同名角色 Agent V4，未覆盖任何文件。")

    # 目录和文件均排他创建。最后写入 SaveGameInfo，避免游戏提前识别半成品。
    dest = output_root / SAMPLE_NAME
    dest.mkdir(mode=0o700)
    for filename, content in ((SAMPLE_NAME, save), ("SaveGameInfo", info)):
        with (dest / filename).open("xb") as stream:
            stream.write(content)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE, help="未改动的官方样例目录")
    parser.add_argument("--output-root", type=Path, help="新存档的父目录，默认新建临时目录")
    args = parser.parse_args()
    root = args.output_root or Path(tempfile.mkdtemp(prefix="stardew-v4-"))
    try:
        dest = prepare(args.source, root)
    except (OSError, ValueError, ET.ParseError) as exc:
        raise SystemExit(f"生成失败：{exc}") from None
    print(f"已生成独立样例 {dest}")
    for filename in ("SaveGameInfo", SAMPLE_NAME):
        print(hashlib.sha256((dest / filename).read_bytes()).hexdigest(), filename)


if __name__ == "__main__":
    main()
