"""只排列本次任务锁定的作物，实际寻路和可达性由游戏判定。"""

from agent.tasks.watering import STRATEGIES
from game.farm import Farm
from game.geometry import manhattan, nearby_approaches
from game.models import Goal, Point
from runtime.errors import StopRun


def _distance(position: Point, goal: Goal) -> tuple[int, int, int, int]:
    # 角色已站在相邻格时移动代价为零。平局先看离作物的距离，再按行、列排序。
    stand = nearby_approaches(goal, position)[0]
    x, y = goal.tile
    return manhattan(position, stand), manhattan(position, goal.tile), y, x


def route(farm: Farm, names: list[str], strategy: str, *, require_dry: bool = True) -> list[str]:
    if strategy not in STRATEGIES:
        raise StopRun("不支持的浇水路线。")
    goals = {name: farm.goal(name, require_dry=require_dry) for name in names}
    if len(goals) != len(names):
        raise StopRun("浇水目标编号重复。")
    if not goals:
        return []

    position = farm.state.position
    order = []
    if strategy == "nearest_first":
        while goals:
            name = min(goals, key=lambda key: _distance(position, goals[key]))
            # 浇水后停留在操作格，不会站到被浇的作物上。
            position = nearby_approaches(goals.pop(name), position)[0]
            order.append(name)
        return order

    by_row: dict[int, list[str]] = {}
    for name, goal in goals.items():
        by_row.setdefault(goal.tile[1], []).append(name)
    rows = [sorted(by_row[y], key=lambda key: goals[key].tile[0]) for y in sorted(by_row)]
    backwards = strategy == "right_to_left"
    if strategy == "snake":
        # 从首行、末行的两侧端点中选起点，允许由下往上走。
        ends = [row[i] for row in (rows[0], rows[-1]) for i in (0, -1)]
        first = min(ends, key=lambda key: _distance(position, goals[key]))
        if first not in rows[0]:
            rows.reverse()
        backwards = first != rows[0][0]

    for row in rows:
        order.extend(reversed(row) if backwards else row)
        if strategy == "snake":
            backwards = not backwards
    return order
