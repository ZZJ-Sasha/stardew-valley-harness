"""V6 任务调度：锁定地块、按缺口购物、原路返回，再复用逐格生产。"""

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from agent.journey_memory import Journey, JourneyMemory, field_signature, resources
from agent.navigation import Travel, route
from agent.production_memory import Checkpoint
from agent.production_runner import ITEMS, ProductionRunner, describe, land_report, remaining
from agent.tasks.journey import Budget, JourneyTask, budget, parse_journey
from agent.tasks.production import unavailable
from game.farm import Farm
from game.observation import inspect
from game.world import CLOSE, OPEN, World, inspect_world
from runtime.errors import StopRun


@dataclass(frozen=True)
class JourneyAnalysis:
    request: JourneyTask
    task: JourneyTask
    previous: Journey | None
    resume: bool
    budget: Budget | None
    world: World
    farm: Farm | None

    @property
    def payable(self) -> int:
        if self.resume:
            trip = self.previous
            return (trip.purchase - trip.bought) * trip.price
        return self.budget.purchase * self.budget.price if self.budget else 0


def analyze_journey(text: str, raw: dict, root: Path) -> JourneyAnalysis:
    """预核算与执行共用。先核对同局记录和原始意图，再核算新一批的支出。"""
    request = parse_journey(text)
    world = inspect_world(raw)
    farm = Farm(inspect(raw)) if world.location == "Farm" else None
    if farm and farm.state.drops_pending:
        raise StopRun("请等待农场掉落物稳定。")
    if request.mode == "survey":
        return JourneyAnalysis(request, request, None, False, None, world, farm)

    previous = JourneyMemory(root).latest(raw)
    same = previous and parse_journey(previous.text) == request
    if request.mode == "resume" or same and (not request.extra or previous.phase != "done"):
        if not previous:
            raise StopRun("本次读档没有可核实的行程，请重新指定任务。")
        previous.check(raw)
        if request.mode == "resume":
            _check_resume(text, previous)
        task = parse_journey(previous.text)
        if task.extra and not task.seed:
            task = _with_previous_seed(task, previous)
        return JourneyAnalysis(request, task, previous, True, None, world, farm)

    if previous and previous.phase != "done" and request.mode != "returning":
        raise StopRun("本局还有未完成的行程，请先输入“继续”或“回农场”结束外出。")
    if previous and previous.destination:
        previous.check(raw)
    if request.production and not farm:
        raise StopRun("新种植任务需要先观察土地，请先回农场。")
    task = request
    if task.extra and not task.seed:
        task = _with_previous_seed(task, previous)
        previous.check(raw)
    return JourneyAnalysis(request, task, previous, False, budget(task, world, farm), world, farm)


def _with_previous_seed(task: JourneyTask, previous: Journey | None) -> JourneyTask:
    if not previous or not previous.seed:
        raise StopRun("没有可沿用的品种，请指定防风草或羽衣甘蓝。")
    production = replace(task.production, seed=previous.seed) if task.production else None
    return replace(task, seed=previous.seed, production=production)


