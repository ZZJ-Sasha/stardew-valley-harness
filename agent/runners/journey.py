"""V6 任务调度：锁定地块、按缺口购物、原路返回，再复用逐格生产。"""

from dataclasses import replace
from typing import Callable

from agent.memory.journey import Journey, JourneyMemory, field_signature, resources
from agent.memory.production import Checkpoint
from agent.planning.map_routes import route
from agent.preflight.journey import Budget, JourneyAnalysis, analyze_journey, budget
from agent.preflight.production import land_report, remaining, unavailable
from agent.runners.production import ProductionRunner, describe
from agent.skills.navigation import Travel
from agent.tasks.journey import JourneyTask
from game.constants import ITEMS, KALE_SEED, PARSNIP_SEED
from game.farm import Farm
from game.observation import inspect
from game.world import CLOSE, OPEN, inspect_world
from runtime.errors import StopRun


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
                    f"\n[背包] 防风草种子 {world.seeds[PARSNIP_SEED]} 颗 · 羽衣甘蓝种子 {world.seeds[KALE_SEED]} 颗")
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

    def _depart(self, origin: str, destination: str) -> None:
        """发包前核对阶段和方向，避免恢复时误接管另一段行程。"""
        end = {"outbound": "SeedShop", "returning": "Farm"}.get(self.memory.current.phase)
        if not end or route(origin, end)[1:2] != [destination]:
            raise StopRun("即将切换的地图与当前行程不符。")
        self.memory.depart(origin, destination)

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
            raw = travel.go("SeedShop", on_arrive=self._track, on_depart=self._depart)
            trip.phase = "shopping" if trip.purchase else "done"
            self._track(raw)
        if trip.phase == "shopping":
            if trip.bought < trip.purchase:
                self.log.check_stop()
                raw = travel.open_shop()
            while trip.bought < trip.purchase:
                # 上一颗进度发布后可能收到停止请求。下一颗读帧前和发包前都检查。
                self.log.check_stop()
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
            raw = travel.go("Farm", on_arrive=self._track, on_depart=self._depart)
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
