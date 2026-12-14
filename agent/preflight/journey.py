"""预核算跨图行程、采购上限和当前读档的剩余工作。"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from agent.memory.journey import Journey, JourneyMemory
from agent.preflight.production import max_batch
from agent.tasks.journey import JourneyTask, parse_journey
from game.farm import Farm
from game.observation import inspect
from game.world import CLOSE, World, inspect_world
from runtime.errors import StopRun


@dataclass(frozen=True)
class Budget:
    expected: int
    feasible: int
    purchase: int
    price: int
    limit: int
    reason: str


def budget(task: JourneyTask, world: World, farm: Farm | None) -> Budget:
    """先核算最大全批可完成数量，再给模型选地；不会虚增真实背包。"""
    seed = task.seed
    price = world.prices.get(seed, 0)
    limit = min(world.money, task.cap) if task.cap is not None else world.money
    capacity = world.capacity(seed) if seed else 0
    buyable = min(capacity, limit // price) if price > 0 and world.time < CLOSE else 0
    if task.buy is not None:
        buyable = min(buyable, task.buy)
    constraints = []
    need_more = False
    if task.production:
        if farm is None:
            raise StopRun("需要农场现场才能计算种植预算。")
        jobs = task.production.jobs(farm)
        expected = task.production.quantity or len(jobs)
        count = max_batch(farm.state, jobs, seed, expected, incoming=buyable)
        if len(jobs) < expected:
            constraints.append(f"可用土地仅 {len(jobs)} 格")
        if count < min(len(jobs), expected):
            with_seeds = max_batch(farm.state, jobs, seed, expected, incoming=expected)
            if count < with_seeds:
                need_more = True
                constraints.append("种子不足")
            if with_seeds < min(len(jobs), expected):
                constraints.append("工具、水量或体力不足")
        # “买五颗”要求新增五颗，“种五格”只补库存缺口。两者都遵守预算。
        shortage = max(0, count - world.seeds[seed]) if seed else 0
        purchase = buyable if task.buy is not None else shortage
        if not count:
            purchase = 0
    else:
        expected = task.buy or 0
        count = purchase = buyable
    if seed and (need_more or task.buy and purchase < task.buy):
        if task.cap == 0:
            constraints.append("禁止购买")
        elif world.time >= CLOSE:
            constraints.append("已过营业时间")
        elif not price:
            constraints.append("无可核实报价")
        elif purchase >= capacity:
            constraints.append("背包容量不足")
        elif purchase >= limit // price:
            constraints.append("金币或预算不足")
    return Budget(expected, count, purchase, price, limit, "，".join(constraints))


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

    @property
    def stock_feasible(self) -> int | None:
        """只为新种植任务提供“只用库存”的可行格数，不改写原任务身份。"""
        task = self.task
        if (self.budget and self.budget.purchase and task.buy is None
                and task.production and task.production.mode == "grow"):
            return budget(replace(task, cap=0), self.world, self.farm).feasible
        return None


def pending_journey(raw: dict, root: Path) -> Journey | None:
    trip = JourneyMemory(root).latest(raw)
    if not trip or trip.phase == "done":
        return None
    trip.check(raw)
    return trip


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
