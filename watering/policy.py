"""只根据最新观察选择下一步，不直接调用游戏。"""

from dataclasses import dataclass

from game.constants import WATERING_CAN
from game.geometry import nearby_approaches
from game.models import Goal, Observation
from runtime.errors import StopRun, Unreachable


@dataclass(frozen=True)
class Action:
    name: str
    args: tuple[int, ...] = ()


def decide(goal: Goal, observation: Observation, history: list[Action]) -> Action:
    return _decide(goal, observation, history, nearby=False)


def decide_nearby(goal: Goal, observation: Observation, history: list[Action]) -> Action:
    """V3 尽量减少移动。V1、V2 仍按原来的站位顺序执行。"""
    return _decide(goal, observation, history, nearby=True)


def _decide(goal: Goal, observation: Observation, history: list[Action], *, nearby: bool) -> Action:
    if observation.watered(goal):
        raise StopRun("目标已经浇过水，无需重复操作。")
    if observation.busy or observation.stamina < 3:
        raise StopRun("角色正忙或体力不足。")
    slot = observation.can_slot()
    approaches = goal.approaches()
    if observation.position not in approaches:
        tried = {a.args for a in history if a.name == "move"}
        candidates = nearby_approaches(goal, observation.position) if nearby else approaches
        for tile in candidates:
            if tile not in tried:
                return Action("move", tile)
        raise Unreachable("作物四周均无法到达。")
    if observation.slot != slot or observation.item != WATERING_CAN:
        return Action("choose_item", (slot,))
    facing = approaches[observation.position]
    if observation.facing != facing:
        return Action("turn", (facing,))
    return Action("use")
