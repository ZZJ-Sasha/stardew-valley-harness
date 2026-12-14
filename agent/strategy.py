"""一次请求制定整批策略，程序负责核对边界、规划站位和逐株验收。"""

import json
from dataclasses import asdict, dataclass

from watering.evaluator import StopRun

from .model import MODEL, Response
from .tasks import STRATEGIES, Task
from .world import Farm

SYSTEM = """你是星露谷样例农田的浇水规划员。一次为整批作物规划，不发坐标或逐株指令。
只允许在 Farm 浇水。A 为上排，B 为下排，编号从左到右。遵守用户的行、数量和资源限制。
fixed 为指定边缘，middle 为中间，alternate 为隔株，ids 为点名，这些任务只补指定位置。
next 延续上一批，count 选择指定数量的干株，fill 处理范围内全部干株。quantity 为空表示没有指定株数。
限制字段复制 constraints，含总数和资源下限，不得按剩余株数改写。资源有限时程序会按预算截断。
strategy 为 auto 时，根据当前位置和未浇分布选路线。可就近 nearest_first、蛇形 snake、
从左到右 left_to_right 或从右到左 right_to_left。若方向已明确就沿用。
有 unreachable 时绕开它们，只安排剩下的合法目标。指令超出能力、相互矛盾或不安全时选 stop。
输出 action、scope、quantity、strategy、minimum_stamina、minimum_water、maximum_water 和一句简短中文 reason。"""


@dataclass(frozen=True)
class Strategy:
    strategy: str
    reason: str


def batch_request(text: str, task: Task, farm: Farm, completed: list[str],
                  remaining: list[str]) -> dict:
    limits = asdict(task)
    payload = {"task": text, "constraints": limits, "world": farm.describe(),
               "completed": completed.copy(), "eligible": remaining.copy()}
    # 模型只能在当前任务允许的策略里选择，不能放宽数量或资源边界。
    fields = {
        "action": {"type": "string", "enum": ["water_crops", "stop"]},
        "scope": {"type": "string", "enum": [task.scope]},
        "strategy": {"type": "string", "enum": list(STRATEGIES) if task.strategy == "auto"
                     else [task.strategy]},
        "reason": {"type": "string", "minLength": 1, "maxLength": 512},
    }
    for key in ("quantity", "minimum_stamina", "minimum_water", "maximum_water"):
        value = limits[key]
        fields[key] = {"type": "null"} if value is None else {"type": "integer", "const": value}
    return {
        "model": MODEL, "extra_body": {"enable_thinking": False},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "watering_strategy", "strict": True,
            "schema": {"type": "object", "properties": fields, "required": list(fields),
                       "additionalProperties": False}}},
    }


def read_strategy(response: Response, task: Task) -> Strategy:
    if response.finish_reason != "stop":
        raise StopRun("模型未完整返回批量策略。")
    try:
        data = json.loads(response.content)
    except (TypeError, ValueError, RecursionError) as exc:
        raise StopRun("模型策略不是有效的 JSON。") from exc
    keys = ("scope", "quantity", "minimum_stamina", "minimum_water", "maximum_water")
    if not isinstance(data, dict) or set(data) != {*keys, "action", "strategy", "reason"}:
        raise StopRun("模型策略字段不符合要求。")
    reason = data["reason"]
    if not isinstance(reason, str) or not reason.isprintable() or not reason.strip() or len(reason) > 512:
        raise StopRun("模型没有返回有效的策略说明。")
    if data["action"] == "stop":
        raise StopRun(f"模型建议停止。{reason}")
    # JSON 的 true 在 Python 中等于 1，比较值之前还需检查类型。
    for key in keys:
        expected = getattr(task, key)
        if type(data[key]) is not type(expected) or data[key] != expected:
            raise StopRun(f"模型改变了任务约束 {key}。")
    strategy = data["strategy"]
    if (data["action"] != "water_crops" or strategy not in STRATEGIES
            or task.strategy not in ("auto", strategy)):
        raise StopRun("模型返回了未授权的动作或路线。")
    return Strategy(strategy, reason)
