"""逐格执行生产任务。模型选择范围内的地块，技能依赖只由本地生成。"""

from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from time import monotonic

from agent.batch import MAX_PLANS
from agent.llm.bailian import Bailian, Response
from agent.production_memory import Checkpoint, ProductionMemory
from agent.production_plan import request, validate
from agent.runner import finish
from agent.skills import SkillExecutor, Unavailable
from agent.tasks.production import ProductionTask, cost, max_batch, parse_production, unavailable
from game.adapter import AdapterError, StarDojoAdapter
from game.constants import PLANT, WATER
from game.farm import Farm
from game.models import Goal, Observation
from game.observation import inspect
from runtime.errors import StopRun, Unreachable
from runtime.recorder import Recorder

LABELS = {"clear_weeds": "清杂草", "clear_twig": "清树枝", "clear_stone": "清石块",
          "till_soil": "锄地", PLANT: "播种", WATER: "浇水"}
ITEMS = {"472": "防风草种子", "477": "羽衣甘蓝种子", "388": "木材", "390": "石头",
         "771": "纤维", "770": "混合种子"}
STRATEGIES = {"save_energy": "节省体力", "short_walk": "少走路", "balanced": "兼顾距离和体力"}
ROUTES = {"nearest_first": "就近", "snake": "蛇形", "left_to_right": "从左往右",
          "right_to_left": "从右往左"}


def land_report(farm: Farm) -> str:
    state = farm.state
    kinds = {"weeds": "杂草", "twig": "小树枝", "stone": "小石块"}
    counts = Counter()
    for t in state.land.values():
        if t.seed_id:
            counts["已有作物"] += 1
        elif t.tillable:
            counts["裸地"] += 1
        elif t.plantable:
            counts["已锄湿地" if t.watered else "已锄干地"] += 1
        else:
            counts[kinds.get(t.obstacle, "不可用")] += 1
    seeds = state.seeds()
    return ("[土地] " + " · ".join(f"{k} {n} 格" for k, n in counts.items())
            + f"\n[可生产] {len(ProductionTask('grow', '472').jobs(farm))} 格"
            + f" · 防风草种子 {seeds['472']} 颗 · 羽衣甘蓝种子 {seeds['477']} 颗"
            + f" · 水 {state.water_left} · 体力 {state.stamina:g}")


def remaining(cp: Checkpoint) -> dict[str, list[str]]:
    return {n: steps[len(cp.done[n]):] for n, steps in cp.steps.items() if cp.done[n] != steps}


def describe(steps: dict[str, list[str]]) -> str:
    return "\n".join(f"[地块] {n} · " + " → ".join(LABELS[s] for s in chain) for n, chain in steps.items())


