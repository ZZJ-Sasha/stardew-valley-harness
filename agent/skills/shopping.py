"""在已核实的柜台交易。每颗种子都要验证扣款和入包。"""

import time
from typing import Callable

from agent.skills.base import TravelContext, check_resources, check_session
from game.models import Stack
from game.world import CLOSE, OPEN, World, check_identity, inspect_world
from runtime.errors import StopRun


def _check_purchase(before: World, after: World, seed: str, price: int) -> None:
    check_session(before, after)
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


def buy_one(travel: TravelContext, seed: str, price: int, *,
            before_send: Callable[[dict], None] | None = None) -> dict:
    raw, before = travel.current()
    if (not before.shop or not OPEN <= before.time < CLOSE or type(price) is not int
            or before.prices.get(seed) != price or before.money < price or not before.capacity(seed)):
        raise StopRun("购买前商店、营业时间、报价、余额或背包容量不符合计划。")
    travel.log.snapshot(raw, phase="before_buy_seed", step=travel.step + 1)
    # 读帧与记录截图期间仍可停止。只有确定将发出交易时才落待确认记录。
    travel.log.check_stop()
    if before_send:
        before_send(raw)
    travel.send("buy_seed", seed, price)
    raw = travel.adapter.observe()
    after = inspect_world(raw)
    travel.log.snapshot(raw, phase="after_buy_seed", step=travel.step)
    _check_purchase(before, after, seed, price)
    travel.last = after
    travel.report("shop", f"[购买] 金币 {before.money} → {after.money} · "
                  f"种子 {before.seeds[seed]} → {after.seeds[seed]}", seed=seed, price=price)
    return raw


def close_shop(travel: TravelContext) -> dict:
    raw, before = travel.current()
    if not before.shop:
        return raw
    travel.log.snapshot(raw, phase="before_shop_close", step=travel.step + 1)
    travel.log.check_stop()
    travel.send("shop_close")
    raw = travel.adapter.observe()
    # 关闭界面有时会比角色恢复移动早一帧，期间不再发任何操作。
    for _ in range(4):
        if check_identity(raw) != before.load_id or raw.get("MenuOpen") is not False or not raw.get("PlayerBusy"):
            break
        time.sleep(.15)
        raw = travel.adapter.observe()
    after = inspect_world(raw)
    travel.log.snapshot(raw, phase="after_shop_close", step=travel.step)
    check_resources(before, after)
    if after.shop or after.location != before.location or after.position != before.position:
        raise StopRun("关闭商店菜单后的角色或菜单状态异常。")
    travel.last = after
    travel.report("shop", "[商店] 已关闭购物菜单。")
    return raw
