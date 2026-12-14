"""V3 任务循环。模型定策略，本地执行一批，只有明确不可达才重新规划。"""

from contextlib import closing
from dataclasses import asdict, replace
from time import monotonic

from agent.llm.bailian import Bailian, Response
from agent.memory.session import SessionMemory
from agent.memory.task import TaskMemory
from agent.routes import route
from agent.runner import finish
from agent.skills import SkillExecutor
from agent.strategy import batch_request, read_strategy
from agent.tasks.watering import Task, parse_task, targets
from game.adapter import AdapterError, StarDojoAdapter
from game.constants import WATER
from game.farm import Farm
from game.models import Observation
from game.observation import inspect
from runtime.errors import StopRun, Unreachable
from runtime.recorder import Recorder

MAX_PLANS = 3


def capacity(task: Task, state: Observation, used: int = 0) -> int:
    """当前样例的普通水壶每株消耗 2 体力、1 份水。保留量与总用量分别约束。"""
    by_energy = int((state.stamina - task.minimum_stamina) // 2)
    by_water = (state.water_left or 0) - task.minimum_water
    by_quota = 16 if task.maximum_water is None else task.maximum_water - used
    return max(0, min(by_energy, by_water, by_quota))


class BatchRunner:
    def __init__(self, adapter: StarDojoAdapter, model: Bailian | None, recorder: Recorder, *, offer=None):
        self.adapter = adapter
        self.model = model
        self.log = recorder
        self.offer = offer
        self.session = SessionMemory(recorder.directory.parent)
        self.executor = SkillExecutor(adapter, recorder)

    def _observe(self, phase: str) -> tuple[dict, Farm]:
        raw = self.adapter.observe()
        state = inspect(raw)
        if not state.v2 or state.busy:
            raise StopRun("请确认使用 V2 实验插件，并等待角色空闲。")
        self.log.snapshot(raw, phase=phase, step=len(self.done))
        return raw, Farm(state)

    def _survey(self, farm: Farm) -> None:
        wet = [c["id"] for c in farm.describe()["crops"] if c["watered"]]
        dry = list(farm.dry)
        self.log.record("survey", dry=dry, wet=wet, water_left=farm.state.water_left,
                        stamina=farm.state.stamina)
        print(f"[农场] 共 {len(wet)+len(dry)} 株，已浇 {len(wet)} 株，未浇 {len(dry)} 株")
        print(f"[未浇] {' '.join(dry) or '无'}")
        print(f"[资源] 水量 {farm.state.water_left}，体力 {farm.state.stamina:g}")

    def _plan(self, text: str, task: Task, farm: Farm, names: list[str]) -> str:
        self.log.check_stop()
        if self.calls >= MAX_PLANS:
            raise StopRun("已达 3 次规划上限。")
        request = batch_request(text, task, farm, self.done, names)
        self.calls += 1
        self.log.record("model_request", round=self.calls, request=request)
        if self.model is None:
            # 检查和重复提示都不用密钥，真正需要规划时才创建客户端。
            with closing(Bailian()) as client:
                response = client.complete(request)
        else:
            response = self.model.complete(request)
        self.replies.append(response)
        self.log.record("model_response", round=self.calls, **asdict(response))
        plan = read_strategy(response, task)
        self.log.record("strategy", round=self.calls, **asdict(plan))
        print(f"[策略] {plan.strategy} · {plan.reason}")
        return plan.strategy

    def run(self, text: str, *, preview: bool = False) -> list[str]:
        if not text.strip() or not text.isprintable() or len(text) > 200 or "sk-" in text.lower():
            raise StopRun("请使用不含密钥的单行中文任务，最多 200 字。")
        self.done: list[str] = []
        self.calls = 0
        self.replies: list[Response] = []
        start = monotonic()
        self.log.record("task_start", version=3, task=text, mode="plan" if preview else "agent")
        print(f"[任务] {text}")
        try:
            status, reason = self._run(text, preview)
        except (StopRun, AdapterError, KeyboardInterrupt) as exc:
            finish(self.log, "stopped", str(exc) or "用户中断", self.done, self.calls, self.replies, start)
            raise
        finish(self.log, status, reason, self.done, self.calls, self.replies, start)
        return self.done

    def _run(self, text: str, preview: bool) -> tuple[str, str]:
        task = parse_task(text)
        original_task = text
        raw, farm = self._observe("planning")
        if task.mode == "report":
            self._survey(farm)
            return "success", "已完成检查，没有发送动作。"
        if task.mode == "next":
            last = self.session.latest(raw)
            if last and last.get("version") == 4:
                # 收获记录不是浇水批次，不能将其当成旧版的续浇范围。
                last = None
            task = task.continuation(last["strategy"] if last else None)
            if last:
                print(f"[延续] {last['run_id']} · {task.scope} · {task.strategy}")
                self.log.record("resume", source=last["run_id"], strategy=last["strategy"])

        selected = targets(task, farm)
        if selected.satisfied:
            print(f"[已浇] {' '.join(selected.satisfied)}，不会重复浇水。")
        if not selected.dry:
            if not farm.dry:
                self._survey(farm)
                return "success", "整片农田已浇完。"
            # 全湿时由操作者决定能否扩大范围，不自动换排。
            print("[检查] 指定范围已经浇完。")
            new = self.offer(task, farm, self.log, preview=preview) if self.offer else None
            if new is None:
                return "choice", "本次未执行，保留原进度。"
            _, fresh = self._observe("after_choice")
            if fresh.state != farm.state:
                raise StopRun("选择期间农场状态已变化，请重新检查。")
            task = new
            text = f"用户已选择后续任务，按本次范围 {task.scope} 和数量 {task.quantity or '全部'} 浇水"
            selected = targets(task, farm)

        state = farm.state
        state.can_slot()
        limit = capacity(task, state)
        if not limit:
            raise StopRun("水量或体力已达到保留值，本次不执行。")
        # 未指定方向的数量任务让策略决定从哪侧开始，明确的格子和距离边界保持固定。
        pool = list(selected.dry)
        if task.mode == "count" and task.strategy == "auto":
            pool = list(targets(replace(task, quantity=None), farm).dry)
        self.log.record("scope", task=asdict(task), dry=pool, satisfied=list(selected.satisfied))
        strategy = self._plan(text, task, farm, pool)
        count = min(limit, len(selected.dry))
        order = route(farm, pool, strategy)[:count]
        self.log.record("route", targets=order.copy(), capacity=limit, round=self.calls)
        print(f"[路线] {' → '.join(order)} · 预计用水 {count}，消耗体力 {count*2}")
        if preview:
            return "preview", "仅预览整批计划，未发送动作。"

        memory = TaskMemory(text, farm, allowed=order.copy(), completed=self.done)
        self._execute(task, memory, order, state)
        if memory.unreachable:
            raise StopRun(f"以下目标不可达，未将整批计为成功：{sorted(memory.unreachable)}")
        final_raw, final = self._observe("batch_end")
        memory.verify_progress(final)
        if len(self.done) != count or state.water_left - final.state.water_left != count:
            raise StopRun("最终浇水数量或水量与预期不一致。")
        capped = len(selected.dry) > count
        if capped and not (task.minimum_stamina > 1 or task.minimum_water or task.maximum_water is not None):
            return "partial", f"可用资源不足，仅完成 {count} 株。"
        # 只保存整批成功后的真实末帧。查询、预览、未确认和失败均不覆盖成功任务。
        self.session.remember(final_raw, original_task, asdict(replace(task, strategy=strategy)),
                              self.done, self.log.directory.name)
        notice = "已达到本批资源预算。" if capped else ""
        return "success", f"已验证新浇 {count} 株，剩余干株 {len(final.dry)}。{notice}"

    def _execute(self, task: Task, memory: TaskMemory, order: list[str], state: Observation) -> None:
        while order:
            self.log.check_stop()
            if capacity(task, state, len(self.done)) < 1:
                raise StopRun("实时水量或体力已达到保留值。")
            name = order.pop(0)
            goal = memory.initial.goal(name)
            try:
                after = self.executor.perform(WATER, goal, state).after
            except Unreachable:
                # 四个站位全部明确失败才允许再次规划，不能把超时当成不可达。
                memory.unreachable.add(name)
                self.log.record("unreachable", target=name)
                if not order:
                    break
                _, current = self._observe("replan")
                memory.verify_progress(current)
                state = current.state
                blocked = Farm(state, frozenset(memory.unreachable))
                strategy = self._plan(memory.task, task, blocked, order)
                order = route(blocked, order, strategy)
                self.log.record("route", targets=order.copy(), round=self.calls)
                continue
            self.done.append(name)
            memory.verify_progress(Farm(after))
            if (after.water_left != state.water_left - 1 or after.stamina < task.minimum_stamina
                    or after.water_left < task.minimum_water):
                raise StopRun("真实资源消耗与预算不符。")
            state = after
            self.log.record("progress", completed=self.done.copy(), quantity=len(memory.allowed),
                            stamina=state.stamina, water_left=state.water_left)
            print(f"[进度] {len(self.done)}/{len(memory.allowed)} · {name} · 水 {state.water_left} · 体力 {state.stamina:g}")
