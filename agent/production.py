"""V5 按地块拆分生产步骤，在开工前为整格预留资源。"""

from dataclasses import dataclass

from runtime.errors import StopRun
from watering.evaluator import OBSTACLES, PRODUCE, WATERING_CAN, Observation

from .world import _TILES, Farm

TILL = "till_soil"
PLANT = "plant_seed"
WATER = "water_crop"
TOOLS = {
    "clear_weeds": "Scythe", "clear_twig": "Axe", "clear_stone": "Pickaxe",
    TILL: "Hoe", WATER: WATERING_CAN,
}
_COSTS = {"clear_weeds": 0, "clear_twig": 2, "clear_stone": 2, TILL: 2, PLANT: 0, WATER: 2}


@dataclass(frozen=True)
class ProductionTask:
    mode: str
    seed: str | None = None
    scope: str = "all"
    quantity: int | None = None
    ids: tuple[str, ...] = ()
    extra: bool = False
    preference: str = "auto"

    def jobs(self, farm: Farm) -> dict[str, list[str]]:
        state = farm.state
        if not state.v5 or state.land.keys() != _TILES.keys():
            raise StopRun("生产任务需要 Agent V5 或 V6 的完整地块观察。")
        if self.mode not in ("grow", "plant", "clear", "till"):
            raise StopRun("请明确指定本次生产操作。")
        if self.mode in ("grow", "plant") and self.seed not in PRODUCE:
            raise StopRun("请指定防风草或羽衣甘蓝。")
        jobs = {}
        for name, position in _TILES.items():
            if ((self.scope != "all" and name[0] != self.scope)
                    or (self.ids and name not in self.ids) or name in farm.unreachable):
                continue
            tile = state.land[name]
            # 新任务不接管已有作物。断点续作的浇水授权来自已核验的播种记录。
            if tile.seed_id or position in state.crops or position in state.dead:
                continue
            steps = []
            if tile.obstacle:
                if (self.mode not in ("grow", "clear")
                        or tile.obstacle_id not in OBSTACLES.get(tile.obstacle, ())):
                    continue
                steps.append("clear_" + tile.obstacle)
            elif tile.occupied or self.mode == "clear":
                continue
            if self.mode != "clear":
                if tile.tilled:
                    if not tile.plantable or self.mode == "till":
                        continue
                elif self.mode == "plant" or (not steps and not tile.tillable):
                    continue
                else:
                    # 有杂物时先计划整地。清理后由执行器再次核实地表可锄。
                    steps.append(TILL)
                if self.mode in ("grow", "plant"):
                    steps.append(PLANT)
                    if self.mode == "grow" and not tile.watered:
                        steps.append(WATER)
            jobs[name] = steps
        return jobs


def cost(steps: list[str]) -> int:
    return sum(_COSTS[step] for step in steps)


def unavailable(state: Observation, steps: list[str], seed: str | None, *, incoming: int = 0) -> str | None:
    """可传一格的剩余步骤，也可传模型选中的整批步骤做总量校验。"""
    # incoming 只给出发前的 V6 规划使用。返场与每次执行检查均依据实有库存。
    if PLANT in steps and state.seeds().get(seed, 0) + incoming < steps.count(PLANT):
        return "指定品种的种子不足"
    for step in steps:
        tool = TOOLS.get(step)
        item_id = {"Scythe": "47", WATERING_CAN: "WateringCan"}.get(tool, tool)
        if tool and not any(item and item.item_id == item_id and name == tool
                            for item, name in zip(state.bag, state.inventory)):
            return f"缺少工具 {tool}"
    if WATER in steps and (state.water_left or 0) < steps.count(WATER):
        return "水壶余量不足"
    if state.stamina < cost(steps) + 1:
        return "体力不足，需保留至少 1 点"
    return None


def max_batch(state: Observation, jobs: dict[str, list[str]], seed: str | None,
              limit: int | None = None, *, incoming: int = 0) -> int:
    """求可完整完成的最大格数，具体地块留给模型选择。"""
    seeds, water = state.seeds().get(seed, 0) + incoming, max(0, state.water_left or 0)
    limit = len(jobs) if limit is None else limit
    # 相同格数、种子和用水量只保留最低体力成本，兼容湿地和已播未浇的续作。
    budgets = {(0, 0, 0): 0}
    for steps in jobs.values():
        if unavailable(state, steps, seed, incoming=incoming):
            continue
        for (count, s, w), energy in list(budgets.items()):
            key = (count + 1, s + steps.count(PLANT), w + steps.count(WATER))
            total = energy + cost(steps)
            if key[0] <= limit and key[1] <= seeds and key[2] <= water and total + 1 <= state.stamina:
                budgets[key] = min(total, budgets.get(key, total))
    return max(key[0] for key in budgets)