class JourneyRunner(ProductionRunner):
    version = 6

    def __init__(self, adapter, model, log, *, authorize: Callable[[JourneyAnalysis], int | None] | None = None):
        super().__init__(adapter, model, log)
        self.memory = JourneyMemory(log.directory.parent)
        self.authorize = authorize

    def _read(self, phase):
        raw = self.adapter.observe()
        world = inspect_world(raw)
        self.log.snapshot(raw, phase=phase, step=len(self.completed))
        return raw, world

    def _run(self, text, preview):
        raw = self.adapter.observe()
        analysis = analyze_journey(text, raw, self.log.directory.parent)
        self.log.snapshot(raw, phase="journey_start", step=0)
        world, farm, task = analysis.world, analysis.farm, analysis.task
        shop = "尚未开门" if world.time < OPEN else "已过营业时间" if world.time >= CLOSE else "营业时段"
        self.report("journey_step", f"[观察] {world.location} {world.position} · "
                    f"{world.time//100:02}:{world.time%100:02} · {world.money} G · 皮埃尔杂货店{shop}"
                    f"\n[背包] 防风草种子 {world.seeds['472']} 颗 · 羽衣甘蓝种子 {world.seeds['477']} 颗")
        if farm:
            self.report("land_survey", land_report(farm))

        if task.mode == "survey":
            try:
                previous = self.memory.latest(raw)
                if previous:
                    previous.check(raw)
                    self._progress(previous)
                else:
                    self.report("journey_step", "[行程] 本局没有采购或生产记录。")
            except StopRun as exc:
                self.report("journey_step", f"[行程] {exc}")
            return "success", "已检查当前状态，未操作游戏。"

        plan = analysis.budget
        if self.authorize is not None and not preview:
            # 面板限额仅作用于本次预算。原文、任务身份及已经锁定的续作步骤保持不变。
            approval = self.authorize(analysis)
            if approval is None:
                if analysis.payable:
                    raise StopRun("请先确认本次采购金额。")
                approval = 0
            if type(approval) is not int or approval < 0:
                raise StopRun("请重新确认本次采购金额。")
            if analysis.resume:
                if analysis.payable > approval:
                    raise StopRun("继续行程前需确认剩余采购金额。")
            else:
                plan = budget(replace(task, cap=min(plan.limit, approval)), world, farm)
        self.log.check_stop()
        if analysis.resume:
            previous = analysis.previous
            self._progress(previous)
            self.cp = previous.production
            if previous.phase == "done":
                return self._result(previous, task)
            if preview:
                return "preview", "仅预览上次行程，无游戏动作。"
            self.memory.current = previous
            if previous.destination:
                # 中断发生在移动回执之前。只确认稳定帧落在原地或已授权的终点，再从实地重新规划路线。
                self._track(raw)
        else:
            trip = self._plan_trip(text, task, raw, world, farm, plan)
            if trip is None:
                return "partial", "没有可执行的地块或采购额度，未操作角色。"
            if preview:
                return "preview", "仅预览行程，没有发送游戏动作。"
            # 模型规划可能耗时。发起行程前再次验证现场，排除菜单、读档或金币变化。
            raw, fresh = self._read("journey_locked")
            if fresh != replace(world, time=fresh.time) or fresh.time < world.time:
                raise StopRun("规划期间角色状态或资产已变化。")
            if farm and self.authorize is not None and inspect(raw) != farm.state:
                raise StopRun("规划期间农田已变化，请重新检查。")
            if (trip.purchase or task.mode == "outbound") and fresh.time >= CLOSE:
                raise StopRun("已过营业时间，本次不再出门采购。")
            self.log.check_stop()
            self.memory.current = trip
            self._track(raw)
        return self._travel(raw, task)

    def _progress(self, trip: Journey):
        labels = {"outbound": "前往商店", "shopping": "购买种子", "returning": "回农场",
                  "production": "农田生产", "done": "已结束"}
        todo = remaining(trip.production) if trip.production else {}
        self.report("journey_step", f"[上批] {trip.run_id} · {labels[trip.phase]} · "
                    f"已购 {trip.bought}/{trip.purchase} 颗 · 待办 {len(todo)} 格"
                    + ("\n" + describe(todo) if todo else ""),
                    source=trip.run_id, phase=trip.phase, remaining=todo)
        self._confirmed(trip)

    def _track(self, raw: dict) -> None:
        self.memory.track(raw)
        self._confirmed(self.memory.current)

    def _confirmed(self, trip: Journey):
        """交易或阶段检查点落盘后，发布整段行程的累计值。"""
        cp = trip.production
        resolved = len(cp.steps) - len(remaining(cp)) if cp else 0
        self.log.record("journey_progress", source=trip.run_id, phase=trip.phase,
                        bought=trip.bought, purchase=trip.purchase, spent=trip.bought * trip.price,
                        price=trip.price, seed=trip.seed, location=trip.location, clock=trip.clock,
                        resolved=resolved, expected=cp.expected if cp else 0,
                        message=f"[行程进度] {trip.location} · 已购 {trip.bought}/{trip.purchase} 颗 · 已完成 {resolved} 格")

    def _plan_trip(self, text, task, raw, world, farm, plan: Budget):
        if plan.reason:
            self.report("production_limit", f"[缺口] 需要 {plan.expected}，可完成 {plan.feasible} · {plan.reason}",
                        expected=plan.expected, feasible=plan.feasible)
        if (task.production or task.buy) and not plan.feasible:
            return None
        if task.production:
            selected = self.plan(text, task.production, farm, task.production.jobs(farm),
                                 plan.feasible, incoming=plan.purchase)
            self.cp = Checkpoint(text, task.production, selected, {n: [] for n in selected},
                                 self.log.directory.name, plan.expected)
        outbound, returning = [], []
        if plan.purchase or task.mode == "outbound":
            outbound = route(world.location, "SeedShop")
            if task.mode in ("produce", "buy_return"):
                returning = route("SeedShop", "Farm")
        elif task.mode == "returning":
            returning = route(world.location, "Farm")
        phase = "outbound" if outbound else "returning" if returning else "production"
        lines = []
        if task.seed:
            spend = plan.price * plan.purchase
            lines.append(f"[采购] {ITEMS[task.seed]} {plan.purchase} 颗 · 预计花费 {spend} G"
                         f" · 余额 {world.money} → {world.money-spend} G")
        if outbound:
            lines.append("[去程] " + " → ".join(outbound))
            if world.time < OPEN:
                lines.append("[营业] 提前抵达将在店外等到 09:00。")
        if returning:
            lines.append("[返程] " + " → ".join(returning))
        self.report("journey_plan", "\n".join(lines) or "[计划] 在农场直接生产，无需采购。",
                    purchase=plan.purchase, price=plan.price, budget=plan.limit, seed=task.seed,
                    outbound=outbound, returning=returning)
        return Journey(text, self.log.directory.name, world.load_id, phase, world.location, world.time,
                       world.money, world.seeds, task.seed, plan.purchase, plan.price, resources(raw),
                       field_signature(farm.state) if self.cp else "", self.cp)

    def _travel(self, raw: dict, task: JourneyTask):
        trip = self.memory.current
        travel = Travel(self.adapter, self.log, initial=raw)
        if trip.phase == "outbound":
            raw = travel.go("SeedShop", on_arrive=self._track, on_depart=self.memory.depart)
            trip.phase = "shopping" if trip.purchase else "done"
            self._track(raw)
        if trip.phase == "shopping":
            if trip.bought < trip.purchase:
                self.log.check_stop()
                raw = travel.open_shop()
            while trip.bought < trip.purchase:
                shop = inspect_world(raw)
                if (not shop.shop or not OPEN <= shop.time < CLOSE
                        or shop.prices[trip.seed] != trip.price or shop.money < trip.price
                        or not shop.capacity(trip.seed)):
                    raise StopRun("实际报价、营业时间、金币或背包与计划不符，已停止采购。")
                raw = travel.buy_one(trip.seed, trip.price,
                                     before_send=lambda frame: self.memory.track(frame, uncertain=True))
                trip.bought += 1
                self._track(raw)
            self.log.check_stop()
            raw = travel.close_shop()
            trip.phase = "done" if task.mode == "buy" else "returning"
            self._track(raw)
        if trip.phase == "returning":
            self.log.check_stop()
            if inspect_world(raw).shop:
                raw = travel.close_shop()
            raw = travel.go("Farm", on_arrive=self._track, on_depart=self.memory.depart)
            trip.phase = "production" if self.cp else "done"
            self._track(raw)
        if trip.phase == "production":
            trip.check(raw)
            farm = Farm(inspect(raw))
            # 仅在回到农场且实有资源足以完成锁定地块后才允许进入生产。
            steps = [step for chain in remaining(self.cp).values() for step in chain]
            issue = unavailable(farm.state, steps, trip.seed)
            if issue:
                raise StopRun(f"返场后{issue}，不能继续原计划。")
            if steps:
                self.execute(raw, farm)
                raw, _ = self._read("journey_end")
                trip.check(raw)
            if not remaining(self.cp):
                trip.phase = "done"
                self._track(raw)
        world = inspect_world(raw)
        self.report("journey_report", f"[行程报告] 切图 {trip.crossings} 次 · 已购 {trip.bought} 颗 · "
                    f"金币 {trip.money} → {world.money} G · 位置 {world.location}",
                    money_before=trip.money, money_after=world.money, seeds_before=trip.seeds,
                    seeds_after=world.seeds, bought=trip.bought, spent=trip.money-world.money,
                    location=world.location, crossings=trip.crossings)
        return self._result(trip, task)

    @staticmethod
    def _result(trip, task):
        if trip.production:
            cp = trip.production
            resolved = len(cp.steps) - len(remaining(cp))
            if resolved != cp.expected:
                return "partial", f"生产完成 {resolved}/{cp.expected} 格，仍差 {cp.expected-resolved} 格。"
        if task.buy and trip.bought != task.buy:
            return "partial", f"采购完成 {trip.bought}/{task.buy} 颗，仍差 {task.buy-trip.bought} 颗。"
        return "success", "行程和资源已核实，任务完成。"


def _check_resume(text: str, trip: Journey):
    requested = re.sub(r"\s+", "", text).rstrip("。！!")
    if requested == "继续":
        return
    if requested in ("继续采购", "继续购买") and trip.phase == "shopping":
        return
    if requested in ("继续行程", "继续导航") and trip.phase in ("outbound", "returning"):
        return
    if trip.production and trip.phase == "production" and (requested == "继续生产" or requested in {
            "grow": ("继续种植", "继续未完成的种植"), "plant": ("继续播种",),
            "clear": ("继续清理",), "till": ("继续整地", "继续锄地")}[trip.production.task.mode]):
        return
    raise StopRun("续作指令与上批任务当前阶段不一致，请使用“继续”恢复完整行程。")
