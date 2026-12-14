"""执行相邻地图行程、等待营业和前往柜台，每段确认后才继续。"""

import time
from typing import Callable

from agent.planning.map_routes import route
from agent.skills import shopping
from agent.skills.base import TravelContext, check_resources
from game.world import CLOSE, OPEN, World, check_identity, inspect_world
from runtime.errors import StopRun


class Travel(TravelContext):
    """检查每次切图和到店结果，采购时沿用本次行程的状态和日志。"""

    def _arrival(self, before: World) -> tuple[dict, World]:
        # 只读轮询，不把收到 ACK 当作到达。切图期间可能还没有玩家、背包或截图。
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            time.sleep(1)
            raw = self.adapter.observe()
            if check_identity(raw) != before.load_id:
                raise StopRun("移动途中读档已变化。")
            if raw.get("Transit") is True:
                continue
            now = inspect_world(raw)
            check_resources(before, now)
            self.last = now
            return raw, now
        raise StopRun("等待导航完成超过 60 秒，请检查游戏现场。")

    def _wait(self, before: World) -> tuple[dict, World]:
        self.report("navigation", f"[等待] 当前 {before.time//100:02}:{before.time%100:02}，等待 09:00 营业。")
        deadline = time.monotonic() + 210
        current = before
        while time.monotonic() < deadline:
            # 每次仅请求游戏自然推进五秒。中断后无需额外动作，插件自动恢复失焦暂停。
            self.log.record("waiting_open", clock=current.time, opens=OPEN,
                            message=f"[等候] {current.time//100:02}:{current.time%100:02} · 09:00 营业")
            self.log.check_stop()
            self.send("wait_open")
            time.sleep(3)
            raw, current = self.current()
            if current.time >= OPEN:
                self.log.snapshot(raw, phase="shop_ready", step=self.step)
                return raw, current
        raise StopRun("等待商店营业超时，请检查游戏时间是否在正常推进。")

    def _navigate(self, destination: str, *, counter: bool = False,
                  on_depart: Callable[[str, str], None] | None = None) -> dict:
        name = "shop_open" if counter else "travel"
        for attempt in range(3):
            raw, before = self.current()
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
            self.send(name, *args)
            raw, after = self._arrival(before)
            self.log.snapshot(raw, phase="after_" + name, step=self.step)
            error = raw.get("NavigationError")
            if error == "unreachable" and after.location == before.location and not after.shop:
                if attempt < 2:
                    self.report("navigation", "[导航] 当前道路受阻，等待后重新寻路。")
                    time.sleep(1)
                continue
            if error != "" or after.location != destination or after.shop != counter:
                raise StopRun(f"导航未到达预期位置，当前位于 {after.location} {after.position}。")
            if counter:
                self.report("shop", "[商店] 已打开皮埃尔杂货店，取得实际报价。", prices=after.prices)
            else:
                self.report("navigation", f"[导航] {before.location} → {after.location} {after.position}",
                            origin=before.location, destination=after.location, position=after.position)
            return raw
        raise StopRun("连续三次寻路均不可达，保留已确认的行程进度。")

    def go(self, destination: str, on_arrive: Callable[[dict], None] | None = None,
           on_depart: Callable[[str, str], None] | None = None) -> dict:
        raw, start = self.current()
        path = route(start.location, destination)
        if len(path) > 1 and destination == "SeedShop" and start.time >= CLOSE:
            raise StopRun("已过商店营业时间，今天不再出发。")
        for target in path[1:]:
            raw = self._navigate(target, on_depart=on_depart)
            if on_arrive:
                on_arrive(raw)
        return raw

    def open_shop(self) -> dict:
        raw, now = self.current()
        return raw if now.shop else self._navigate("SeedShop", counter=True)

    def buy_one(self, seed: str, price: int, *,
                before_send: Callable[[dict], None] | None = None) -> dict:
        return shopping.buy_one(self, seed, price, before_send=before_send)

    def close_shop(self) -> dict:
        return shopping.close_shop(self)