class ProductionRunner:
    version = 5

    def __init__(self, adapter: StarDojoAdapter, model: Bailian | None, log: Recorder):
        self.adapter, self.model, self.log = adapter, model, log
        self.executor = SkillExecutor(adapter, log)
        self.memory = ProductionMemory(log.directory.parent)

    def observe(self, phase: str) -> tuple[dict, Farm]:
        raw = self.adapter.observe()
        state = inspect(raw)
        if not state.v5 or state.busy or state.drops_pending:
            raise StopRun("请载入 Agent V5，等待角色空闲和掉落物稳定。")
        self.log.snapshot(raw, phase=phase, step=len(self.completed))
        return raw, Farm(state)

    def report(self, kind: str, message: str, **fields):
        self.log.record(kind, message=message, **fields)
        print(message)

    def plan(self, text, task, farm, jobs, count, *, incoming=0) -> dict[str, list[str]]:
        self.log.check_stop()
        req = request(text, task, farm, jobs, count, incoming=incoming)
        self.calls += 1
        self.log.record("model_request", round=self.calls, request=req)
        if self.model is None:
            with closing(Bailian()) as client:
                response = client.complete(req)
        else:
            response = self.model.complete(req)
        self.replies.append(response)
        self.log.record("model_response", round=self.calls, **asdict(response))
        plan = validate(response, task, farm, jobs, count, incoming=incoming)
        selected = {name: jobs[name] for name in plan.targets}
        steps = [s for chain in selected.values() for s in chain]
        self.report("production_plan", f"[策略] {STRATEGIES[plan.strategy]} · {ROUTES[plan.route]} · {plan.reason}\n"
                    + describe(selected) + f"\n[预计] 种子 {steps.count(PLANT)} 颗 · 水 {steps.count(WATER)} 份"
                    + f" · 体力 {cost(steps)} 点", **asdict(plan), steps=selected)
        return selected

    def run(self, text: str, *, preview: bool = False) -> list[dict]:
        if not text.strip() or not text.isprintable() or len(text) > 200 or "sk-" in text.lower():
            raise StopRun("请使用不含密钥的单行任务，最多 200 字。")
        self.completed: list[dict] = []
        self.skipped: list[dict] = []
        self.cp: Checkpoint | None = None
        self.calls = 0
        self.replies: list[Response] = []
        self.log.record("task_start", task=text, version=self.version, mode="plan" if preview else "agent")
        start, status, reason = monotonic(), "stopped", "任务中断"
        print(f"[任务] {text}")
        try:
            status, reason = self._run(text, preview)
        except (StopRun, AdapterError, KeyboardInterrupt) as exc:
            reason = str(exc) or "用户中断"
            raise
        finally:
            todo = remaining(self.cp) if self.cp and not preview else {}
            pending = [dict(target=n, skill=s) for n, chain in todo.items() for s in chain]
            finish(self.log, status, reason, self.completed, self.calls, self.replies, start,
                   skipped=self.skipped, pending=pending, production=True)
        return self.completed

    def _run(self, text, preview):
        raw, farm = self.observe("production_start")
        self.report("land_survey", land_report(farm))
        task = ProductionTask("resume") if text.strip() == "继续" else parse_production(text)
        if not task:
            raise StopRun("请指定生产任务。")
        if task.mode == "survey":
            self.survey_progress(raw)
            return "success", "已检查土地，未操作游戏。"
        previous = self.memory.previous_text(raw, require_confirmed=True)
        if task.mode == "resume" or (not task.extra and previous and parse_production(previous) == task):
            cp = self.memory.latest(raw)
            if cp is None:
                raise StopRun("本次读档没有可核实的生产任务，请重新指定任务。")
            if task.mode == "resume" and text.strip() != "继续":
                requested = "".join(text.split()).rstrip("。！!")
                if requested not in {"grow": ("继续种植", "继续未完成的种植"),
                                     "plant": ("继续播种",), "clear": ("继续清理",),
                                     "till": ("继续整地", "继续锄地")}[cp.task.mode]:
                    raise StopRun("续作指令与原批次的生产任务不一致。")
            self.cp = cp
            todo = remaining(cp)
            self.report("production_resume", f"[上批] {cp.run_id} · 锁定 {' '.join(cp.steps)}"
                        + ("\n" + describe(todo) if todo else ""), source=cp.run_id, remaining=todo,
                        resolved=len(cp.steps) - len(todo), expected=cp.expected)
            if not todo:
                if len(cp.steps) < cp.expected:
                    return "partial", f"原批次完成 {len(cp.steps)}/{cp.expected} 格，其他地块请另行指定。"
                return "success", f"原批次 {cp.expected} 格均已核实，无需操作。"
            if preview:
                return "preview", "仅展示上批剩余步骤，没有发送动作。"
            return self.execute(raw, farm)
        if task.extra and not task.seed:
            last = self.memory.latest(raw)
            if not last or not last.task.seed:
                raise StopRun("没有可沿用的品种，请指定防风草或羽衣甘蓝。")
            task = replace(task, seed=last.task.seed)
        jobs = task.jobs(farm)
        expected = task.quantity or len(jobs)
        count = max_batch(farm.state, jobs, task.seed, expected)
        if count < expected:
            self.shortage(task, farm.state, jobs, expected, count)
        if not count:
            return ("partial", "没有足够的可用土地或资源。") if expected else ("success", "没有待办。")
        selected = self.plan(text, task, farm, jobs, count)
        # 点名或整片任务的范围已经确定。当前缺工具的目标仍保留在原批次，之后可按原地块续作。
        if count < len(jobs) <= expected:
            selected.update({n: steps for n, steps in jobs.items() if n not in selected})
        self.cp = Checkpoint(text, task, selected, {n: [] for n in selected}, self.log.directory.name, expected)
        if preview:
            return "preview", "仅展示计划，没有发送动作。"
        raw, current = self.observe("production_locked")
        if current.state != farm.state:
            raise StopRun("模型规划期间农场已改变，未开始生产。")
        self.log.check_stop()
        self.memory.save(raw, self.cp)
        return self.execute(raw, farm)

    def survey_progress(self, raw):
        try:
            cp = self.memory.latest(raw)
        except StopRun as exc:
            self.report("production_resume", f"[上批] {exc}")
            return
        if cp is None:
            self.report("production_resume", "[上批] 本局尚未记录生产进度。")
            return
        todo = remaining(cp)
        self.report("production_resume", f"[上批] 已完成 {len(cp.steps)-len(todo)}/{cp.expected} 格"
                    + ("\n" + describe(todo) if todo else ""), source=cp.run_id, remaining=todo)

    def shortage(self, task, state, jobs, expected, count):
        reasons = set()
        for n, steps in jobs.items():
            reason = unavailable(state, steps, task.seed)
            if reason:
                reasons.add(f"{n} {reason}")
        if len(jobs) < expected:
            reasons.add(f"可用土地仅 {len(jobs)} 格")
        if count < min(expected, len(jobs)):
            budget = unavailable(state, [s for chain in jobs.values() for s in chain], task.seed)
            if budget:
                reasons.add(budget)
        self.report("production_limit", f"[缺口] 需要 {expected} 格，可完成 {count} 格 · "
                    + "，".join(sorted(reasons)), expected=expected, feasible=count)

    def execute(self, raw, initial):
        cp, state = self.cp, initial.state
        todo = remaining(cp)
        while todo:
            name = next(iter(todo))
            chain = todo.pop(name)
            goal = Goal(state.land[name].position, cp.task.seed or "")
            for index, skill in enumerate(chain):
                reason = unavailable(state, chain[index:], cp.task.seed)
                try:
                    if reason:
                        raise Unavailable(reason)
                    # 即使进程在发包后被终止，下一次也不会沿用旧记录重发未核实的动作。
                    self.log.check_stop()
                    self.memory.save(raw, cp, uncertain=True)
                    result = self.executor.perform(skill, goal, state)
                except (Unavailable, Unreachable) as exc:
                    self.memory.save(raw, cp)
                    self.skipped.append(dict(target=name, skill=skill, reason=str(exc)))
                    self.report("production_skip", f"[跳过] {name} · {exc}")
                    if isinstance(exc, Unreachable) and todo and self.calls < MAX_PLANS:
                        raw, fresh = self.observe("production_replan")
                        if fresh.state != state:
                            raise StopRun("重排路线前现场已变化。")
                        if max_batch(state, todo, cp.task.seed) == len(todo):
                            todo = self.plan(cp.text, cp.task, fresh, todo, len(todo))
                    break

                # 验证完成后再次读取稳定帧。每格的后续步骤只能从该帧继续。
                raw, fresh = self.observe("production_verified")
                if fresh.state != result.after or fresh.state.stamina < 1:
                    raise StopRun("步骤回读与已核验结果不一致，停止后续生产。")
                state = fresh.state
                cp.done[name].append(skill)
                self.memory.save(raw, cp)
                done = dict(target=name, skill=skill, result="success", inventory_delta=result.inventory_delta)
                self.completed.append(done)
                delta = "".join(f" · {ITEMS.get(k, k)} {v:+d}" for k, v in result.inventory_delta.items())
                self.report("production_step", f"[验证] {name} · {LABELS[skill]} · 体力 {state.stamina:g}{delta}",
                            resolved=len(cp.steps) - len(remaining(cp)), expected=cp.expected, **done)
            print(f"[进度] 已完成 {len(cp.steps) - len(remaining(cp))}/{cp.expected} 格")

        _, final = self.observe("production_end")
        if state != final.state:
            raise StopRun("最后一次验证后现场发生变化。")
        self.verify(initial.state, state)
        resolved = len(cp.steps) - len(remaining(cp))
        stats = Counter(d["skill"] for d in self.completed)
        seeds, final_seeds = initial.state.seeds(), state.seeds()
        changes = " · ".join(f"{ITEMS[k]} {qty} → {final_seeds[k]}" for k, qty in seeds.items())
        self.report("production_report", "[生产报告] " + " · ".join(
            f"{label} {stats[skill]} 格" for skill, label in LABELS.items())
            + f"\n[资源] {changes}"
            + f" · 水 {initial.state.water_left} → {state.water_left}"
            + f" · 体力 {initial.state.stamina:g} → {state.stamina:g}", counts=stats,
            seeds_before=seeds, seeds_after=final_seeds, resolved=resolved, expected=cp.expected)
        return ("success" if resolved == cp.expected else "partial",
                f"生产完成 {resolved}/{cp.expected} 格，未完成 {cp.expected-resolved} 格。")

    def verify(self, before: Observation, after: Observation):
        # 整批独立复核实际净消耗和非目标格，不能只看技能成功次数。
        seeds = before.seeds()
        watered = 0
        affected = set()
        for step in self.completed:
            name, skill = step["target"], step["skill"]
            affected.add(name)
            if skill == PLANT:
                seeds[self.cp.task.seed] -= 1
            watered += skill == WATER
        if (before.load_id != after.load_id or after.seeds() != seeds
                or before.water_left - watered != after.water_left
                or any(before.land[n] != after.land[n] for n in before.land.keys() - affected)):
            raise StopRun("生产结束后种子、水量或非目标地块校验失败。")
        for name, done in self.cp.done.items():
            tile = after.land[name]
            if (PLANT in done and tile.seed_id != self.cp.task.seed
                    or WATER in done and not tile.watered):
                raise StopRun(f"{name} 未达到预期种植状态。")
