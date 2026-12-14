"""模型每次选择一株。只有游戏回读证明状态变化后，才累计进度。"""

from dataclasses import asdict
from time import monotonic

from agent.llm.bailian import Bailian, Response
from agent.memory.task import TaskMemory
from agent.planning.single import parse, request_for
from agent.skills.watering import WateringHarness
from game.adapter import AdapterError, StarDojoAdapter
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun, Unreachable
from runtime.recorder import Recorder

MAX_CALLS = 10


class AgentRunner:
    def __init__(self, adapter: StarDojoAdapter, model: Bailian, recorder: Recorder):
        self.adapter = adapter
        self.model = model
        self.log = recorder
        self.skill = WateringHarness(adapter, recorder)

    def _observe(self, number: int, blocked: set[str]) -> Farm:
        raw = self.adapter.observe()
        state = inspect(raw)
        self.log.snapshot(raw, step=number, phase="planning")
        if not state.v2:
            raise StopRun("当前游戏未加载 V2 插件，请用实验启动器重启。")
        if state.busy or state.stamina < 3:
            raise StopRun("请等待角色空闲并检查体力。")
        state.can_slot()
        if state.water_left is None or state.water_left < 1:
            raise StopRun("水壶余量不足。")
        return Farm(state, frozenset(blocked))

    def run(self, task: str, *, preview: bool = False) -> list[str]:
        task = task.strip()
        if not task or len(task) > 200 or not task.isprintable() or "sk-" in task.lower():
            raise StopRun("请输入不含密钥、不超过 200 字的单行游戏任务。")
        self.log.record("task_start", mode="plan" if preview else "agent", task=task)
        print(f"[任务] {task}")
        start = monotonic()
        replies: list[Response] = []
        memory = None
        calls = 0
        try:
            for number in range(1, MAX_CALLS + 1):
                farm = self._observe(number, memory.unreachable if memory else set())
                if memory is None:
                    memory = TaskMemory(task, farm)
                candidates = memory.candidates(farm)
                if not candidates:
                    raise StopRun("没有可选的未浇水作物。")
                if memory.intent and len(candidates) + len(memory.completed) < memory.intent.quantity:
                    raise StopRun("指定范围的可达目标不足，不另浇范围外的作物。")
                print(f"[第 {number} 轮] 候选 {' '.join(candidates)}")
                request = request_for(task, farm, number, memory.completed, memory.intent, candidates)
                self.log.record("model_request", round=number, request=request)
                calls += 1
                response = self.model.complete(request)
                replies.append(response)
                self.log.record("model_response", round=number, **asdict(response))
                choice = parse(response, number, candidates)
                memory.accept(choice, farm)
                goal = farm.goal(choice.target)
                self.log.record("decision", round=number, **asdict(choice))
                print(f"[选择] {choice.target} {goal.tile} · {response.elapsed_ms} ms · {choice.reason}")
                remaining = choice.quantity - len(memory.completed)
                if farm.state.water_left < remaining or farm.state.stamina < remaining * 2 + 1:
                    raise StopRun("当前水量或体力不足以完成剩余目标。")
                if preview:
                    # 预览到此为止，绝不调用移动、转向、选工具或浇水。
                    finish(self.log, "preview", "仅预览下一步，游戏未操作。", [], calls, replies, start)
                    return []
                try:
                    after = self.skill.run(goal, expected=farm.state)
                except Unreachable:
                    # 只有四个相邻格都明确无法到达才交给模型重新选择，超时不走此分支。
                    memory.unreachable.add(choice.target)
                    self.log.record("unreachable", round=number, target=choice.target)
                    print(f"[反馈] {choice.target} 无法到达。")
                    continue
                memory.completed.append(choice.target)
                memory.candidates(Farm(after))  # 最后一株也要复核整片农场。
                self.log.record("progress", completed=memory.completed.copy(), quantity=choice.quantity)
                print(f"[进度] {len(memory.completed)}/{choice.quantity} · {' '.join(memory.completed)}")
                if len(memory.completed) == choice.quantity:
                    finish(self.log, "success", "目标已全部验证。", memory.completed, calls, replies, start)
                    return memory.completed
            raise StopRun(f"已达到 {MAX_CALLS} 次模型调用上限。")
        except (StopRun, AdapterError, KeyboardInterrupt) as exc:
            finish(self.log, "stopped", str(exc) or "用户中断", memory.completed if memory else [],
                   calls, replies, start)
            raise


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
