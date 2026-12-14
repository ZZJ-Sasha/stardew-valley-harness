"""技能统一走条件检查、执行和独立回读验证。"""

from dataclasses import dataclass
from typing import Protocol

from runtime.errors import StopRun
from watering.adapter import StarDojoAdapter
from watering.evaluator import PRODUCE, WATERING_CAN, Goal, Observation, evaluate
from watering.harness import Harness, check_water_land
from watering.policy import decide_nearby
from watering.recorder import Recorder

from .land_skills import TOOLS, AdjacentSkill, ClearSkill, PlantSkill, TillSkill, Unavailable, land_at

WATER = "water_crop"
GRAB = "harvest_crop"
SCYTHE = "harvest_with_scythe"


class Skill(Protocol):
    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        """返回明确无法执行的原因，能执行时返回 None。"""
        ...

    def execute(self, harness: Harness, state: Observation, goal: Goal) -> Observation: ...

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        """验证完毕返回背包净变化，None 表示没有足够的完成证据。"""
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
        check_water_land(goal, before, after)
        if not evaluate(goal, before, after):
            return None
        if before.water_left - 1 != after.water_left or before.bag != after.bag:
            raise StopRun("浇水后水量或背包出现非预期变化。")
        return {}


class HarvestSkill(AdjacentSkill):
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

    def slot(self, state, goal):
        return state.scythe_slot() if self.method == "scythe" else None

    def command(self, state, goal):
        return self.name, (*goal.tile, goal.seed)

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        # 目标消失和正确产物增长缺一不可。按品质和槽位之外的总量计数。
        product = PRODUCE[goal.seed][0]
        if (after.save_id != before.save_id or not after.v4 or before.dead != after.dead
                or after.water_left != before.water_left or goal.tile in after.dead):
            raise StopRun("采收期间存档或地块出现异常变化。")
        if before.v5:
            old, new = land_at(before, goal), land_at(after, goal)
            if (after.land != {**before.land, old.id: new} or new.obstacle
                    or before.seeds() != after.seeds() or before.load_id != after.load_id):
                raise StopRun("采收期间种子或非目标土地发生变化。")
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
            **{f"clear_{kind}": ClearSkill(kind) for kind in TOOLS},
            "till_soil": TillSkill(), "plant_seed": PlantSkill(),
        }

    def perform(self, name: str, goal: Goal, before: Observation) -> Outcome:
        skill = self.skills.get(name)
        if skill is None or before.busy or before.drops_pending:
            raise StopRun("技能未注册或当前角色正忙。")
        reason = skill.can_execute(before, goal)
        if reason:
            raise Unavailable(reason)
        after = skill.execute(self.harness, before, goal)
        if (after.save_id != before.save_id or after.dead != before.dead or after.v4 != before.v4
                or after.v5 != before.v5 or after.load_id != before.load_id or after.drops_pending):
            raise StopRun("执行期间存档、插件或其他地块发生变化。")
        delta = skill.verify(before, after, goal)
        if delta is None:
            raise StopRun("技能没有得到完整的执行证据。")
        return Outcome(after, delta)
