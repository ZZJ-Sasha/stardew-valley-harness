"""真实游戏观察的读取、实验档检查和独立判分。"""

import re
from dataclasses import dataclass
from math import isfinite

Point = tuple[int, int]
WATERING_CAN = "Watering Can"
SAMPLE_ID = "396780002"
SAMPLE_PLAYER = "Agent Farming"


class StopRun(Exception):
    """本轮必须停止，不得继续发动作。"""


@dataclass(frozen=True)
class Goal:
    tile: Point = (64, 18)
    seed: str = "472"

    def approaches(self) -> dict[Point, int]:
        """站位对应面向作物需要的方向。上、右、下、左分别为 0、1、2、3。"""
        x, y = self.tile
        return {(x, y - 1): 2, (x + 1, y): 3, (x, y + 1): 0, (x - 1, y): 1}


@dataclass(frozen=True)
class Observation:
    position: Point
    facing: int
    inventory: tuple[str | None, ...]
    slot: int
    item: str
    stamina: float
    busy: bool
    crops: dict[Point, tuple[str, bool]]  # 坐标 -> (种子 ID，土壤是否已浇水)
    water_left: int | None = None
    v2: bool = False

    def can_slot(self) -> int:
        try:
            return self.inventory.index(WATERING_CAN)
        except ValueError:
            raise StopRun("背包中没有水壶。") from None

    def watered(self, goal: Goal) -> bool:
        if goal.tile not in self.crops or self.crops[goal.tile][0] != goal.seed:
            raise StopRun(f"目标 {goal.tile} 没有预期的存活作物。")
        return self.crops[goal.tile][1]


def _point(value: dict | str) -> Point:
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


def inspect(raw: dict) -> Observation:
    """只接受本地构建的插件和官方样例，未知状态一律停止。"""
    if raw.get("WorldReady") is False:
        raise StopRun("游戏还未进入农场。请载入 Agent Farming。")
    if raw.get("WorldReady") is not True or "SaveId" not in raw:
        raise StopRun("未收到存档标识。请通过 start-game.command 启动实验插件。")
    if raw["SaveId"] != SAMPLE_ID:
        raise StopRun("不是指定的 Agent Farming 实验存档，已停止。")
    try:
        player, game = raw["Player"], raw["GameState"]
        if player["Name"] != SAMPLE_PLAYER:
            raise StopRun("不是指定的 Agent Farming 实验存档，已停止。")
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
        crops = {}
        for crop in raw["Crops"]:
            tile = _point(crop["position"])
            if type(crop["isDead"]) is not bool or type(crop["isWatered"]) is not bool or tile in crops:
                raise ValueError
            if not crop["isDead"]:
                if not isinstance(crop["id"], str) or not crop["id"].strip():
                    raise ValueError
                crops[tile] = (crop["id"], crop["isWatered"])
        return Observation(_point(player["Position"]), facing, inventory, slot, item,
                           stamina, raw["PlayerBusy"], crops, water_left if v2 else None, v2)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
        raise StopRun("插件观察字段缺失或格式异常，无法安全操作。") from exc


def evaluate(goal: Goal, before: Observation, after: Observation) -> bool:
    """只认目标格的干湿变化，同时排除误浇其他作物。"""
    if before.watered(goal):
        raise StopRun("动作前作物已经浇过水。")
    wet = after.watered(goal)
    expected = {**before.crops, goal.tile: (goal.seed, wet)}
    if after.crops != expected:
        raise StopRun("其他作物状态发生变化，不能确认只浇了一株。")
    return wet and not after.busy
