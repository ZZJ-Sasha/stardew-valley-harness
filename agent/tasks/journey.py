"""解析 V6 中文任务，按可完成地块计算采购上限。"""

import re
from dataclasses import dataclass

from agent.tasks.parsing import parse_number
from agent.tasks.production import ProductionTask, max_batch, parse_production
from game.constants import SEEDS
from game.farm import Farm
from game.world import CLOSE, World
from runtime.errors import StopRun

_SHOP = r"(?:皮埃尔(?:的)?(?:杂货店|商店)?|杂货店|商店)"
_NUMBER = r"[零一二两三四五六七八九十百0-9]+"
_BUY = re.compile(
    rf"(?:(?:去|到|前往){_SHOP}[、，,]?)?(再)?(?:购买|买|采购)({_NUMBER})(?:颗|个|包|袋|粒)"
    r"(防风草|羽衣甘蓝)(?:种子)?(?:[，,、]?(?:然后|并)?(?:回来|回到?农场|返回农场)(.*))?"
)
_BUDGET = rf"(?:最多花|最多用|至多花|预算(?:为)?|不超过)({_NUMBER})(?:金币?|[gG])"
_NO_BUY = r"(?:不要|不|禁止)(?:购买|买|采购)(?:种子)?|只用(?:现有)?(?:库存|背包里的种子)"
_REPORT = r"检查|查看|看看|查询|盘点|还有多少|哪些|有没有|是否|[?？]"


@dataclass(frozen=True)
class JourneyTask:
    mode: str
    seed: str | None = None
    buy: int | None = None  # 显式购买数量；None 表示普通种植按缺口采购
    cap: int | None = None
    production: ProductionTask | None = None
    extra: bool = False


def handles(text: str) -> bool:
    """只做 CLI 分流。旧版采收和浇水指令仍走原入口。"""
    s = "".join(text.split())
    return bool(re.search(r"种|播|清理|锄|开垦|整地|翻地|杂物|土地|地块|买|采购|商店|皮埃尔|杂货店|"
                          r"回(?:到|去)?农场|地图|金币|背包|库存|行程", s)
                or re.fullmatch(r"继续(?:导航|生产)?[。！!]?", s)
                or re.fullmatch(r"(?:帮我|请)?(?:检查|查看|看看|盘点)(?:一下)?(?:当前)?农场(?:状态)?[。！!]?", s))


def _amount(value: str) -> int:
    match = re.fullmatch(r"([一二两三四五六七八九])百(?:零?(.+))?", value)
    if match:
        return parse_number(match[1]) * 100 + parse_number(match[2] or "零")
    return parse_number(value)


