"""V4 以作物和技能为单位执行整批计划，逐步对照真实农场和背包。"""

import sys
from contextlib import closing
from dataclasses import asdict, replace
from time import monotonic

from watering.adapter import AdapterError, StarDojoAdapter
from watering.evaluator import StopRun, inspect
from watering.policy import Unreachable
from watering.recorder import Recorder

from .batch import MAX_PLANS
from .care import CareTask, parse_care
from .care_plan import Plan, request, validate
from .model import Bailian, Response
from .replay import format_plan, format_skill, format_work
from .runner import finish
from .session import SessionMemory
from .skills import GRAB, SCYTHE, WATER, SkillExecutor, Unavailable
from .world import Farm

LABEL = {GRAB: "手摘", SCYTHE: "镰刀采收", WATER: "浇水"}


class CareRunner:
    def __init__(self, adapter: StarDojoAdapter, model: Bailian | None, log: Recorder):
        self.adapter, self.model, self.log = adapter, model, log
        self.executor = SkillExecutor(adapter, log)
        self.session = SessionMemory(log.directory.parent)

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
        empty_label = "无作物" if state.v5 else "空地"
        self.log.record("farm_survey", groups=groups, water_left=state.water_left, stamina=state.stamina,
                        free_slots=slots, scythe=state.scythe_slot() is not None, products=state.products())
        print(f"[农场] 16 格 · 成熟 {len(groups[GRAB])+len(groups[SCYTHE])} · 待浇 {len(groups[WATER])}"
              f" · 生长正常 {len(groups['healthy'])} · {empty_label} {len(groups['empty'])} · 枯死 {len(groups['dead'])}")
        for name, label in LABEL.items():
            print(f"[{label}] {' '.join(groups[name]) or '无'}")
        water = "未携带水壶" if state.water_left == -1 else f"水 {state.water_left}"
        print(f"[资源] {water} · 体力 {state.stamina:g} · 背包空位 {slots}"
              f" · {'有' if state.scythe_slot() is not None else '无'}镰刀")
        if state.v5:
            from .production_runner import land_report
            message = land_report(farm)
            self.log.record("land_survey", message=message)
            print(message)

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
        print(format_plan(plan.order, plan.route, plan.reason, plan.steps))
        water = sum(s["skill"] == WATER for s in plan.steps)
        tools = [label for key, label in ((SCYTHE, "镰刀"), (WATER, "水壶")) if key in self.pending.values()]
        print(f"[预计] 水 {water} 份，浇水消耗 {2*water} 点体力。工具需求：{'、'.join(tools) or '手摘'}")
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
            if not preview and (self.completed or self.skipped or pending):
                print(format_work(self.completed, self.skipped, pending))
            finish(self.log, status, reason, self.completed, self.calls, self.replies, start,
                   skipped=self.skipped, pending=pending)
        return self.completed

    def _run(self, text: str, preview: bool) -> tuple[str, str]:
        task = parse_care(text)
        raw, initial = self.observe("planning")
        self.survey(initial)
        original = text
        if text.strip() == "继续" or text.strip().startswith(("再收获", "继续收获", "再采收", "继续采收")):
            last = self.session.latest(raw)
            if task and task.scope == "all" and not task.ids:
                if not last or last.get("version") != 4 or last["strategy"]["mode"] != "harvest":
                    raise StopRun("找不到匹配的采收记录，请明确指定本次采收范围。")
            if last and last.get("version") == 4:
                self.log.record("resume", source=last["run_id"], strategy=last["strategy"])
                print(f"[延续] {last['run_id']} · 上次完成 {len(last['completed'])} 格")
                if text.strip() == "继续":
                    new = self.choose_followup(initial, preview)
                    if new is None:
                        return "choice", "未选择新的任务，保留上次进度。"
                    task, text = new
                elif task and task.mode == "harvest" and last["strategy"]["mode"] == "harvest":
                    # “再收获下排的”用新范围，“继续收获”则沿用上一批的行和数量。
                    old = last["strategy"]
                    if task.scope == "all" and not task.ids:
                        if not old["quantity"] and old["scope"] == "all" and not old["seed"]:
                            raise StopRun("上一批没有可延续的明确范围，请指定目标。")
                        task = replace(task, scope=old["scope"], quantity=task.quantity or old["quantity"])
                    task = replace(task, seed=task.seed or old["seed"])
        if task is None:
            raise StopRun("请明确指定收获或综合管理。")
        if task.mode == "survey":
            return "success", "农场已检查，没有发送动作。"
        self.pending = task.jobs(initial)
        if task.quantity and len(self.pending) < task.quantity:
            raise StopRun(f"范围内只有 {len(self.pending)} 株可收，无法满足 {task.quantity} 株。")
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
                event = dict(**done, reason="已浇水" if skill == WATER else "已清空目标格并入袋")
                self.log.record("skill_result", **event)
                print(format_skill(event))
                current = Farm(result.after)

        # 独立核对整块田和全背包增量。不能用任务计数代替结果验证。
        final_raw, final = self.observe("care_end")
        self.verify_batch(initial, final)
        self.survey(final)
        if self.skipped:
            return "partial", f"完成 {len(self.completed)} 项，跳过 {len(self.skipped)} 项。"
        # 只有整批完成并核对过最后一帧，才允许下一条命令沿用本次策略。
        strategy = dict(mode=task.mode, scope=task.scope, quantity=task.quantity,
                        order=plan.order, route=plan.route, seed=task.seed)
        self.session.remember_care(final_raw, original, strategy, self.completed, self.log.directory.name)
        return "success", f"已验证全部 {len(self.completed)} 项。"

    def choose_followup(self, farm: Farm, preview: bool) -> tuple[CareTask, str] | None:
        # “继续”不能隐式扩大采收范围。非交互终端只打印选项。
        groups = farm.survey()
        options = []
        if groups[GRAB] or groups[SCYTHE]:
            options.append((CareTask("harvest", order="harvest_first"), "收获剩余成熟作物"))
        if groups[WATER]:
            options.append((CareTask("care", ids=tuple(groups[WATER])), "只给缺水幼苗浇水"))
        if len(options) > 1:
            options.append((CareTask("care"), "打理全部剩余作物"))
        labels = [label for _, label in options] + ["结束任务"]
        for i, label in enumerate(labels, 1):
            print(f"{i}. {label}")
        pick = None
        if options and not preview and sys.stdin is not None and sys.stdin.isatty():
            try:
                selection = input("请选择编号，回车退出 > ").strip()
                pick = next((i for i in range(1, len(labels)+1) if str(i) == selection), None)
            except EOFError:
                pass
        self.log.record("options", choices=labels, selected=pick)
        if not pick or pick > len(options):
            return None
        if self.observe("after_choice")[1].state != farm.state:
            raise StopRun("等待选择时游戏发生变化。")
        return options[pick-1]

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
