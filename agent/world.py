"""把已通过 inspect 校验的实验农场观察转换为模型可用的地图。"""

from dataclasses import dataclass

from watering.evaluator import Goal, Observation, Point, PRODUCE, StopRun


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

    def goal(self, name: str, *, require_dry: bool = True) -> Goal:
        if not isinstance(name, str) or name not in _TILES:
            raise StopRun("目标编号超出实验农田范围。")
        tile = _TILES[name]
        if tile not in self.state.crops:
            raise StopRun(f"{name} 没有存活的作物。")
        seed, watered = self.state.crops[tile]
        if require_dry and watered:
            raise StopRun(f"{name} 已经浇过水。")
        if name in self.unreachable:
            raise StopRun(f"{name} 已确认不可达。")
        return Goal(tile, seed)

    def survey(self) -> dict:
        if not self.state.v4:
            raise StopRun("收获与综合检查需要 V4 实验插件。")
        groups = {key: [] for key in ("harvest_crop", "harvest_with_scythe", "water_crop",
                                      "healthy", "empty", "dead")}
        for name, tile in _TILES.items():
            detail = self.state.details.get(tile)
            if not detail:
                key = "dead" if tile in self.state.dead else "empty"
            elif detail.ready:
                # 同一株只分配一个技能，成熟作物即使土壤干也优先收获。
                key = "harvest_crop" if detail.method == "grab" else "harvest_with_scythe"
            elif detail.needs_water and not self.state.crops[tile][1]:
                key = "water_crop"
            else:
                key = "healthy"
            groups[key].append(name)
        return groups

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
            if state.v4:
                c = state.details[tile]
                crops[-1].update(crop_name=PRODUCE[seed][1], harvest_item_id=c.product,
                                 growth_phase=c.phase, ready_to_harvest=c.ready,
                                 needs_watering=c.needs_water, harvest_method=c.method,
                                 regrows=c.regrows, can_store=c.can_store)
        return {
            "map": "Farm",
            "player": {
                "position": [x, y], "facing": _FACING[state.facing], "stamina": state.stamina,
                "tool": state.item, "water_left": state.water_left, "busy": state.busy,
            },
            "crops": crops,
            "unreachable": [name for name in self.dry if name in self.unreachable],
        }
