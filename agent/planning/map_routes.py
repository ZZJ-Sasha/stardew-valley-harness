"""搜索实验地图之间的最短连接路线。"""

from collections import deque

from game.constants import TRAVEL_EXITS
from runtime.errors import StopRun


def route(origin: str, target: str) -> list[str]:
    """返回含起点的最少切图路线。已经在目标地图时不发动作。"""
    if origin not in TRAVEL_EXITS or target not in TRAVEL_EXITS:
        raise StopRun("起点或终点不在本次实验路线中。")
    queue, seen = deque([[origin]]), {origin}
    while queue:
        path = queue.popleft()
        if path[-1] == target:
            return path
        for neighbor in TRAVEL_EXITS[path[-1]]:
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(path + [neighbor])
    raise StopRun(f"找不到从 {origin} 到 {target} 的路线。")
