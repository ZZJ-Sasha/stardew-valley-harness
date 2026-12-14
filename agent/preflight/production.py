"""农田盘点、生产预算和原批次校验。仅使用传入的游戏观察和已保存的进度。"""

from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from agent.memory.production import Checkpoint, ProductionMemory
from agent.tasks.production import ProductionTask, parse_production
from game.constants import KALE_SEED, PARSNIP_SEED, PLANT, STEP_TOOLS, TILL, WATER, WATERING_CAN
from game.farm import Farm
from game.models import Observation
from game.observation import inspect
from runtime.errors import StopRun

_COSTS = {"clear_weeds": 0, "clear_twig": 2, "clear_stone": 2, TILL: 2, PLANT: 0, WATER: 2}


def cost(steps: list[str]) -> int:
    return sum(_COSTS[step] for step in steps)


def unavailable(state: Observation, steps: list[str], seed: str | None, *, incoming: int = 0) -> str | None:
    """可传一格的剩余步骤，也可传模型选中的整批步骤做总量校验。"""
    # incoming 只给出发前的 V6 规划使用。返场与每次执行检查均依据实有库存。
    if PLANT in steps and state.seeds().get(seed, 0) + incoming < steps.count(PLANT):
        return "指定品种的种子不足"
    for step in steps:
        tool = STEP_TOOLS.get(step)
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


def available_plots(farm: Farm) -> int:
    return len(ProductionTask("grow", PARSNIP_SEED).jobs(farm))


def land_report(farm: Farm) -> str:
    state = farm.state
    kinds = {"weeds": "杂草", "twig": "小树枝", "stone": "小石块"}
    counts = Counter()
    for t in state.land.values():
        if t.seed_id:
            counts["已有作物"] += 1
        elif t.tillable:
            counts["裸地"] += 1
        elif t.plantable:
            counts["已锄湿地" if t.watered else "已锄干地"] += 1
        else:
            counts[kinds.get(t.obstacle, "不可用")] += 1
    seeds = state.seeds()
    return ("[土地] " + " · ".join(f"{k} {n} 格" for k, n in counts.items())
            + f"\n[可生产] {available_plots(farm)} 格"
            + f" · 防风草种子 {seeds[PARSNIP_SEED]} 颗 · 羽衣甘蓝种子 {seeds[KALE_SEED]} 颗"
            + f" · 水 {state.water_left} · 体力 {state.stamina:g}")


def remaining(cp: Checkpoint) -> dict[str, list[str]]:
    return {n: steps[len(cp.done[n]):] for n, steps in cp.steps.items() if cp.done[n] != steps}


def pending_production(raw: dict, root: Path) -> Checkpoint | None:
    """供面板展示。未确认动作必须拦截，已确认但现场失效的记录不再列为可续作。"""
    memory = ProductionMemory(root)
    if not memory.previous_text(raw, require_confirmed=True):
        return None
    try:
        cp = memory.latest(raw)
    except StopRun:
        return None
    return cp if cp and remaining(cp) else None


@dataclass(frozen=True)
class ProductionAnalysis:
    task: ProductionTask
    jobs: dict[str, list[str]]
    expected: int
    feasible: int
    checkpoint: Checkpoint | None = None

    @property
    def kind(self) -> str:
        if self.checkpoint is None:
            return self.task.mode
        return "resume" if self.jobs else "repeat"


def analyze_production(text: str, raw: dict, root: Path) -> ProductionAnalysis:
    """新任务计算可开工的格数。续作仅计算锁定地块，完成数计入整批可达数量。"""
    task = ProductionTask("resume") if text.strip() == "继续" else parse_production(text)
    if not task:
        raise StopRun("请指定生产任务。")
    farm = Farm(inspect(raw))
    state = farm.state
    if not state.v5 or state.busy or state.drops_pending:
        raise StopRun("请载入 Agent V5，等待角色空闲和掉落物稳定。")
    if task.mode == "survey":
        return ProductionAnalysis(task, {}, 0, 0)

    memory = ProductionMemory(root)
    previous = memory.previous_text(raw, require_confirmed=True)
    if task.mode == "resume" or (not task.extra and previous and parse_production(previous) == task):
        cp = memory.latest(raw)
        if cp is None:
            raise StopRun("本次读档没有可核实的生产任务，请重新指定任务。")
        if task.mode == "resume" and text.strip() != "继续":
            requested = "".join(text.split()).rstrip("。！!")
            if requested not in {"grow": ("继续种植", "继续未完成的种植"),
                                 "plant": ("继续播种",), "clear": ("继续清理",),
                                 "till": ("继续整地", "继续锄地")}[cp.task.mode]:
                raise StopRun("续作指令与原批次的生产任务不一致。")
        todo = remaining(cp)
        feasible = len(cp.steps) - len(todo) + max_batch(state, todo, cp.task.seed)
        return ProductionAnalysis(cp.task, todo, cp.expected, feasible, cp)

    if task.extra and not task.seed:
        last = memory.latest(raw)
        if not last or not last.task.seed:
            raise StopRun("没有可沿用的品种，请指定防风草或羽衣甘蓝。")
        task = replace(task, seed=last.task.seed)
    jobs = task.jobs(farm)
    expected = task.quantity or len(jobs)
    return ProductionAnalysis(task, jobs, expected, max_batch(state, jobs, task.seed, expected))
