"""只根据最新观察选择下一步，不直接调用游戏。"""

from dataclasses import dataclass

from .evaluator import Goal, Observation, StopRun, WATERING_CAN


class Unreachable(StopRun):
    """四个站位均明确失败时，外层才可以改选其他作物。"""


@dataclass(frozen=True)
class Action:
    name: str
    args: tuple[int, ...] = ()


def decide(goal: Goal, observation: Observation, history: list[Action]) -> Action:
    if observation.watered(goal):
        raise StopRun("目标已经浇过水，无需重复操作。")
    if observation.busy or observation.stamina < 3:
        raise StopRun("角色正忙或体力不足。")
    slot = observation.can_slot()
    approaches = goal.approaches()
    if observation.position not in approaches:
        tried = {a.args for a in history if a.name == "move"}
        for tile in approaches:
            if tile not in tried:
                return Action("move", tile)
        raise Unreachable("作物四周均无法到达。")
    if observation.slot != slot or observation.item != WATERING_CAN:
        return Action("choose_item", (slot,))
    facing = approaches[observation.position]
    if observation.facing != facing:
        return Action("turn", (facing,))
    return Action("use")
