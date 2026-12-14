"""把已通过 inspect 校验的实验农场观察转换为模型可用的地图。"""

from dataclasses import dataclass

from watering.evaluator import Goal, Observation, Point, StopRun


# 编号绑定绝对格坐标。即使观察顺序改变、缺株或部分已浇水，A6 始终是 (64, 18)。
_TILES: dict[str, Point] = {
    f"{row}{index}": (x, y)
    for row, y, last_x in (("A", 18, 67), ("B", 19, 65))
    for index, x in enumerate(range(59, last_x + 1), start=1)
}
_FACING = ("up", "right", "down", "left")


@dataclass(frozen=True)
class Farm:
    state: Observation
    # 仅使用执行器已确认的不可达结果，距离长短无法证明是否有路。
    unreachable: frozenset[str] = frozenset()

    @property
    def dry(self) -> tuple[str, ...]:
        """保留不可达的干株，避免漏浇时误判任务完成。"""
        crops = self.state.crops
        return tuple(name for name, tile in _TILES.items() if tile in crops and not crops[tile][1])

    def goal(self, name: str) -> Goal:
        if not isinstance(name, str) or name not in _TILES:
            raise StopRun("目标编号超出实验农田范围。")
        tile = _TILES[name]
        if tile not in self.state.crops:
            raise StopRun(f"{name} 没有存活的作物。")
        seed, watered = self.state.crops[tile]
        if watered:
            raise StopRun(f"{name} 已经浇过水。")
        if name in self.unreachable:
            raise StopRun(f"{name} 已确认不可达。")
        return Goal(tile, seed)

    def describe(self) -> dict:
        """只列出两排活株和操作所需状态，省略截图、个人信息和背包明细。"""
        state = self.state
        x, y = state.position
        crops = []
        for name, tile in _TILES.items():
            if tile not in state.crops:
                continue
            seed, watered = state.crops[tile]
            # 曼哈顿距离只描述相对位置，不代表实际寻路步数。
            crops.append({
                "id": name, "seed": seed, "position": list(tile), "watered": watered,
                "distance": abs(tile[0] - x) + abs(tile[1] - y),
            })
        return {
            "map": "Farm",
            "player": {
                "position": [x, y], "facing": _FACING[state.facing], "stamina": state.stamina,
                "tool": state.item, "water_left": state.water_left, "busy": state.busy,
            },
            "crops": crops,
            "unreachable": [name for name in self.dry if name in self.unreachable],
        }
