"""V4 以作物和技能为单位执行整批计划，逐步对照真实农场和背包。"""

from contextlib import closing
from dataclasses import asdict
from time import monotonic

from watering.adapter import AdapterError, StarDojoAdapter
from watering.evaluator import StopRun, inspect
from watering.policy import Unreachable
from watering.recorder import Recorder

from .batch import MAX_PLANS
from .care import CareTask, parse_care
from .care_plan import Plan, request, validate
from .model import Bailian, Response
from .runner import finish
from .skills import GRAB, SCYTHE, WATER, SkillExecutor, Unavailable
from .world import Farm

LABEL = {GRAB: "手摘", SCYTHE: "镰刀采收", WATER: "浇水"}


class CareRunner:
    def __init__(self, adapter: StarDojoAdapter, model: Bailian | None, log: Recorder):
        self.adapter, self.model, self.log = adapter, model, log
        self.executor = SkillExecutor(adapter, log)

    def observe(self, phase: str) -> tuple[dict, Farm]:
        raw = self.adapter.observe()
        state = inspect(raw)
        if not state.v4 or state.busy:
            raise StopRun("需要 V4 插件和已就绪的实验农场。")
        self.log.snapshot(raw, phase=phase, step=len(self.completed))
        return raw, Farm(state)

    def survey(self, farm: Farm) -> None:
        groups, state = farm.survey(), farm.state
        slots = state.bag.count(None)
        self.log.record("farm_survey", groups=groups, water_left=state.water_left, stamina=state.stamina,
                        free_slots=slots, scythe=state.scythe_slot() is not None, products=state.products())
        print(f"[农场] 16 格 · 成熟 {len(groups[GRAB])+len(groups[SCYTHE])} · 待浇 {len(groups[WATER])}"
              f" · 生长正常 {len(groups['healthy'])} · 空地 {len(groups['empty'])} · 枯死 {len(groups['dead'])}")
        for name, label in LABEL.items():
            print(f"[{label}] {' '.join(groups[name]) or '无'}")
        print(f"[资源] 水 {state.water_left} · 体力 {state.stamina:g} · 背包空位 {slots}"
              f" · {'有' if state.scythe_slot() is not None else '无'}镰刀")

    def skip(self, target: str, reason: str) -> None:
        item = dict(target=target, skill=self.pending.pop(target), reason=reason)
        self.skipped.append(item)
        self.log.record("skill_result", **item, result="skipped", inventory_delta={})
        print(f"[跳过] {target} · {reason}")

    def plan(self, text: str, task: CareTask, farm: Farm) -> Plan:
        if self.calls >= MAX_PLANS:
            raise StopRun("已达到三次规划上限。")
        req = request(text, task, farm, self.pending, self.completed, self.skipped)
        self.calls += 1
        self.log.record("model_request", round=self.calls, request=req)
        if self.model is None:
            with closing(Bailian()) as client:
                response = client.complete(req)
        else:
            response = self.model.complete(req)
        self.replies.append(response)
        self.log.record("model_response", round=self.calls, **asdict(response))
        plan = validate(response, task, farm, self.pending)
        self.log.record("care_plan", strategy=plan.order, route=plan.route, reason=plan.reason, steps=plan.steps)
        print(f"[策略] {plan.order} · {plan.route} · {plan.reason}")
        print("[顺序] " + " → ".join(LABEL[s["skill"]] + s["target"] for s in plan.steps))
        water = sum(s["skill"] == WATER for s in plan.steps)
        print(f"[预计] 水 {water} 份，浇水消耗 {2*water} 点体力。"
              f"工具需求：{'、'.join(label for name, label in ((SCYTHE, '镰刀'), (WATER, '水壶')) if name in self.pending.values()) or '手摘'}")
        return plan

    def run(self, text: str, *, preview: bool = False) -> list[dict]:
        if not text.strip() or not text.isprintable() or len(text) > 200 or "sk-" in text.lower():
            raise StopRun("请使用不含密钥的单行任务，最多 200 字。")
        self.completed: list[dict] = []
        self.skipped: list[dict] = []
        self.pending: dict[str, str] = {}
        self.calls = 0
        self.replies: list[Response] = []
        self.log.record("task_start", task=text, version=4, mode="plan" if preview else "agent")
        print(f"[任务] {text}")
        start = monotonic()
        status, reason = "stopped", "任务中断"
        try:
            status, reason = self._run(text, preview)
        except (StopRun, AdapterError, KeyboardInterrupt) as exc:
            reason = str(exc) or "用户中断"
            raise
        finally:
            # 包括未确认的当前动作，便于断连后查明最后一个执行边界。
            pending = [dict(target=n, skill=k) for n, k in self.pending.items()]
            finish(self.log, status, reason, self.completed, self.calls, self.replies, start,
                   skipped=self.skipped, pending=pending)
        return self.completed

    def _run(self, text: str, preview: bool) -> tuple[str, str]:
        task = parse_care(text)
        if task is None:
            raise StopRun("请明确指定收获或综合管理。")
        _, initial = self.observe("planning")
        self.survey(initial)
        if task.mode == "survey":
            return "success", "农场已检查，没有发送动作。"
        self.pending = task.jobs(initial)
        if not self.pending:
            return "success", "指定范围没有待办，无需操作。"

        # 初次盘点排除不可执行项，背包空间和水量还会在采收、浇水前再检查。
        for name, skill in list(self.pending.items()):
            goal = initial.goal(name, require_dry=skill == WATER)
            reason = self.executor.skills[skill].can_execute(initial.state, goal)
            if reason:
                self.skip(name, reason)
        if not self.pending:
            return "partial", "当前条件不允许执行待办。"

        current = initial
        while self.pending:
            plan = self.plan(text, task, current)
            if preview:
                return "preview", "仅展示计划，没有发送动作。"
            for step in plan.steps:
                skill, name = step["skill"], step["target"]
                goal = current.goal(name, require_dry=skill == WATER)
                try:
                    result = self.executor.perform(skill, goal, current.state)
                except Unavailable as exc:
                    self.skip(name, str(exc))
                    continue
                except Unreachable as exc:
                    self.skip(name, str(exc))
                    _, fresh = self.observe("replan")
                    if fresh.state != current.state:
                        raise StopRun("绕行前现场已改变，停止重新规划。")
                    current = fresh
                    break
                self.pending.pop(name)
                done = dict(target=name, skill=skill, result="success", inventory_delta=result.inventory_delta)
                self.completed.append(done)
                self.log.record("skill_result", **done, reason="游戏回读验证通过")
                print(f"[验证] {LABEL[skill]} {name} · {result.inventory_delta or '已浇水'}")
                current = Farm(result.after)

        # 独立核对整块田和全背包增量。不能用任务计数代替结果验证。
        final_raw, final = self.observe("care_end")
        self.verify_batch(initial, final)
        self.survey(final)
        if self.skipped:
            return "partial", f"完成 {len(self.completed)} 项，跳过 {len(self.skipped)} 项。"
        return "success", f"已验证全部 {len(self.completed)} 项。"

    def verify_batch(self, initial: Farm, final: Farm) -> None:
        expected = initial.state.crops.copy()
        products = initial.state.products()
        water = initial.state.water_left
        for item in self.completed:
            goal = initial.goal(item["target"], require_dry=False)
            if item["skill"] == WATER:
                expected[goal.tile] = (goal.seed, True)
                water -= 1
            else:
                del expected[goal.tile]
                for product, count in item["inventory_delta"].items():
                    products[product] += count
        if (final.state.save_id != initial.state.save_id or expected != final.state.crops
                or final.state.dead != initial.state.dead or final.state.products() != products
                or final.state.water_left != water):
            raise StopRun("整批作物、入袋数量或用水量不一致。")
