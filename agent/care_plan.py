"""百炼决定技能分组和顺序。只有与本地待办完全一致的计划才能下发。"""

import json
from dataclasses import dataclass

from runtime.errors import StopRun
from watering.evaluator import WATERING_CAN

from .care import SKILLS, CareTask
from .model import MODEL, Response
from .routes import route
from .skills import WATER
from .tasks import STRATEGIES
from .world import Farm

SYSTEM = """你是实验农场的任务规划员。只规划用户要求的目标，禁止其他操作。
eligible 是已经过范围、成熟度、工具和资源校验的待办。把每个非空技能及其全部编号原样分组写入 tasks，
每个技能一组，编号不重复。成熟且干只收获，不再浇水。不得把手摘与镰刀采收互换。
order 不为 auto 时严格遵守。否则根据站位和工具选择 harvest_first（先收获后浇水）、
water_first（先浇水后收获）或 interleave（按路线交错）。组的排列须符合策略。
route 从允许的路线中选一种，尽量减少移动及工具切换。reason 用一句中文说明依据。"""


@dataclass(frozen=True)
class Plan:
    order: str
    route: str
    reason: str
    steps: list[dict]


def request(text: str, task: CareTask, farm: Farm, jobs: dict[str, str],
            completed: list[dict], skipped: list[dict]) -> dict:
    groups = {skill: [n for n in jobs if jobs[n] == skill] for skill in SKILLS if skill in jobs.values()}
    state = farm.state
    payload = {"task": text, "world": farm.describe(), "eligible": groups, "order": task.order,
               "available_skills": list(groups), "completed": completed.copy(), "skipped": skipped.copy(),
               "bag": {"free_slots": state.bag.count(None), "products": state.products(),
                       "scythe": state.scythe_slot() is not None, "watering_can": WATERING_CAN in state.inventory}}
    orders = ["harvest_first", "water_first", "interleave"] if task.order == "auto" else [task.order]
    fields = {
        "strategy": {"type": "string", "enum": orders},
        "route": {"type": "string", "enum": ["nearest_first"] if task.nearby else list(STRATEGIES)},
        "tasks": {"type": "array", "minItems": len(groups), "maxItems": len(groups), "items": {
            "type": "object", "properties": {
                "skill": {"type": "string", "enum": list(groups)},
                "targets": {"type": "array", "minItems": 1, "maxItems": len(jobs),
                            "items": {"type": "string", "enum": list(jobs)}}},
            "required": ["skill", "targets"], "additionalProperties": False}},
        "reason": {"type": "string", "minLength": 1, "maxLength": 512},
    }
    return {"model": MODEL, "extra_body": {"enable_thinking": False},
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "farm_care", "strict": True, "schema": {"type": "object", "properties": fields,
                 "required": list(fields), "additionalProperties": False}}}}


def validate(response: Response, task: CareTask, farm: Farm, jobs: dict[str, str]) -> Plan:
    try:
        data = json.loads(response.content)
    except (ValueError, TypeError, RecursionError) as exc:
        raise StopRun("模型未给出有效的管理计划。") from exc
    if (response.finish_reason != "stop" or not isinstance(data, dict)
            or set(data) != {"strategy", "route", "reason", "tasks"}):
        raise StopRun("模型计划被截断或字段无效。")
    order, path, reason, groups = (data[k] for k in ("strategy", "route", "reason", "tasks"))
    if (order not in ("harvest_first", "water_first", "interleave") or task.order not in ("auto", order)
            or path not in STRATEGIES or task.nearby and path != "nearest_first"
            or not isinstance(reason, str) or not reason.isprintable() or not reason.strip() or len(reason) > 512
            or not isinstance(groups, list) or len(groups) != len(set(jobs.values()))):
        raise StopRun("模型未遵守管理顺序或计划不完整。")
    seen, names = [], []
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"skill", "targets"}:
            raise StopRun("技能组格式异常。")
        skill, targets = group["skill"], group["targets"]
        if (skill not in SKILLS or skill in seen or not isinstance(targets, list) or not targets
                or any(not isinstance(n, str) or jobs.get(n) != skill for n in targets)):
            raise StopRun("计划包含越界目标、重复技能或混用采收方式。")
        seen.append(skill)
        names.extend(targets)
    if len(names) != len(jobs) or set(names) != set(jobs):
        raise StopRun("模型遗漏或重复了目标。")
    if WATER in seen and ((order == "water_first" and seen[0] != WATER)
                          or (order == "harvest_first" and seen[-1] != WATER)):
        raise StopRun("技能组与执行顺序冲突。")
    # 可以统一穿插排序，也可以保持模型给出的技能分组逐组优化路线。
    batches = [names] if order == "interleave" else [g["targets"] for g in groups]
    steps = [{"target": n, "skill": jobs[n]} for batch in batches
             for n in route(farm, batch, path, require_dry=False)]
    return Plan(order, path, reason, steps)
