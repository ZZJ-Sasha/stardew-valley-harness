"""计算格子距离和相邻站位。"""

from game.models import Goal, Point


def manhattan(a: Point, b: Point) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def nearby_approaches(goal: Goal, position: Point) -> list[Point]:
    # 稳定排序，同距离保留 Goal.approaches 的上、右、下、左顺序。
    return sorted(goal.approaches(), key=lambda tile: manhattan(position, tile))
