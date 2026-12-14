"""技能统一走条件检查、执行和独立回读验证。"""

from dataclasses import dataclass
from typing import Protocol

from watering.adapter import StarDojoAdapter
from watering.evaluator import Goal, Observation, StopRun, evaluate
from watering.harness import Harness
from watering.policy import decide_nearby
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
        if "Watering Can" not in state.inventory or not state.water_left or state.water_left < 1:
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


@dataclass(frozen=True)
class Outcome:
    after: Observation
    inventory_delta: dict[str, int]


class SkillExecutor:
    def __init__(self, adapter: StarDojoAdapter, log: Recorder):
        self.harness = Harness(adapter, log, policy=decide_nearby, stop_on_timeout=True)
        self.skills: dict[str, Skill] = {WATER: WaterSkill()}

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
