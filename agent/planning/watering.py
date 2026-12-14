"""一次请求制定整批策略，程序负责核对边界、规划站位和逐株验收。"""

import json
from dataclasses import asdict, dataclass

from agent.llm.bailian import MODEL, Response
from agent.llm.prompts import WATERING
from agent.tasks.watering import STRATEGIES, Task
from game.farm import Farm
from runtime.errors import StopRun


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
        "messages": [{"role": "system", "content": WATERING},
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
