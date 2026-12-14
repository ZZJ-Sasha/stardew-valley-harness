"""相邻站位的单格技能。工具、目标和动作名只由本地技能提供。"""

import time
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import replace

from watering.adapter import RequestTimeout
from watering.evaluator import Goal, LandTile, Observation, OBSTACLES, PRODUCTION_ID, StopRun
from watering.harness import Harness
from watering.policy import Unreachable, nearby_approaches


class Unavailable(StopRun):
    """动作尚未发出且确定缺少条件，允许处理下一个目标。"""


class AdjacentSkill(ABC):
    """采收与生产共用站位、选物、朝向和回读逻辑。"""

    @abstractmethod
    def can_execute(self, state: Observation, goal: Goal) -> str | None: ...

    @abstractmethod
    def slot(self, state: Observation, goal: Goal) -> int | None: ...

    @abstractmethod
    def command(self, state: Observation, goal: Goal) -> tuple[str, tuple]: ...

    @abstractmethod
    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None: ...

    def execute(self, harness: Harness, state: Observation, goal: Goal) -> Observation:
        step = 0
        current = harness.observe(step, "before_skill")
        if current != state:
            raise StopRun("技能执行前游戏状态已变化。")

        def send(name: str, *args):
            nonlocal step
            step += 1
            harness.recorder.record("action", step=step, name=name, args=args)
            try:
                result = getattr(harness.adapter, name)(*args)
            except RequestTimeout:
                harness.recorder.record("timeout", step=step, name=name)
                raise
            harness.recorder.record("ack", step=step, result=result)
            return result

        def read_back() -> Observation:
            observed = harness.observe(step, "skill_position")
            # 准备期间只有站位、朝向和选中槽位可以变化。
            expected = replace(state, position=observed.position, facing=observed.facing,
                               slot=observed.slot, item=observed.item)
            if observed != expected:
                raise StopRun("移动或切换工具时农场状态已变化。")
            return observed

        approaches = goal.approaches()
        if current.position not in approaches:
            for tile in nearby_approaches(goal, current.position):
                moved = send("move", *tile)
                current = read_back()
                if current.position == tile:
                    break
                if moved or current.position != state.position:
                    raise StopRun("未能核实技能站位。")
            else:
                raise Unreachable("四个相邻站位均不可达。")

        stand = current.position
        index = self.slot(current, goal)
        if index is not None and current.slot != index:
            send("choose_item", index)
            current = read_back()
        if current.facing != approaches[stand]:
            send("turn", approaches[stand])
            current = read_back()
        fresh = read_back()
        if fresh != current or fresh.position != stand or fresh.facing != approaches[stand]:
            raise StopRun("技能执行前站位或朝向已变化。")
        if index is not None and (fresh.slot != index or fresh.item != fresh.inventory[index]):
            raise StopRun("未能核实选中槽位或工具。")
        reason = self.can_execute(fresh, goal)
        if reason:
            raise Unavailable(reason)

        name, args = self.command(fresh, goal)
        send(name, *args)
        # 原生工具动作和拾取可能跨帧。只回读，不重发。清理物品要等连续两帧稳定。
        deadline = time.monotonic() + 7
        previous = None
        for _ in range(28):
            time.sleep(.2)
            after = harness.observe(step, "after_" + name)
            if after.position != stand:
                raise StopRun("技能执行后角色意外移动。")
            if self.verify(state, after, goal) is not None:
                if name != "clear_tile" or previous == after:
                    return after
            previous = after
            if time.monotonic() >= deadline:
                break
        raise StopRun(f"未能确认 {name} 的完整结果，已停止，未重复发送。")


def land_at(state: Observation, goal: Goal) -> LandTile:
    if state.v5 and state.save_id == PRODUCTION_ID and state.load_id:
        for tile in state.land.values():
            if tile.position == goal.tile:
                return tile
    raise StopRun("目标不在 V5 生产实验田内。")


def check_surroundings(before: Observation, after: Observation, goal: Goal) -> LandTile:
    old, new = land_at(before, goal), land_at(after, goal)
    if (after.load_id != before.load_id or after.dead != before.dead or after.water_left != before.water_left
            or new.id != old.id or after.land != {**before.land, old.id: new}):
        raise StopRun("生产期间存档、水量或非目标地块发生异常变化。")
    for prev, now in ((before.crops, after.crops), (before.details, after.details)):
        if prev != {key: value for key, value in now.items() if key != goal.tile}:
            raise StopRun("生产期间非目标作物发生异常变化。")
    return new


def _contents(state: Observation) -> Counter:
    counts = Counter()
    for stack in state.bag:
        if stack:
            counts[stack.item_id, stack.quality] += stack.quantity
    return counts


TOOLS = {"weeds": "Scythe", "twig": "Axe", "stone": "Pickaxe"}


class ClearSkill(AdjacentSkill):
    def __init__(self, obstacle: str):
        self.obstacle = obstacle
        self.tool = TOOLS[obstacle]

    def slot(self, state, goal):
        if self.tool == "Scythe":
            return state.scythe_slot()
        return next((i for i, stack in enumerate(state.bag)
                     if stack and stack.item_id == self.tool and state.inventory[i] == self.tool), None)

    def can_execute(self, state, goal):
        tile = land_at(state, goal)
        if (tile.obstacle != self.obstacle or tile.obstacle_id not in OBSTACLES[self.obstacle]
                or tile.seed_id or tile.tilled or goal.tile in state.dead or goal.tile in state.crops):
            raise StopRun("目标不是相应的可清理杂物。")
        if self.slot(state, goal) is None:
            return f"缺少 {self.tool}"
        if state.stamina < (1 if self.obstacle == "weeds" else 3):
            return "体力不足"
        return None

    def command(self, state, goal):
        return "clear_tile", (*goal.tile, land_at(state, goal).obstacle_id)

    def verify(self, before, after, goal):
        new = check_surroundings(before, after, goal)
        prior, current = _contents(before), _contents(after)
        if prior - current or before.seeds() != after.seeds() or before.products() != after.products():
            raise StopRun("清理期间背包物品异常变化。")
        if new == land_at(before, goal) or after.busy or after.drops_pending:
            return None
        if (new.obstacle or new.occupied or not new.tillable or new.tilled or new.seed_id
                or goal.tile in after.crops or goal.tile in after.details):
            raise StopRun("清理后目标未形成可锄裸地。")
        gained = Counter()
        for (item, _), amount in (current - prior).items():
            gained[item] += amount
        return dict(gained)
