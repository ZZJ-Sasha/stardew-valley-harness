"""校验农场原始帧。其他地图使用 game.world.inspect_world。"""

import re
from math import isfinite

from game.constants import (
    JOURNEY_ID,
    MIXED_ID,
    OBSTACLES,
    PLOT,
    PRODUCE,
    PRODUCTION_ID,
    SAMPLE_PLAYERS,
)
from game.models import Crop, LandTile, Observation, Point, Stack
from runtime.errors import StopRun


def parse_point(value: dict | str) -> Point:
    # macOS 的 MonoGame Vector2 转换器会把坐标编码为 "64, 18"。
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]{1,4}), *([0-9]{1,4})", value)
        if not match:
            raise ValueError
        return int(match[1]), int(match[2])
    x, y = value["X"], value["Y"]
    # 插件的 Player.Position 是 Point，作物的 position 是 Vector2，后者会带小数点。
    if not all(type(n) in (int, float) and 0 <= n < 10000 and n == int(n) for n in (x, y)):
        raise ValueError
    return int(x), int(y)


def parse_bag(items: list, size: int) -> tuple[Stack | None, ...]:
    if type(size) is not int or not 1 <= size <= len(items) <= 36:
        raise ValueError
    slots = []
    for item in items[:size]:
        if not item or item.get("Name") is None:
            if item and (item.get("ItemId") or item.get("Quantity")):
                raise ValueError
            slots.append(None)
            continue
        item_id, qty, quality = item["ItemId"], item["Quantity"], item["Quality"]
        if (not isinstance(item_id, str) or not item_id or type(qty) is not int or qty <= 0
                or type(quality) is not int or quality < 0):
            raise ValueError
        slots.append(Stack(item_id, qty, quality))
    return tuple(slots)


def _crop(raw: dict) -> Crop:
    # 成熟度、需水性和干湿来自三个不同的游戏接口，不能由阶段号推算。
    flags = ("ready_to_harvest", "needs_watering", "regrows", "can_store")
    if any(type(raw[k]) is not bool for k in flags) or type(raw["current_phase"]) is not int:
        raise ValueError
    seed = raw["id"]
    if seed not in PRODUCE or raw["harvest_item_id"] != PRODUCE[seed][0] or raw["harvest_method"] != PRODUCE[seed][2]:
        raise StopRun("作物与实验田的种子、产物或采收方式不符。")
    return Crop(seed, raw["harvest_item_id"], raw["current_phase"], raw["ready_to_harvest"],
                raw["needs_watering"], raw["harvest_method"], raw["regrows"], raw["can_store"])


def _land(raw: dict, crops: dict, dead: set) -> dict[str, LandTile]:
    # 用作物清单反向校验地表。缺项不能推断为空地，未知物件只能作为占用物。
    land = {}
    for item in raw["LandTiles"]:
        name, pos = item["id"], parse_point(item["position"])
        if name in land or PLOT.get(name) != pos:
            raise ValueError
        flags = ("tillable", "tilled", "watered", "plantable", "occupied")
        if any(type(item[k]) is not bool for k in flags):
            raise ValueError
        kind, obj, seed = item["obstacle"], item["obstacle_id"], item["seed_id"]
        if ((kind is None and obj is not None)
                or (kind == "unknown" and obj is not None and not isinstance(obj, str))
                or (kind not in (None, "unknown") and obj not in OBSTACLES[kind])):
            raise ValueError
        t = LandTile(name, pos, kind, obj, item["tillable"], item["tilled"], item["watered"],
                     item["plantable"], seed, item["occupied"])
        has_crop = pos in crops or pos in dead
        if (has_crop != (seed is not None) or seed is not None and seed not in PRODUCE
                or pos in crops and crops[pos] != (seed, t.watered)
                or has_crop and (not t.tilled or kind is not None)
                or t.occupied != (has_crop or kind is not None)
                or t.watered and not t.tilled or t.tillable and (t.tilled or t.occupied)
                or t.plantable and (not t.tilled or t.occupied)
                or kind in OBSTACLES and t.tilled):
            raise ValueError
        land[name] = t
    if land.keys() != PLOT.keys():
        raise ValueError
    return {n: land[n] for n in PLOT}


