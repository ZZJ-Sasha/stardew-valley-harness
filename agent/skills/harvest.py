"""手摘与镰刀采收。验证原作物消失且对应产物入包。"""

from agent.skills.base import AdjacentSkill
from agent.skills.land import land_at
from game.constants import GRAB, PRODUCE, SCYTHE
from game.models import Goal, Observation
from runtime.errors import StopRun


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
