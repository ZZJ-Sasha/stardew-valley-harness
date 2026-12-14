"""技能统一走条件检查、执行和独立回读验证。"""

import time
from dataclasses import dataclass, replace
from typing import Protocol

from watering.adapter import RequestTimeout, StarDojoAdapter
from watering.evaluator import Goal, Observation, PRODUCE, StopRun, WATERING_CAN, evaluate
from watering.harness import Harness
from watering.policy import Unreachable, decide_nearby, nearby_approaches
from watering.recorder import Recorder

WATER = "water_crop"
GRAB = "harvest_crop"
SCYTHE = "harvest_with_scythe"


class Unavailable(StopRun):
    """动作尚未发出且确定缺少条件，允许处理下一个目标。"""


class Skill(Protocol):
    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        """返回明确无法执行的原因，能执行时返回 None。"""
        ...

    def execute(self, harness: Harness, state: Observation, goal: Goal) -> Observation: ...

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        """验证完毕返回产物增量；None 表示没有足够的完成证据。"""
        ...


class WaterSkill:
    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        if state.watered(goal):
            return "已经浇过水"
        if WATERING_CAN not in state.inventory or state.water_left is None or state.water_left < 1:
            return "缺少水壶或水量不足"
        if state.stamina < 3:
            return "体力不足"
        return None

    def execute(self, harness: Harness, state: Observation, goal: Goal) -> Observation:
        return harness.run(goal, expected=state)

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        if not evaluate(goal, before, after):
            return None
        if before.water_left - 1 != after.water_left or before.bag != after.bag:
            raise StopRun("浇水后水量或背包出现非预期变化。")
        return {}


class HarvestSkill:
    name = GRAB
    method = "grab"

    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        crop = state.details.get(goal.tile)
        if not state.v4 or not crop or crop.seed != goal.seed or not crop.ready or crop.method != self.method:
            raise StopRun("目标已变化、尚未成熟或采收方式不符。")
        if crop.regrows:
            return "本次只支持一次性收获作物"
        if not crop.can_store:
            return "背包无安全入袋空间"
        if self.method == "scythe" and state.scythe_slot() is None:
            return "缺少镰刀"
        return None

    def execute(self, harness: Harness, state: Observation, goal: Goal) -> Observation:
        game, log = harness.adapter, harness.recorder
        step = 0
        current = harness.observe(step, "before_harvest")
        if current != state:
            raise StopRun("采收前游戏状态已变化。")

        def send(name: str, *args):
            nonlocal step
            step += 1
            log.record("action", step=step, name=name, args=args)
            try:
                result = actions[name](*args)
            except RequestTimeout:
                log.record("timeout", step=step, name=name)
                raise
            log.record("ack", step=step, result=result)
            return result

        actions = {"move": game.move, "choose_item": game.choose_item, "turn": game.turn,
                   GRAB: game.harvest_crop, SCYTHE: game.harvest_with_scythe}

        def read_back() -> Observation:
            observed = harness.observe(step, "harvest_position")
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
                    raise StopRun("未能核实采收站位。")
            else:
                raise Unreachable("四个相邻站位均不可达。")

        stand = current.position
        if self.method == "scythe":
            index = current.scythe_slot()
            if index is None:
                raise Unavailable("缺少镰刀")
            if current.slot != index:
                send("choose_item", index)
                current = read_back()
            if current.slot != index or current.item != "Scythe":
                raise StopRun("无法确认已选中镰刀。")
        if current.facing != approaches[stand]:
            send("turn", approaches[stand])
            current = read_back()
        fresh = read_back()
        if fresh != current or fresh.position != stand or fresh.facing != approaches[stand]:
            raise StopRun("采收前站位或朝向已变化。")
        reason = self.can_execute(fresh, goal)
        if reason:
            raise Unavailable(reason)
        send(self.name, *goal.tile, goal.seed)
        # 采收只发一次。物品落地与入袋可能跨多帧，轮询期间禁止第二次采收。
        deadline = time.monotonic() + 7
        for _ in range(28):
            time.sleep(.2)
            after = harness.observe(step, "after_harvest")
            if after.position != stand:
                raise StopRun("采收后角色意外移动。")
            if self.verify(state, after, goal) is not None:
                return after
            if time.monotonic() >= deadline:
                break
        raise StopRun("未同时确认地块清空和产物入袋，已停止，未重复采收。")

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        # 目标消失和正确产物增长缺一不可。按品质和槽位之外的总量计数。
        product = PRODUCE[goal.seed][0]
        if (after.save_id != before.save_id or not after.v4 or before.dead != after.dead
                or after.water_left != before.water_left or goal.tile in after.dead):
            raise StopRun("采收期间存档或地块出现异常变化。")
        for old, new in ((before.crops, after.crops), (before.details, after.details)):
            expected = old.copy()
            expected.pop(goal.tile)
            if new != old and new != expected:
                raise StopRun("非目标作物发生变化，或目标发生非预期变化。")
        previous, actual = before.products(), after.products()
        gain = actual[product] - previous[product]
        if gain < 0 or any(actual[k] != previous[k] for k in actual if k != product):
            raise StopRun("产物增量异常。")
        if goal.tile in after.crops or goal.tile in after.details or gain == 0 or after.busy:
            return None
        return {product: gain}


class ScytheHarvestSkill(HarvestSkill):
    name = SCYTHE
    method = "scythe"


@dataclass(frozen=True)
class Outcome:
    after: Observation
    inventory_delta: dict[str, int]


class SkillExecutor:
    def __init__(self, adapter: StarDojoAdapter, log: Recorder):
        self.harness = Harness(adapter, log, policy=decide_nearby, stop_on_timeout=True)
        self.skills: dict[str, Skill] = {
            WATER: WaterSkill(), GRAB: HarvestSkill(), SCYTHE: ScytheHarvestSkill(),
        }

    def perform(self, name: str, goal: Goal, before: Observation) -> Outcome:
        skill = self.skills.get(name)
        if skill is None or before.busy:
            raise StopRun("技能未注册或当前角色正忙。")
        reason = skill.can_execute(before, goal)
        if reason:
            raise Unavailable(reason)
        after = skill.execute(self.harness, before, goal)
        if after.save_id != before.save_id or after.dead != before.dead or after.v4 != before.v4:
            raise StopRun("执行期间存档、插件或其他地块发生变化。")
        delta = skill.verify(before, after, goal)
        if delta is None:
            raise StopRun("技能没有得到完整的执行证据。")
        return Outcome(after, delta)