def parse_journey(text: str) -> JourneyTask:
    if not text.strip() or not text.isprintable() or len(text) > 200 or "sk-" in text.lower():
        raise StopRun("请使用不含密钥的单行任务，最多 200 字。")
    s = re.sub(r"^(?:请)?(?:帮我)?", "", "".join(text.split()).rstrip("。！!"))
    if re.search(_REPORT, s):
        return JourneyTask("survey")
    if re.fullmatch(r"继续(?:导航|采购|购买|行程|生产|种植|未完成的种植|播种|清理|整地|锄地)?", s):
        return JourneyTask("resume")
    if re.fullmatch(rf"(?:去|前往|到|走到){_SHOP}", s):
        return JourneyTask("outbound")
    if re.fullmatch(r"(?:回|回到|返回|回去)农场", s):
        return JourneyTask("returning")

    # 金币上限与数量分开提取，不允许把未知限制、否定词默默丢弃。
    caps = re.findall(_BUDGET, s)
    no_buy = re.findall(_NO_BUY, s)
    if len(caps) + len(no_buy) > 1:
        raise StopRun("请只指定一个金币上限或不买种子。")
    cap = _amount(caps[0]) if caps else 0 if no_buy else None
    s = re.sub(rf"{_BUDGET}|{_NO_BUY}", "", s).strip("，,、")
    additional = re.fullmatch(rf"再(?:购买|买|采购)({_NUMBER})(?:颗|个|包|袋|粒)(?:种子)?", s)
    if additional and not no_buy and (count := parse_number(additional[1])):
        return JourneyTask("buy", buy=count, cap=cap, extra=True)
    match = _BUY.fullmatch(s)
    if match:
        extra, number, crop, grow = match.groups()
        count = parse_number(number)
        if not count or no_buy:
            raise StopRun("请明确要新增购买的种子数量。")
        seed = SEEDS[crop]
        if grow is None:
            return JourneyTask("buy", seed, count, cap, extra=bool(extra))
        if not grow:
            return JourneyTask("buy_return", seed, count, cap, extra=bool(extra))
        if grow in ("种", "种植", "种上", "种下", "全部种上"):
            grow = f"种{count}格"
        grow = grow.replace("种满", "种上")
        if not re.search(r"防风草|羽衣甘蓝", grow):
            grow += crop
        production = parse_production(grow)
        if not production or production.mode != "grow" or production.seed != seed:
            raise StopRun("买种和返场种植必须指定同一种作物。")
        return JourneyTask("produce", seed, count, cap, production, bool(extra))

    if re.search(r"买|采购|商店|杂货店|皮埃尔", s):
        raise StopRun("请明确要购买的数量与品种，例如“买五颗防风草种子，回来种植”。")
    production = parse_production(s)
    if not production or production.mode not in ("grow", "plant", "clear", "till"):
        raise StopRun("请指定去商店、回农场、买种或农业生产任务。")
    # “只播种”、整地和清理均不触发采购。
    return JourneyTask("produce", production.seed, cap=cap if production.mode == "grow" else 0,
                       production=production, extra=production.extra)


@dataclass(frozen=True)
class Budget:
    expected: int
    feasible: int
    purchase: int
    price: int
    limit: int
    reason: str


def budget(task: JourneyTask, world: World, farm: Farm | None) -> Budget:
    """先核算最大全批可完成数量，再给模型选地；不会虚增真实背包。"""
    seed = task.seed
    price = world.prices.get(seed, 0)
    limit = min(world.money, task.cap) if task.cap is not None else world.money
    capacity = world.capacity(seed) if seed else 0
    buyable = min(capacity, limit // price) if price > 0 and world.time < CLOSE else 0
    if task.buy is not None:
        buyable = min(buyable, task.buy)
    constraints = []
    need_more = False
    if task.production:
        if farm is None:
            raise StopRun("需要农场现场才能计算种植预算。")
        jobs = task.production.jobs(farm)
        expected = task.production.quantity or len(jobs)
        count = max_batch(farm.state, jobs, seed, expected, incoming=buyable)
        if len(jobs) < expected:
            constraints.append(f"可用土地仅 {len(jobs)} 格")
        if count < min(len(jobs), expected):
            with_seeds = max_batch(farm.state, jobs, seed, expected, incoming=expected)
            if count < with_seeds:
                need_more = True
                constraints.append("种子不足")
            if with_seeds < min(len(jobs), expected):
                constraints.append("工具、水量或体力不足")
        # “买五颗”要求新增五颗，“种五格”只补库存缺口。两者都遵守预算。
        shortage = max(0, count - world.seeds[seed]) if seed else 0
        purchase = buyable if task.buy is not None else shortage
        if not count:
            purchase = 0
    else:
        expected = task.buy or 0
        count = purchase = buyable
    if seed and (need_more or task.buy and purchase < task.buy):
        if task.cap == 0:
            constraints.append("禁止购买")
        elif world.time >= CLOSE:
            constraints.append("已过营业时间")
        elif not price:
            constraints.append("无可核实报价")
        elif purchase >= capacity:
            constraints.append("背包容量不足")
        elif purchase >= limit // price:
            constraints.append("金币或预算不足")
    return Budget(expected, count, purchase, price, limit, "，".join(constraints))
