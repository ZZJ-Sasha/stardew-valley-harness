"""千问只选地和路线，操作和消耗由本地计算。"""

import json
from dataclasses import dataclass

from agent.llm.bailian import MODEL, Response
from agent.llm.prompts import PRODUCTION
from agent.planning.farm_routes import route
from agent.preflight.production import cost, max_batch, unavailable
from agent.tasks.production import ProductionTask
from agent.tasks.watering import STRATEGIES
from game.constants import PLANT, PLOT, PRODUCE, STEP_TOOLS, WATER
from game.farm import Farm
from game.geometry import manhattan
from game.models import Goal
from runtime.errors import StopRun

_STRATEGIES = ("save_energy", "short_walk", "balanced")


@dataclass(frozen=True)
class Plan:
    targets: list[str]
    strategy: str
    route: str
    reason: str


class _ProductionFarm(Farm):
    """路线只依赖位置。种植前尚无活株，不调用旧版作物目标检查。"""

    def goal(self, name: str, *, require_dry: bool = True) -> Goal:
        return Goal(self.state.land[name].position)


def _candidates(task: ProductionTask, farm: Farm, jobs: dict[str, list[str]], quantity: int,
                incoming: int) -> list[str]:
    # 重新规划只允许从尚未完成的已授权地块中选择。
    if type(quantity) is not int or quantity < 1 or (task.quantity and quantity > task.quantity):
        raise StopRun("生产计划数量无效。")
    if not farm.state.v5 or any(n not in PLOT or n not in farm.state.land or n in farm.unreachable
                                or task.scope != "all" and n[0] != task.scope
                                or task.ids and n not in task.ids for n in jobs):
        raise StopRun("候选地块超出生产授权范围。")
    if max_batch(farm.state, jobs, task.seed, quantity, incoming=incoming) < quantity:
        raise StopRun("当前资源无法完成指定数量的生产任务。")
    return [n for n, steps in jobs.items() if not unavailable(farm.state, steps, task.seed, incoming=incoming)]


def _choices(task: ProductionTask) -> tuple[list[str], list[str]]:
    strategies = list(_STRATEGIES) if task.preference == "auto" else [task.preference]
    paths = ["nearest_first"] if task.preference == "short_walk" else list(STRATEGIES)
    return strategies, paths


def request(text: str, task: ProductionTask, farm: Farm, jobs: dict[str, list[str]], quantity: int,
            *, incoming: int = 0) -> dict:
    names = _candidates(task, farm, jobs, quantity, incoming)
    strategies, paths = _choices(task)
    state = farm.state
    candidates = []
    for name in names:
        tile, steps = state.land[name], jobs[name]
        candidates.append({
            "id": name, "position": tile.position, "distance": manhattan(state.position, tile.position),
            "obstacle": tile.obstacle, "tilled": tile.tilled, "watered": tile.watered,
            "steps": steps, "tools": [STEP_TOOLS[k] for k in steps if k in STEP_TOOLS],
            "stamina": cost(steps), "water": steps.count(WATER), "seeds": steps.count(PLANT),
        })
    payload = {
        "task": text, "mode": task.mode, "quantity": quantity, "preference": task.preference,
        "seed_id": task.seed, "crop": PRODUCE[task.seed][1] if task.seed else None,
        "water_after_planting": task.mode == "grow", "position": state.position,
        "resources": {"stamina": state.stamina, "water_left": state.water_left,
                      "seed_count": state.seeds().get(task.seed, 0)},
        "candidates": candidates,
    }
    system = PRODUCTION
    if incoming:
        payload["resources"]["purchase_before_planting"] = incoming
        system += "\n播种前将补购 purchase_before_planting 颗种子，届时可用量为现有 seed_count 加上补购数。"
    fields = {
        "strategy": {"type": "string", "enum": strategies},
        "targets": {"type": "array", "minItems": quantity, "maxItems": quantity,
                    "items": {"type": "string", "enum": names}},
        "route": {"type": "string", "enum": paths},
        "reason": {"type": "string", "minLength": 1, "maxLength": 512},
    }
    return {"model": MODEL, "extra_body": {"enable_thinking": False},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "farm_production", "strict": True, "schema": {"type": "object", "properties": fields,
                 "required": list(fields), "additionalProperties": False}}}}


def validate(response: Response, task: ProductionTask, farm: Farm, jobs: dict[str, list[str]], quantity: int,
             *, incoming: int = 0) -> Plan:
    try:
        data = json.loads(response.content)
    except (ValueError, TypeError, RecursionError) as exc:
        raise StopRun("模型未给出有效的生产计划。") from exc
    if (response.finish_reason != "stop" or not isinstance(data, dict)
            or set(data) != {"strategy", "route", "reason", "targets"}):
        raise StopRun("生产计划被截断或字段无效。")
    strategy, path, reason, names = (data[k] for k in ("strategy", "route", "reason", "targets"))
    strategies, paths = _choices(task)
    allowed = _candidates(task, farm, jobs, quantity, incoming)
    if (strategy not in strategies or path not in paths
            or not isinstance(reason, str) or not reason.isprintable() or not reason.strip() or len(reason) > 512
            or not isinstance(names, list) or len(names) != quantity
            or any(not isinstance(n, str) or n not in allowed for n in names)
            or len(set(names)) != quantity):
        raise StopRun("生产计划包含越界或重复目标，或没有遵守指定策略及数量。")
    problem = unavailable(farm.state, [step for n in names for step in jobs[n]], task.seed, incoming=incoming)
    if problem:
        raise StopRun(f"模型选中的地块超出生产预算，{problem}。")
    ordered = route(_ProductionFarm(farm.state), names, path, require_dry=False)
    return Plan(ordered, strategy, path, reason)
