"""各执行器共用的规划上限与任务统计。"""

from time import monotonic

from agent.llm.bailian import Response
from runtime.recorder import Recorder

MAX_PLANS = 3


def finish(log: Recorder, status: str, reason: str, completed: list, calls: int,
           replies: list[Response], start: float, **details) -> None:
    # 未收到用量（例如网络超时）时，不能把未知费用记成 0。
    def total(field: str):
        values = [getattr(reply, field) for reply in replies]
        return sum(values) if calls == len(replies) and None not in values else None

    elapsed = round((monotonic() - start) * 1000)
    cost = total("cost_yuan")
    cost = round(cost, 8) if cost is not None else None
    inputs, outputs = total("input_tokens"), total("output_tokens")
    log.record("task_end", status=status, reason=reason, completed=completed, calls=calls,
               elapsed_ms=elapsed, input_tokens=inputs, output_tokens=outputs, cost_yuan=cost, **details)
    tokens = f"输入 {inputs} / 输出 {outputs}" if inputs is not None and outputs is not None else "未知"
    price = f"{cost:.8f} 元" if cost is not None else "未知"
    print(f"[统计] {calls} 次调用 · 总耗时 {elapsed} ms · Token {tokens} · 估算 {price}")
    if status != "stopped":
        print(f"[结果] {reason}")
