"""V6 只在农场到皮埃尔杂货店的四张地图间行走，交易逐颗核实。"""

import re
import time
from collections import deque
from dataclasses import dataclass
from math import isfinite
from typing import Callable

from runtime.errors import StopRun
from watering.adapter import TRAVEL_EXITS, RequestTimeout, StarDojoAdapter
from watering.evaluator import JOURNEY_ID, SAMPLE_PLAYERS, Point, Stack, _bag, _point
from watering.recorder import Recorder

PRICES = {"472": 20, "477": 70}
OPEN, CLOSE = 900, 1700


def route(origin: str, target: str) -> list[str]:
    """返回含起点的最少切图路线。已经在目标地图时不发动作。"""
    if origin not in TRAVEL_EXITS or target not in TRAVEL_EXITS:
        raise StopRun("起点或终点不在本次实验路线中。")
    queue, seen = deque([[origin]]), {origin}
    while queue:
        path = queue.popleft()
        if path[-1] == target:
            return path
        for neighbor in TRAVEL_EXITS[path[-1]]:
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(path + [neighbor])
    raise StopRun(f"找不到从 {origin} 到 {target} 的路线。")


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


def _identity(raw: dict) -> str:
    # 切图动画中插件可能只返回少量字段，不把这些帧当作到达或交易成功的依据。
    load = raw.get("LoadId")
    if (raw.get("JourneyV6") is not True or raw.get("SaveId") != JOURNEY_ID
            or not isinstance(load, str) or not re.fullmatch("[a-f0-9]{32}", load)):
        raise StopRun("需要载入 Agent V6 并使用支持跨地图的实验插件。")
    return load


def inspect_world(raw: dict) -> World:
    """读取稳定的 V6 行程帧。非农场地图无需也不得借用农田数据。"""
    load = _identity(raw)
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
        bag = _bag(player["Inventory"], raw["MaxItems"])
        if any(s and s.item_id in PRICES and s.quantity > 999 for s in bag):
            raise ValueError
        return World(load, location, _point(player["Position"]), clock, money, bag, stamina, water,
                     shop, prices.copy())
    except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError) as exc:
        raise StopRun("行程观察缺失或格式异常。") from exc


def _same_session(before: World, after: World) -> None:
    if (before.load_id != after.load_id or after.time < before.time
            or before.water != after.water or before.stamina != after.stamina):
        raise StopRun("行程期间读档、时间、水量或体力发生异常变化。")


def _same_resources(before: World, after: World) -> None:
    _same_session(before, after)
    if before.money != after.money or before.bag != after.bag:
        raise StopRun("行程期间金币或背包发生异常变化。")


def _check_purchase(before: World, after: World, seed: str, price: int) -> None:
    _same_session(before, after)
    if (not after.shop or after.position != before.position or after.money != before.money - price
            or len(before.bag) != len(after.bag) or before.seeds[seed] + 1 != after.seeds[seed]):
        raise StopRun("未核实单颗交易的金币和种子变化，禁止重购。")
    # 购买一颗只能使一个普通品质的目标堆叠增加一颗，任何额外物品变化都要停止。
    for old, new in zip(before.bag, after.bag):
        if old == new:
            continue
        if (old and (old.item_id != seed or old.quality != 0)
                or new != Stack(seed, old.quantity + 1 if old else 1, 0)):
            raise StopRun("交易时背包其他物品发生变化，禁止重购。")


