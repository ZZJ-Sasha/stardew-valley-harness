"""模型选目标，程序独立复核指令范围。模型不接触插件通信接口。"""

import json
from dataclasses import asdict, dataclass

from agent.llm.bailian import MODEL, Response
from agent.llm.prompts import SINGLE
from agent.tasks.watering import Intent, single_bounds, single_quantity
from game.farm import Farm
from runtime.errors import StopRun

ROWS = ("A", "B", "any")
PRIORITIES = ("left", "right", "nearest", "any")


@dataclass(frozen=True)
class Decision:
    observation_id: int
    action: str
    target: str
    quantity: int
    row: str
    priority: str
    reason: str

    @property
    def intent(self) -> Intent:
        return Intent(self.quantity, self.row, self.priority)


def request_for(task: str, farm: Farm, number: int, completed: list[str],
                locked: Intent | None, candidates: list[str]) -> dict:
    # 用户规定的是整轮数量。每次只选一株，避免模型把剩余数量写回总数。
    quantity = locked.quantity if locked else single_quantity(task)
    # 首轮提供农场全貌，不把本地验收答案预先塞给模型。
    data = {"task": task, "observation_id": number, "world": farm.describe(),
            "completed": completed.copy(), "locked": asdict(locked) if locked else None,
            "total": quantity, "remaining": quantity - len(completed), "candidates": candidates}
    rows, priorities = single_bounds(task)
    if locked:
        rows, priorities = [locked.row], [locked.priority]
    fields = {
        "observation_id": {"type": "integer", "const": number},
        "action": {"type": "string", "enum": ["water_crop", "stop"]},
        "target": {"type": "string", "enum": [*candidates, "NONE"]},
        "quantity": {"type": "integer", "const": quantity},
        "row": {"type": "string", "enum": rows or list(ROWS)},
        "priority": {"type": "string", "enum": priorities or list(PRIORITIES)},
        "reason": {"type": "string", "minLength": 1, "maxLength": 512},
    }
    return {
        "model": MODEL, "extra_body": {"enable_thinking": False},
        "messages": [{"role": "system", "content": SINGLE},
                     {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "water_decision", "strict": True,
            "schema": {"type": "object", "properties": fields,
                       "required": list(fields), "additionalProperties": False}}},
    }


def parse(response: Response, number: int, candidates: list[str]) -> Decision:
    if response.finish_reason != "stop":
        raise StopRun("模型回答被截断或未正常结束。")
    try:
        choice = Decision(**json.loads(response.content))
    except (TypeError, ValueError, RecursionError) as exc:
        raise StopRun("模型没有返回规定的 JSON 决策。") from exc
    # 严格输出能约束格式，仍需本地核对轮次和实时可选的作物。
    if (type(choice.observation_id) is not int or choice.observation_id != number
            or type(choice.quantity) is not int or choice.row not in ROWS
            or choice.priority not in PRIORITIES):
        raise StopRun("模型返回的任务参数或观察编号无效。")
    # 理由只供用户回看，独立检查文本，不能用它替代动作和范围校验。
    if (not isinstance(choice.reason, str) or not choice.reason.isprintable()
            or not choice.reason.strip() or len(choice.reason) > 512):
        raise StopRun("模型的选择理由不是有效的单行文本。")
    if choice.action == "stop" and choice.target == "NONE":
        raise StopRun(f"模型建议停止。{choice.reason}")
    if (choice.action != "water_crop" or choice.target not in candidates
            or not 1 <= choice.quantity <= 5):
        raise StopRun("模型返回非法目标、数量或操作。")
    return choice
