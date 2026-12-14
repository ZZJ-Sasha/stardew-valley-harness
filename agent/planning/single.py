"""模型选目标，程序独立复核指令范围。模型不接触插件通信接口。"""

import json
import re
from dataclasses import asdict, dataclass

from agent.llm.bailian import MODEL, Response
from agent.llm.prompts import SINGLE
from game.farm import Farm
from runtime.errors import StopRun

ROWS = ("A", "B", "any")
PRIORITIES = ("left", "right", "nearest", "any")


def _bounds(text: str) -> tuple[list[str], list[str]]:
    """提取明确的行与方向，在请求前约束格式、在响应后再次核对。"""
    text = re.sub(r"\s+", "", text)
    rows = [row for row, pattern in (("A", r"上[面方边的]*[一1]?[排行]|第[一1][排行]|[Aa]排"),
                                    ("B", r"下[面方边的]*[一1]?[排行]|第[二2][排行]|[Bb]排"))
            if re.search(pattern, text)]
    priorities = [p for p, word in (("left", "左"), ("right", "右"), ("nearest", "近"))
                  if word in text]
    if not rows and "近" in text:
        rows = ["any"]
    return rows, priorities


@dataclass(frozen=True)
class Intent:
    quantity: int
    row: str
    priority: str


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
    quantity = locked.quantity if locked else _quantity(task)
    # 首轮提供农场全貌，不把本地验收答案预先塞给模型。
    data = {"task": task, "observation_id": number, "world": farm.describe(),
            "completed": completed.copy(), "locked": asdict(locked) if locked else None,
            "total": quantity, "remaining": quantity - len(completed), "candidates": candidates}
    rows, priorities = _bounds(task)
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


def _quantity(task: str) -> int:
    """数量是操作预算。先识别用户指定的上限，避免无效指令产生模型费用。"""
    text = re.sub(r"\s+", "", task)
    if "浇" not in text or re.search(r"禁止|取消|别浇|不|勿|除外|跳过|采收|收获|买|卖|播种|砍|镇上|最远", text):
        raise StopRun("暂时只支持单一的正向浇水任务，请明确数量和范围。")
    if re.search(r"[0-9一二两三四五六七八九十][.．点到至~～－—/-]|半|第(?![一二12][排行])", text):
        raise StopRun("只支持上、下两排和明确的整数数量。")
    counts = re.findall(r"([0-9零一二两三四五六七八九十百]+)(?:株|棵|颗|个|格)", text)
    numbers = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}
    numbers.update({str(i): i for i in range(1, 6)})
    if len(counts) != 1 or counts[0] not in numbers:
        raise StopRun("请明确指定 1～5 株作物，例如“浇上排最右三株”。")
    return numbers[counts[0]]


def check_instruction(task: str, intent: Intent) -> None:
    """模型即使输出合法 JSON，也不能改变用户给定的边界。"""
    if _quantity(task) != intent.quantity:
        raise StopRun("模型理解的数量与指令不符。")
    rows, priorities = _bounds(task)
    if (rows and rows != [intent.row]) or (priorities and priorities != [intent.priority]):
        raise StopRun("模型理解的排或方向与指令不符。")


def target_pool(initial: Farm, intent: Intent) -> list[str]:
    """以第一帧的行、列和距离确定范围，防止走路后‘最近’指向别处。"""
    crops = [c for c in initial.describe()["crops"]
             if intent.row == "any" or c["id"].startswith(intent.row)]
    if intent.priority == "nearest":
        crops.sort(key=lambda c: c["distance"])
    elif intent.priority in ("left", "right"):
        crops.sort(key=lambda c: c["position"][0], reverse=intent.priority == "right")
    if intent.priority != "any":
        # 明确指定的边界包含已湿格，重复执行不能把目标悄悄外移。
        crops = crops[:intent.quantity]
    eligible = [c["id"] for c in crops if not c["watered"]]
    if len(eligible) < intent.quantity:
        raise StopRun("指定范围内的干作物不足，可能已浇过水。")
    return eligible
