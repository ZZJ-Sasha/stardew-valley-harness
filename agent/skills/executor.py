"""按技能名称分发单格操作，使用独立回读结果核实效果。"""

from dataclasses import dataclass

from agent.skills.base import Skill, SkillContext, Unavailable
from agent.skills.harvest import HarvestSkill, ScytheHarvestSkill
from agent.skills.land import ClearSkill, PlantSkill, TillSkill
from agent.skills.watering import WaterSkill
from game.adapter import StarDojoAdapter
from game.constants import CLEAR_TOOLS, GRAB, PLANT, SCYTHE, TILL, WATER
from game.models import Goal, Observation
from runtime.errors import StopRun
from runtime.recorder import Recorder


@dataclass(frozen=True)
class Outcome:
    after: Observation
    inventory_delta: dict[str, int]


class SkillExecutor:
    def __init__(self, adapter: StarDojoAdapter, log: Recorder):
        self.context = SkillContext(adapter, log)
        self.skills: dict[str, Skill] = {
            WATER: WaterSkill(), GRAB: HarvestSkill(), SCYTHE: ScytheHarvestSkill(),
            **{f"clear_{kind}": ClearSkill(kind) for kind in CLEAR_TOOLS},
            TILL: TillSkill(), PLANT: PlantSkill(),
        }

    def perform(self, name: str, goal: Goal, before: Observation) -> Outcome:
        skill = self.skills.get(name)
        if skill is None or before.busy or before.drops_pending:
            raise StopRun("技能未注册或当前角色正忙。")
        reason = skill.can_execute(before, goal)
        if reason:
            raise Unavailable(reason)
        after = skill.execute(self.context, before, goal)
        if (after.save_id != before.save_id or after.dead != before.dead or after.v4 != before.v4
                or after.v5 != before.v5 or after.load_id != before.load_id or after.drops_pending):
            raise StopRun("执行期间存档、插件或其他地块发生变化。")
        delta = skill.verify(before, after, goal)
        if delta is None:
            raise StopRun("技能没有得到完整的执行证据。")
        return Outcome(after, delta)