def inspect(raw: dict) -> Observation:
    """只接受实验插件和指定的单人实验档。"""
    if raw.get("WorldReady") is False:
        raise StopRun("请先载入 Agent Farming、Agent V4、Agent V5 或 Agent V6。")
    if raw.get("WorldReady") is not True or "SaveId" not in raw:
        raise StopRun("未收到存档标识。请通过 start-game.command 启动实验插件。")
    save_id = raw["SaveId"]
    if not isinstance(save_id, str) or save_id not in SAMPLE_PLAYERS:
        raise StopRun("不是指定的实验存档，已停止。")
    try:
        player, game = raw["Player"], raw["GameState"]
        if player["Name"] != SAMPLE_PLAYERS[save_id]:
            raise StopRun("实验存档 ID 和角色名不匹配。")
        if raw["Multiplayer"] is not False or player["Location"] != "Farm":
            raise StopRun("只允许在单人实验农场 Farm 内操作。")
        if raw["MenuOpen"] is not False or raw["CurrentMenuData"]["type"] != "No Menu":
            raise StopRun("检测到菜单、对话或事件，已停止。")
        if (game["Year"], game["Season"], game["DayOfMonth"]) != (1, "spring", 2):
            raise StopRun("实验限定第一年春季第 2 天，请载入原始样例。")
        if game["Weather"] != "Sunny" or not 600 <= game["Time"] < 2400:
            raise StopRun("样例天气或时间不适合本次实验。")
        current = player["CurrentInventory"]
        slot, item = current["Index"], current["CurrentItem"]
        inventory = tuple(i["Name"] if i is not None else None for i in player["Inventory"])
        facing, stamina = player["FacingDirection"], player["Stamina"]
        if not (
            type(raw["PlayerBusy"]) is bool and type(facing) is int and facing in range(4)
            and type(slot) is int and 0 <= slot < len(inventory) <= 36 and isinstance(item, str)
            and all(i is None or isinstance(i, str) for i in inventory)
            and type(stamina) in (int, float) and isfinite(stamina)
        ):
            raise ValueError
        # V1 没有水量字段。未知水量不能当作足够，也不能拒绝旧版的单株命令。
        v2 = raw.get("WateringV2", False)
        water_left = raw.get("WaterLeft")
        if type(v2) is not bool or (v2 and (type(water_left) is not int or water_left < -1)):
            raise ValueError
        v4 = raw.get("HarvestV4", False)
        if type(v4) is not bool or (save_id == MIXED_ID and not v4) or (v4 and not v2):
            raise StopRun("混合样例需要启用 V4 实验插件。")
        bag = parse_bag(player["Inventory"], raw["MaxItems"]) if v4 else ()
        if v4 and slot >= len(bag):
            raise ValueError
        crops, details, dead = {}, {}, set()
        for crop in raw["Crops"]:
            tile = parse_point(crop["position"])
            if type(crop["isDead"]) is not bool or type(crop["isWatered"]) is not bool or tile in crops or tile in dead:
                raise ValueError
            if crop["isDead"]:
                dead.add(tile)
                continue
            if not isinstance(crop["id"], str) or not crop["id"].strip():
                raise ValueError
            crops[tile] = (crop["id"], crop["isWatered"])
            if v4:
                details[tile] = _crop(crop)
        v5 = raw.get("ProductionV5", False)
        if type(v5) is not bool or v5 != (save_id in (PRODUCTION_ID, JOURNEY_ID)) or v5 and not v4:
            raise StopRun("生产能力与实验档不匹配，请核对 V5 或 V6 插件和实验档。")
        # 外出期间由行程观察校验。只有已完成切图、菜单已关闭的农场才能开始生产。
        v6 = save_id == JOURNEY_ID
        if raw.get("JourneyV6", False) is not v6:
            raise StopRun("跨地图能力与 Agent V6 实验档不匹配。")
        money = player["Money"] if v6 else None
        if v6 and (raw["Transit"] is not False or raw["PierreShop"] is not False
                   or type(money) is not int or money < 0):
            raise StopRun("跨地图行程尚未结束或金币信息异常。")
        load, drops = (raw["LoadId"], raw["DropsPending"]) if v5 else ("", False)
        if v5 and (not re.fullmatch("[a-f0-9]{32}", load) or type(drops) is not bool):
            raise ValueError
        return Observation(parse_point(player["Position"]), facing, inventory, slot, item,
                           stamina, raw["PlayerBusy"], crops, water_left if v2 else None, v2,
                           save_id, v4, details, frozenset(dead), bag, v5,
                           _land(raw, crops, dead) if v5 else {}, load, drops, money)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
        raise StopRun("插件观察字段缺失或格式异常，无法安全操作。") from exc
