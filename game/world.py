"""跨地图状态读取。在稳定帧中核对资金、菜单与背包。"""

import re
from dataclasses import dataclass
from math import isfinite

from game.constants import JOURNEY_ID, KALE_SEED, PARSNIP_SEED, SAMPLE_PLAYERS, TRAVEL_EXITS
from game.models import Point, Stack
from game.observation import parse_bag, parse_point
from runtime.errors import StopRun

PRICES = {PARSNIP_SEED: 20, KALE_SEED: 70}
OPEN, CLOSE = 900, 1700


@dataclass(frozen=True)
class World:
    load_id: str
    location: str
    position: Point
    time: int
    money: int
    bag: tuple[Stack | None, ...]
    stamina: float
    water: int
    shop: bool
    prices: dict[str, int]

    @property
    def seeds(self) -> dict[str, int]:
        return {seed: sum(s.quantity for s in self.bag if s and s.item_id == seed) for seed in PRICES}

    def capacity(self, seed: str) -> int:
        """只计算普通品质同种种子可叠加的余量和真实空槽。"""
        if seed not in PRICES:
            raise StopRun("不支持该种子。")
        return sum(999 if s is None else 999 - s.quantity for s in self.bag
                   if s is None or s.item_id == seed and s.quality == 0)


def check_identity(raw: dict) -> str:
    # 切图动画中插件可能只返回少量字段，不把这些帧当作到达或交易成功的依据。
    load = raw.get("LoadId")
    if (raw.get("JourneyV6") is not True or raw.get("SaveId") != JOURNEY_ID
            or not isinstance(load, str) or not re.fullmatch("[a-f0-9]{32}", load)):
        raise StopRun("需要载入 Agent V6 并使用支持跨地图的实验插件。")
    return load


def inspect_world(raw: dict) -> World:
    """读取稳定的 V6 行程帧。非农场地图无需也不得借用农田数据。"""
    load = check_identity(raw)
    try:
        player, game = raw["Player"], raw["GameState"]
        location, shop = player["Location"], raw["PierreShop"]
        if (raw["WorldReady"] is not True or raw["Multiplayer"] is not False
                or player["Name"] != SAMPLE_PLAYERS[JOURNEY_ID] or location not in TRAVEL_EXITS
                or raw.get("ProductionV5") is not True):
            raise StopRun("当前角色或地图不属于 V6 单人实验路线。")
        if (raw["Transit"] is not False or type(raw["PlayerBusy"]) is not bool
                or not shop and raw["PlayerBusy"]):
            raise StopRun("角色忙碌或地图切换尚未完成。")
        if (type(shop) is not bool or raw["MenuOpen"] is not shop or shop and location != "SeedShop"
                or not shop and raw["CurrentMenuData"]["type"] != "No Menu"):
            raise StopRun("检测到不属于本次行程的菜单、对话或剧情。")
        prices = raw["SeedPrices"] if shop else PRICES
        if (not isinstance(prices, dict) or prices.keys() != PRICES.keys()
                or any(type(price) is not int or price < 1 for price in prices.values())):
            raise StopRun("未取得两种实验种子的有效商店报价。")
        clock, money = game["Time"], player["Money"]
        if ((game["Year"], game["Season"], game["DayOfMonth"], game["Weather"]) != (1, "spring", 2, "Sunny")
                or type(clock) is not int or not 600 <= clock < 2400 or clock % 100 >= 60):
            raise StopRun("实验限定第一年春季第 2 天，天气晴朗，禁止跨天。")
        stamina, water = player["Stamina"], raw["WaterLeft"]
        if (type(money) is not int or money < 0 or type(water) is not int or water < -1
                or type(stamina) not in (float, int) or not isfinite(stamina)):
            raise ValueError
        bag = parse_bag(player["Inventory"], raw["MaxItems"])
        if any(s and s.item_id in PRICES and s.quantity > 999 for s in bag):
            raise ValueError
        return World(load, location, parse_point(player["Position"]), clock, money, bag, stamina, water,
                     shop, prices.copy())
    except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError) as exc:
        raise StopRun("行程观察缺失或格式异常。") from exc
