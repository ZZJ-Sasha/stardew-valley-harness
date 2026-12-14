"""V6 任务调度：锁定地块、按缺口购物、原路返回，再复用逐格生产。"""

import re
from dataclasses import replace

from watering.evaluator import StopRun, inspect

from .journey_memory import Journey, JourneyMemory, field_signature, resources
from .journey_plan import JourneyTask, budget, handles, parse_journey
from .navigation import CLOSE, OPEN, Travel, inspect_world, route
from .production import unavailable
from .production_memory import Checkpoint
from .production_runner import ITEMS, ProductionRunner, describe, land_report, remaining
from .world import Farm


class JourneyRunner(ProductionRunner):
    version = 6

    def __init__(self, adapter, model, log):
        super().__init__(adapter, model, log)
        self.memory = JourneyMemory(log.directory.parent)

    def _read(self, phase):
        raw = self.adapter.observe()
        world = inspect_world(raw)
        self.log.snapshot(raw, phase=phase, step=len(self.completed))
        return raw, world

    def _run(self, text, preview):
        request = parse_journey(text)
        raw, world = self._read("journey_start")
        shop = "尚未开门" if world.time < OPEN else "已过营业时间" if world.time >= CLOSE else "营业时段"
        self.report("journey_step", f"[观察] {world.location} {world.position} · "
                    f"{world.time//100:02}:{world.time%100:02} · {world.money} G · 皮埃尔杂货店{shop}"
                    f"\n[背包] 防风草种子 {world.seeds['472']} 颗 · 羽衣甘蓝种子 {world.seeds['477']} 颗")
        if world.location == "Farm":
            farm = Farm(inspect(raw))
            if farm.state.drops_pending:
                raise StopRun("请等待农场掉落物稳定。")
            self.report("land_survey", land_report(farm))
        else:
            farm = None

        if request.mode == "survey":
            try:
                previous = self.memory.latest(raw)
                if previous:
                    self._progress(previous)
                    previous.check(raw)
                else:
                    self.report("journey_step", "[行程] 本局没有采购或生产记录。")
            except StopRun as exc:
                self.report("journey_step", f"[行程] {exc}")
            return "success", "已检查当前状态，未操作游戏。"

        previous = self.memory.latest(raw)
        same = previous and parse_journey(previous.text) == request
        if request.mode == "resume" or same and (not request.extra or previous.phase != "done"):
            if not previous:
                raise StopRun("本次读档没有可核实的行程，请重新指定任务。")
            previous.check(raw)
            self._progress(previous)
            task = parse_journey(previous.text)
            if request.mode == "resume":
                _check_resume(text, previous)
            self.cp = previous.production
            if previous.phase == "done":
                return self._result(previous, task)
            if preview:
                return "preview", "仅预览上次行程，无游戏动作。"
            self.memory.current = previous
            if previous.destination:
                # 中断发生在移动回执之前。只确认稳定帧落在原地或已授权的终点，再从实地重新规划路线。
                self.memory.track(raw)
        else:
            if previous and previous.phase != "done" and request.mode != "returning":
                raise StopRun("本局还有未完成的行程，请先输入“继续”或“回农场”结束外出。")
            if previous and previous.destination:
                previous.check(raw)
            if request.production and not farm:
                raise StopRun("新种植任务需要先观察土地，请先回农场。")
            task = request
            if task.extra and not task.seed:
                if not previous or not previous.seed:
                    raise StopRun("没有可沿用的品种，请指定防风草或羽衣甘蓝。")
                previous.check(raw)
                production = replace(task.production, seed=previous.seed) if task.production else None
                task = replace(task, seed=previous.seed, production=production)
            trip = self._plan_trip(text, task, raw, world, farm)
            if trip is None:
                return "partial", "没有可执行的地块或采购额度，未操作角色。"
            if preview:
                return "preview", "仅预览行程，没有发送游戏动作。"
            # 模型规划可能耗时。发起行程前再次验证现场，排除菜单、读档或金币变化。
            raw, fresh = self._read("journey_locked")
            if fresh != replace(world, time=fresh.time) or fresh.time < world.time:
                raise StopRun("规划期间角色状态或资产已变化。")
            if (trip.purchase or task.mode == "outbound") and fresh.time >= CLOSE:
                raise StopRun("已过营业时间，本次不再出门采购。")
            self.memory.current = trip
            self.memory.track(raw)
        return self._travel(raw, task)

    def _progress(self, trip: Journey):
        labels = {"outbound": "前往商店", "shopping": "购买种子", "returning": "回农场",
                  "production": "农田生产", "done": "已结束"}
        todo = remaining(trip.production) if trip.production else {}
        self.report("journey_step", f"[上批] {trip.run_id} · {labels[trip.phase]} · "
                    f"已购 {trip.bought}/{trip.purchase} 颗 · 待办 {len(todo)} 格"
                    + ("\n" + describe(todo) if todo else ""),
                    source=trip.run_id, phase=trip.phase, remaining=todo)

    def _plan_trip(self, text, task, raw, world, farm):
        plan = budget(task, world, farm)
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
            raw = travel.go("SeedShop", on_arrive=self.memory.track, on_depart=self.memory.depart)
            trip.phase = "shopping" if trip.purchase else "done"
            self.memory.track(raw)
        if trip.phase == "shopping":
            if trip.bought < trip.purchase:
                raw = travel.open_shop()
            while trip.bought < trip.purchase:
                shop = inspect_world(raw)
                if (not shop.shop or not OPEN <= shop.time < CLOSE
                        or shop.prices[trip.seed] != trip.price or shop.money < trip.price
                        or not shop.capacity(trip.seed)):
                    raise StopRun("实际报价、营业时间、金币或背包与计划不符，已停止采购。")
                self.memory.track(raw, uncertain=True)
                raw = travel.buy_one(trip.seed, trip.price)
                trip.bought += 1
                self.memory.track(raw)
            raw = travel.close_shop()
            trip.phase = "done" if task.mode == "buy" else "returning"
            self.memory.track(raw)
        if trip.phase == "returning":
            if inspect_world(raw).shop:
                raw = travel.close_shop()
            raw = travel.go("Farm", on_arrive=self.memory.track, on_depart=self.memory.depart)
            trip.phase = "production" if self.cp else "done"
            self.memory.track(raw)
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
                self.memory.track(raw)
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
