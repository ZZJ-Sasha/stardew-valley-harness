"""解析行程、采购数量、支出约束与种植目标。"""

import re
from dataclasses import dataclass

from agent.tasks.parsing import parse_number
from agent.tasks.production import ProductionTask, parse_production
from game.constants import SEEDS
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
