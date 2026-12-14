"""相邻站位的单格技能。工具、目标和动作名只由本地技能提供。"""

import time
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import replace

from game.adapter import RequestTimeout
from game.constants import JOURNEY_ID, OBSTACLES, PRODUCE, PRODUCTION_ID
from game.geometry import nearby_approaches
from game.models import Goal, LandTile, Observation
from runtime.errors import StopRun, Unreachable
from watering.harness import Harness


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
                options = {"v5": True} if state.v5 and name in ("harvest_crop", "harvest_with_scythe") else {}
                result = getattr(harness.adapter, name)(*args, **options)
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
            if current.slot != index or current.position != stand:
                raise StopRun("选择工具失败或站位已变化。")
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
            if self.verify(state, after, goal) is not None and not after.drops_pending:
                if name != "clear_tile" or previous == after:
                    return after
            previous = after
            if time.monotonic() >= deadline:
                break
        raise StopRun(f"未能确认 {name} 的完整结果，已停止，未重复发送。")


def land_at(state: Observation, goal: Goal) -> LandTile:
    if state.v5 and state.save_id in (PRODUCTION_ID, JOURNEY_ID) and state.load_id:
        for tile in state.land.values():
            if tile.position == goal.tile:
                return tile
    raise StopRun("目标不在生产实验田内。")


def check_surroundings(before: Observation, after: Observation, goal: Goal) -> LandTile:
    old, new = land_at(before, goal), land_at(after, goal)
    if (after.save_id != before.save_id or after.load_id != before.load_id or after.money != before.money
            or after.dead != before.dead or after.water_left != before.water_left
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


def _drops(before: Observation, after: Observation) -> dict[str, int]:
    # 清杂和锄地都可能触发原生掉落。只接受净增加，种子与农产品须保持不变。
    prior, current = _contents(before), _contents(after)
    if prior - current or before.seeds() != after.seeds() or before.products() != after.products():
        raise StopRun("清理或锄地期间背包物品异常变化。")
    gained = Counter()
    for (item, _), amount in (current - prior).items():
        gained[item] += amount
    return dict(gained)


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
        gained = _drops(before, after)
        if new == land_at(before, goal) or after.busy or after.drops_pending:
            return None
        if (new.obstacle or new.occupied or not new.tillable or new.tilled or new.seed_id
                or goal.tile in after.crops or goal.tile in after.details):
            raise StopRun("清理后目标未形成可锄裸地。")
        return gained


class TillSkill(AdjacentSkill):
    def slot(self, state, goal):
        return next((i for i, stack in enumerate(state.bag)
                     if stack and stack.item_id == "Hoe" and state.inventory[i] == "Hoe"), None)

    def can_execute(self, state, goal):
        tile = land_at(state, goal)
        if tile.occupied or tile.tilled or not tile.tillable:
            raise StopRun("只能锄没有作物或障碍的裸地。")
        if self.slot(state, goal) is None:
            return "缺少锄头"
        if state.stamina < 3:
            return "体力不足"
        return None

    def command(self, state, goal):
        return "till_soil", goal.tile

    def verify(self, before, after, goal):
        new = check_surroundings(before, after, goal)
        gained = _drops(before, after)
        if new == land_at(before, goal) or after.busy or after.drops_pending:
            return None
        if not new.tilled or not new.plantable or new.occupied or new.watered or goal.tile in after.crops:
            raise StopRun("未形成可播种的干耕地。")
        return gained


class PlantSkill(AdjacentSkill):
    def slot(self, state, goal):
        return next((i for i, stack in enumerate(state.bag) if stack and stack.item_id == goal.seed), None)

    def can_execute(self, state, goal):
        tile = land_at(state, goal)
        if goal.seed not in PRODUCE or tile.occupied or not tile.tilled or not tile.plantable:
            raise StopRun("目标种子或待播种耕地不符合要求。")
        if self.slot(state, goal) is None:
            return "指定种子已用完"
        if state.stamina < 1:
            return "体力不足"
        return None

    def command(self, state, goal):
        return "plant_seed", (*goal.tile, goal.seed)

    def verify(self, before, after, goal):
        old, new = land_at(before, goal), check_surroundings(before, after, goal)
        # 最后一颗种子用完时槽位会清空，按全背包、同品种同品质核算。
        prior, current = _contents(before), _contents(after)
        index = self.slot(before, goal)
        if index is None:
            raise StopRun("播种前没有可核实的种子。")
        stack = before.bag[index]
        expected = prior.copy()
        expected[goal.seed, stack.quality] -= 1
        if current != prior and current != expected:
            raise StopRun("播种后种子消耗或其他物品数量异常。")
        if new != old:
            crop = after.details.get(goal.tile)
            if (new.seed_id != goal.seed or new.watered != old.watered or not new.tilled
                    or after.crops.get(goal.tile) != (goal.seed, old.watered)
                    or not crop or crop.seed != goal.seed or crop.ready or crop.phase != 0):
                raise StopRun("播种后作物品种、生长状态或土壤干湿不符。")
        if new == old or current == prior or after.busy or after.drops_pending:
            return None
        return {goal.seed: -1}