class Travel:
    """一个实例只负责同一局中的一趟行程，业务层在各次成交前后保存进度。"""

    def __init__(self, adapter: StarDojoAdapter, log: Recorder, initial: dict | None = None):
        self.adapter, self.log = adapter, log
        self.last = inspect_world(initial) if initial is not None else None
        self.step = 0

    def _report(self, kind: str, message: str, **details) -> None:
        self.log.record(kind, message=message, **details)
        print(message, flush=True)

    def _current(self) -> tuple[dict, World]:
        raw = self.adapter.observe()
        now = inspect_world(raw)
        if self.last:
            _same_resources(self.last, now)
            if (self.last.location, self.last.position, self.last.shop) != (now.location, now.position, now.shop):
                raise StopRun("操作前角色位置或菜单已变化。")
        self.last = now
        return raw, now

    def _send(self, name: str, *args) -> None:
        self.step += 1
        self.log.record("action", step=self.step, name=name, args=args)
        try:
            getattr(self.adapter, name)(*args)
        except RequestTimeout:
            self.log.record("timeout", name=name, step=self.step)
            raise
        self.log.record("ack", step=self.step, name=name, result=None)

    def _arrival(self, before: World) -> tuple[dict, World]:
        # 只读轮询，不把收到 ACK 当作到达。切图期间可能还没有玩家、背包或截图。
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            time.sleep(1)
            raw = self.adapter.observe()
            if _identity(raw) != before.load_id:
                raise StopRun("移动途中读档已变化。")
            if raw.get("Transit") is True:
                continue
            now = inspect_world(raw)
            _same_resources(before, now)
            self.last = now
            return raw, now
        raise StopRun("等待导航完成超过 60 秒，请检查游戏现场。")

    def _wait(self, before: World) -> tuple[dict, World]:
        self._report("navigation", f"[等待] 当前 {before.time//100:02}:{before.time%100:02}，等待 09:00 营业。")
        deadline = time.monotonic() + 210
        current = before
        while time.monotonic() < deadline:
            # 每次仅请求游戏自然推进五秒。中断后无需额外动作，插件自动恢复失焦暂停。
            self.log.record("waiting_open", clock=current.time, opens=OPEN,
                            message=f"[等候] {current.time//100:02}:{current.time%100:02} · 09:00 营业")
            self.log.check_stop()
            self._send("wait_open")
            time.sleep(3)
            raw, current = self._current()
            if current.time >= OPEN:
                self.log.snapshot(raw, phase="shop_ready", step=self.step)
                return raw, current
        raise StopRun("等待商店营业超时，请检查游戏时间是否在正常推进。")

    def _navigate(self, destination: str, *, counter: bool = False,
                  on_depart: Callable[[str, str], None] | None = None) -> dict:
        name = "shop_open" if counter else "travel"
        for attempt in range(3):
            raw, before = self._current()
            if before.shop or (counter and before.location != "SeedShop"):
                raise StopRun("请检查当前地图与菜单，无法继续前往目的地。")
            if destination == "SeedShop":
                if before.location == "Town" and before.time < OPEN:
                    raw, before = self._wait(before)
                if not OPEN <= before.time < CLOSE:
                    raise StopRun("当前不在皮埃尔营业时间内，不进入商店或跨天等待。")
            args = () if counter else (before.location, destination)
            self.log.snapshot(raw, phase="before_" + name, step=self.step + 1)
            self.log.check_stop()
            if not counter and not attempt and on_depart:
                # 等开门时尚未发出切图请求。发包前先记录本段，断连后只核实这条边的终点。
                on_depart(before.location, destination)
            self._send(name, *args)
            raw, after = self._arrival(before)
            self.log.snapshot(raw, phase="after_" + name, step=self.step)
            error = raw.get("NavigationError")
            if error == "unreachable" and after.location == before.location and not after.shop:
                if attempt < 2:
                    self._report("navigation", "[导航] 当前道路受阻，等待后重新寻路。")
                    time.sleep(1)
                continue
            if error != "" or after.location != destination or after.shop != counter:
                raise StopRun(f"导航未到达预期位置，当前位于 {after.location} {after.position}。")
            if counter:
                self._report("shop", "[商店] 已打开皮埃尔杂货店，取得实际报价。", prices=after.prices)
            else:
                self._report("navigation", f"[导航] {before.location} → {after.location} {after.position}",
                             origin=before.location, destination=after.location, position=after.position)
            return raw
        raise StopRun("连续三次寻路均不可达，保留已确认的行程进度。")

    def go(self, destination: str, on_arrive: Callable[[dict], None] | None = None,
           on_depart: Callable[[str, str], None] | None = None) -> dict:
        raw, start = self._current()
        path = route(start.location, destination)
        if len(path) > 1 and destination == "SeedShop" and start.time >= CLOSE:
            raise StopRun("已过商店营业时间，今天不再出发。")
        for target in path[1:]:
            raw = self._navigate(target, on_depart=on_depart)
            if on_arrive:
                on_arrive(raw)
        return raw

    def open_shop(self) -> dict:
        raw, now = self._current()
        return raw if now.shop else self._navigate("SeedShop", counter=True)

    def buy_one(self, seed: str, price: int, *,
                before_send: Callable[[dict], None] | None = None) -> dict:
        raw, before = self._current()
        if (not before.shop or not OPEN <= before.time < CLOSE or type(price) is not int
                or before.prices.get(seed) != price or before.money < price or not before.capacity(seed)):
            raise StopRun("购买前商店、营业时间、报价、余额或背包容量不符合计划。")
        self.log.snapshot(raw, phase="before_buy_seed", step=self.step + 1)
        # 读帧与记录截图期间仍可停止。只有确定将发出交易时才落待确认记录。
        self.log.check_stop()
        if before_send:
            before_send(raw)
        self._send("buy_seed", seed, price)
        raw = self.adapter.observe()
        after = inspect_world(raw)
        self.log.snapshot(raw, phase="after_buy_seed", step=self.step)
        _check_purchase(before, after, seed, price)
        self.last = after
        self._report("shop", f"[购买] 金币 {before.money} → {after.money} · "
                     f"种子 {before.seeds[seed]} → {after.seeds[seed]}", seed=seed, price=price)
        return raw

    def close_shop(self) -> dict:
        raw, before = self._current()
        if not before.shop:
            return raw
        self.log.snapshot(raw, phase="before_shop_close", step=self.step + 1)
        self.log.check_stop()
        self._send("shop_close")
        raw = self.adapter.observe()
        # 关闭界面有时会比角色恢复移动早一帧，期间不再发任何操作。
        for _ in range(4):
            if _identity(raw) != before.load_id or raw.get("MenuOpen") is not False or not raw.get("PlayerBusy"):
                break
            time.sleep(.15)
            raw = self.adapter.observe()
        after = inspect_world(raw)
        self.log.snapshot(raw, phase="after_shop_close", step=self.step)
        _same_resources(before, after)
        if after.shop or after.location != before.location or after.position != before.position:
            raise StopRun("关闭商店菜单后的角色或菜单状态异常。")
        self.last = after
        self._report("shop", "[商店] 已关闭购物菜单。")
        return raw
