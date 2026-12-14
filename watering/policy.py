"""只根据最新观察选择下一步，不直接调用游戏。"""

from dataclasses import dataclass

from .evaluator import Goal, Observation, Point, StopRun, WATERING_CAN


class Unreachable(StopRun):
    """四个站位均明确失败时，外层才可以改选其他作物。"""


@dataclass(frozen=True)
class Action:
    name: str
    args: tuple[int, ...] = ()


def manhattan(a: Point, b: Point) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def nearby_approaches(goal: Goal, position: Point) -> list[Point]:
    # 稳定排序，同距离保留 Goal.approaches 的上、右、下、左顺序。
    return sorted(goal.approaches(), key=lambda tile: manhattan(position, tile))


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
