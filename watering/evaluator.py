from game.models import Goal, Observation
from runtime.errors import StopRun


def evaluate(goal: Goal, before: Observation, after: Observation) -> bool:
    """只认目标格的干湿变化，同时排除误浇其他作物。"""
    if before.watered(goal):
        raise StopRun("动作前作物已经浇过水。")
    wet = after.watered(goal)
    expected = {**before.crops, goal.tile: (goal.seed, wet)}
    if after.crops != expected:
        raise StopRun("其他作物状态发生变化，不能确认只浇了一株。")
    return wet and not after.busy
