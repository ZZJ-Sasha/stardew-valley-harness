"""识别生产任务。千问只选地和路线，操作和消耗由本地计算。"""

import json
import re
from dataclasses import dataclass

from runtime.errors import StopRun
from watering.evaluator import PRODUCE, Goal
from watering.policy import manhattan

from .model import MODEL, Response
from .production import PLANT, TOOLS, WATER, ProductionTask, cost, max_batch, unavailable
from .routes import route
from .tasks import STRATEGIES, _number
from .world import _TILES, Farm

_SEEDS = {"防风草": "472", "羽衣甘蓝": "477"}
_ROWS = (("A", r"上[面边方的]*[一1]?[排行]|第[一1][排行]|A[排行]"),
         ("B", r"下[面边方的]*[一1]?[排行]|第[二2][排行]|B[排行]"))
_COUNT = r"([0-9零一二两三四五六七八九十百]+)(?:格子?|株|棵|颗|个格子?|块|个)"
_ACTION = r"种植|播种|种上?|清理|锄好|锄地?|翻地"
_SAVING = r"节省体力|省体力|节约体力"
_NEAR = r"少走路|就近|距离最近|离我最近|最近"


def parse_production(text: str) -> ProductionTask | None:
    s = re.sub(r"\s+", "", text).upper()
    if not re.search(r"种|播|清理|锄|开垦|整地|翻地|杂物", s) and (
            "浇" in s or not re.search(r"土地|地块", s)):
        return None
    if not text.isprintable() or len(text) > 200 or "SK-" in s:
        raise StopRun("请使用不含密钥的单行任务，最多 200 字。")
    if re.search(r"查看|盘点|检查|看看|有没有|哪些|是否|多少|了吗|了没|[?？]", s):
        return ProductionTask("survey")
    if re.fullmatch(r"继续(?:种植|播种|整地|锄地|清理|未完成的种植)[。！!]?", s):
        return ProductionTask("resume")

    # “已清理好的土地”限定可锄范围，不能因此额外授权清理。
    if re.search("锄|翻地", s):
        s = re.sub("已(?:经)?清理好的", "", s)
    if re.search("只|仅", s) and "播种" in s:
        s = re.sub("已(?:经)?锄好的", "", s)
    species = re.findall("防风草|羽衣甘蓝", s)
    seed = _SEEDS[species[0]] if len(species) == 1 else None
    s = re.sub(r"(?:防风草|羽衣甘蓝)(?:种子)?", "", s)
    actions = re.findall(_ACTION, s)
    if len(actions) != 1 or len(species) > 1:
        raise StopRun("请单独指定清理、锄地或一种作物的种植任务。")
    action = actions[0]
    only = bool(re.search("只|仅", s))
    extra = bool(re.search("再(?:种|播种)", s))
    if action == "清理":
        mode = "clear"
    elif action in ("锄", "锄地", "锄好", "翻地"):
        mode = "till"
    elif action == "播种" and only:
        mode, seed = "plant", seed or "472"
    else:
        mode = "grow"
        if (not seed and not extra) or (only and not re.search(r"(?:只|仅)在", s)):
            raise StopRun("完整种植请指定防风草或羽衣甘蓝，仅撒种请说“只播种”。")
    if (mode in ("clear", "till") and seed) or (mode != "grow" and "浇" in s):
        raise StopRun("种植、清理、锄地的操作限制冲突。")
    if mode == "grow" and "浇" in s:
        if s.index("浇") < s.index(action):
            raise StopRun("完整种植只支持先种后浇。")
        s = s.replace("先" + action, action)
    if extra:
        s = s.replace("再" + action, action)

    scopes = [key for key, pattern in _ROWS if re.search(pattern, s)]
    scope = scopes[0] if scopes else "all"
    for _, pattern in _ROWS:
        s = re.sub(pattern, "", s)
    ids = tuple(re.findall(r"[A-Z][0-9]+", s))
    counts = re.findall(_COUNT, s)
    if (len(scopes) > 1 or len(counts) > 1 or (ids and counts) or len(ids) != len(set(ids))
            or any(n not in _TILES or scope != "all" and n[0] != scope for n in ids)):
        raise StopRun("请指定一排、数量或逐一列出有效地块编号。")
    quantity = _number(counts[0]) if counts else len(ids) or None
    if quantity is not None and not 1 <= quantity <= {"all": 16, "A": 9, "B": 7}[scope]:
        raise StopRun("数量超出指定农田范围。")
    if mode == "grow" and not quantity and not scopes and not re.search("全部|所有|全田|整片|全都", s):
        raise StopRun("请明确种植数量、地块编号、行或全部可用土地。")
    if re.search(_SAVING, s) and re.search(_NEAR, s):
        raise StopRun("请在节省体力和少走路中指定一个优先项。")
    preference = "save_energy" if re.search(_SAVING, s) else "short_walk" if re.search(_NEAR, s) else "auto"

    # 仅消去已经支持的词；禁止把未知作物、否定词和附加动作误当作全田操作。
    rest = re.sub(rf"{_COUNT}|[A-Z][0-9]+|{_ACTION}|{_SAVING}|{_NEAR}|"
                  r"帮我|请|一下|把|给|将|在|只|仅|的|地块|土地|农田|田地|地|全部|全都|所有|"
                  r"全田|整片|可用|和|与|尽量|优先|[、，,。！!]", "", s)
    if mode == "clear":
        rest = rest.replace("杂物", "")
    if mode == "grow":
        rest = re.sub(r"(?:然后|并且|并|再)?浇(?:好)?水", "", rest)
    if rest:
        raise StopRun("无法确认生产范围或操作限制，请明确指定任务。")
    return ProductionTask(mode, seed, scope, quantity, ids, extra, preference)


SYSTEM = """你是实验农场的生产规划员。只在 candidates 中选择恰好 quantity 个不同编号。
以 quantity 为当前批次实际数量，用户原始任务的数量可能因资源不足或重规划而较大。
每格会执行 steps 的全部步骤。合计不可超过资源预算，至少保留 1 点体力。
save_energy 优先减少体力消耗，short_walk 优先少走路，balanced 综合考虑二者。
选择一条允许的路线。不要修改步骤、种子或发出操作指令。reason 用一句中文说明依据。"""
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
    if not farm.state.v5 or any(n not in _TILES or n not in farm.state.land or n in farm.unreachable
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
            "steps": steps, "tools": [TOOLS[k] for k in steps if k in TOOLS],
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
    system = SYSTEM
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
