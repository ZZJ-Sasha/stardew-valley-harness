"""每次运行独立保存操作轨迹和游戏视口截图。"""

import base64
import json
import struct
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from runtime.errors import StopRun


def _pick(data: dict, *fields: str) -> dict:
    return {key: data[key] for key in fields if key in data}


def summarize_observation(raw: dict) -> dict:
    # 保留游戏原字段名及背包空槽，便于逐步对照指令和实际状态。
    player = raw["Player"]
    return {
        **_pick(raw, "SaveId", "MenuOpen", "PlayerBusy", "Multiplayer", "WateringV2", "WaterLeft",
                "HarvestV4", "MaxItems", "ProductionV5", "LandTiles", "LoadId", "DropsPending",
                "JourneyV6", "Transit", "NavigationError", "PierreShop"),
        **({"SeedPrices": _pick(raw["SeedPrices"], "472", "477")} if raw.get("JourneyV6") else {}),
        "Player": {
            **_pick(player, "Location", "FacingDirection", "Stamina", "Money"),
            "Position": _pick(player["Position"], "X", "Y"),
            "Inventory": [
                _pick(item, "Name", "Quantity", "ItemId", "Quality") if item else None
                for item in player["Inventory"]
            ],
            "CurrentInventory": _pick(player["CurrentInventory"], "Index", "CurrentItem"),
        },
        "GameState": _pick(raw["GameState"], "Year", "Season", "DayOfMonth", "Time", "Weather"),
        "CurrentMenuData": _pick(raw["CurrentMenuData"], "type"),
        "Crops": [
            {
                **_pick(crop, "id", "isDead", "isWatered", "current_phase", "ready_to_harvest",
                        "needs_watering", "harvest_method", "harvest_item_id", "regrows", "can_store"),
                "position": (crop["position"] if isinstance(crop["position"], str)
                             else _pick(crop["position"], "X", "Y")),
            }
            for crop in raw["Crops"]
        ],
    }


def _chunk(kind: bytes, payload: bytes) -> bytes:
    checksum = zlib.crc32(payload, zlib.crc32(kind))
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)


def _screenshot_png(raw: dict) -> bytes:
    encoded = raw.get("ScreenShot")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("插件未返回截图")
    width, height = raw["MetaData"]["ViewportSize"]
    if not all(type(n) is int and 0 < n <= 8192 for n in (width, height)):
        raise ValueError("视口尺寸无效")
    size = width * height * 4
    if len(encoded) != 4 * ((size + 2) // 3):
        raise ValueError("截图长度和视口尺寸不符")
    pixels = memoryview(base64.b64decode(encoded, validate=True))
    if len(pixels) != size:
        raise ValueError("RGBA 字节数和视口尺寸不符")

    # PNG 色彩类型 6 = RGBA，每行开头的 0 表示无滤波。低压缩级别缩短动作间隔。
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressor = zlib.compressobj(level=1)
    stride = width * 4
    data = bytearray()
    for start in range(0, size, stride):
        data.extend(compressor.compress(b"\0"))
        data.extend(compressor.compress(pixels[start:start + stride]))
    data.extend(compressor.flush())
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", bytes(data))
        + _chunk(b"IEND", b"")
    )


class Recorder:
    def __init__(self, root: Path, *, notify: Callable[[dict], None] | None = None,
                 cancelled: Callable[[], bool] | None = None):
        root.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now().strftime("%Y%m%d-%H%M%S-")
        self.directory = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        self._counter = 0
        self.notify = notify
        self.cancelled = cancelled

    def check_stop(self) -> None:
        """只在执行器确认上一项已结算、下一项尚未开始时调用。"""
        if self.cancelled and self.cancelled():
            raise StopRun("已按要求停止后续操作。")

    def record(self, event: str, **details) -> None:
        entry = {**details, "time": datetime.now(timezone.utc).isoformat(), "event": event}
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
        if self.notify:
            self.notify(entry)

    def snapshot(self, raw: dict, **details) -> None:
        self._counter += 1
        path = self.directory / f"{self._counter:04d}.png"
        details["observation"] = summarize_observation(raw)
        try:
            path.write_bytes(_screenshot_png(raw))
            details["screenshot"] = path.name
        except (KeyError, TypeError, ValueError, OSError, zlib.error) as exc:
            details["screenshot"] = None
            details["screenshot_error"] = str(exc)
        self.record("snapshot", **details)
