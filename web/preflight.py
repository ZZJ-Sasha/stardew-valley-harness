"""面板的只读盘点与预算。只保留已校验的现场，截图、密钥和原始背包不发给浏览器。"""

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from agent.batch import capacity
from agent.care import CareTask
from agent.dispatch import resolve
from agent.journey import JourneyAnalysis, analyze_journey
from agent.journey_memory import JourneyMemory
from agent.journey_plan import JourneyTask, budget
from agent.navigation import CLOSE, inspect_world
from agent.production import ProductionTask, max_batch
from agent.production_memory import ProductionMemory
from agent.production_plan import parse_production
from agent.production_runner import remaining
from agent.session import SessionMemory
from agent.skills import GRAB, SCYTHE, WATER
from agent.tasks import targets
from agent.world import Farm
from runtime.errors import StopRun
from watering.evaluator import JOURNEY_ID, SAMPLE_PLAYERS, inspect


def _observe(raw):
    if raw.get("WorldReady") is False:
        raise StopRun("请先在游戏中载入实验农场，并关闭菜单。")
    if not isinstance(raw.get("SaveId"), str) or raw["SaveId"] not in SAMPLE_PLAYERS:
        raise StopRun("仅支持实验存档，请切换到实验农场。")
    if raw.get("Transit"):
        raise StopRun("角色正在切换地图，请稍后再试。")
    if raw.get("MenuOpen") and not raw.get("PierreShop"):
        raise StopRun("请先关闭游戏中的菜单或对话。")
    world = inspect_world(raw) if raw["SaveId"] == JOURNEY_ID else None
    farm = Farm(inspect(raw)) if not world or world.location == "Farm" else None
    clock = raw["GameState"]["Time"]
    if type(clock) is not int or clock % 100 >= 60:
        raise StopRun("无法核实游戏时间，请重新检查。")
    if farm:
        if not farm.state.v2:
            raise StopRun("请更新实验插件后重新启动游戏。")
        if farm.state.busy or farm.state.drops_pending:
            raise StopRun("请等待角色空闲并拾取地上的物品。")
    return world, farm


def _progress(cp=None, trip=None):
    return dict(source=trip.run_id if trip else cp.run_id,
                text=trip.text if trip else cp.text, phase=trip.phase if trip else "production",
                purchase=trip.purchase if trip else 0, bought=trip.bought if trip else 0,
                price=trip.price if trip else 0, spent=trip.bought * trip.price if trip else 0,
                resolved=len(cp.steps) - len(remaining(cp)) if cp else 0, expected=cp.expected if cp else 0)


def _pending(raw, root, world, farm):
    if world:
        trip = JourneyMemory(root).latest(raw)
        if trip and trip.phase != "done":
            trip.check(raw)
            return _progress(trip.production, trip)
    elif farm.state.v5:
        memory = ProductionMemory(root)
        # 未确认的动作禁止重发。上批结束后另行收获或浇水，也会使旧进度失效。
        if memory.previous_text(raw, require_confirmed=True):
            try:
                cp = memory.latest(raw)
            except StopRun:
                return None
            if cp and remaining(cp):
                return _progress(cp)
    return None


def state(raw: dict, root: Path) -> dict:
    try:
        world, farm = _observe(raw)
        resume = _pending(raw, root, world, farm)
    except StopRun as exc:
        return dict(ready=False, message=str(exc), session="", location=None, actions=[], resume=None)
    location = world.location if world else "Farm"
    actions = []
    harvest = thirsty = available = 0
    obs = farm.state if farm else None
    if obs:
        actions.append("water")
        if obs.v4:
            survey = farm.survey()
            harvest = len(survey[GRAB]) + len(survey[SCYTHE])
            thirsty = len(survey[WATER])
            actions.extend(("care", "harvest"))
        else:
            thirsty = len(farm.dry)
        if obs.v5:
            available = len(ProductionTask("grow", "472").jobs(farm))
            actions.extend(("grow", "clear", "till", "plant"))
    if world and world.time < CLOSE:
        if location != "SeedShop":
            actions.append("outbound")
        if location in ("Farm", "SeedShop"):
            actions.append("buy")
    if resume:
        actions = ["resume"] if world else ["resume", *actions]
    if location != "Farm":
        actions.append("returning")
    # 多个标签页之间可能有读档或新任务，旧页面不能继续或取消另一批工作。
    session = raw["SaveId"] + ":" + (world.load_id if world else obs.load_id)
    version = hashlib.sha256(json.dumps([session, location, resume], sort_keys=True).encode()).hexdigest()
    if resume:
        resume.pop("source")
    return dict(ready=True, message="", session=session, version=version,
                location=location, clock=raw["GameState"]["Time"], money=world.money if world else None,
                water=world.water if world else obs.water_left, stamina=world.stamina if world else obs.stamina,
                seeds=world.seeds if world else obs.seeds(), harvest=harvest, thirsty=thirsty,
                available=available, dry=len(farm.dry) if farm else 0, actions=actions, resume=resume)


def _binding(analysis: JourneyAnalysis) -> JourneyAnalysis:
    # 允许正常走时。营业截止改变预算，读档、位置、资产、地块、任务和断点都必须相同。
    return replace(analysis, world=replace(analysis.world, time=0))


@dataclass(frozen=True)
class Prepared:
    text: str
    public: dict
    clock: int
    fingerprint: tuple

    def authorize(self, analysis: JourneyAnalysis, decision: str = "execute") -> int:
        """真实执行器再次观察后，依据已确认的原任务计算支出上限。"""
        if analysis.world.time < self.clock or self.fingerprint != (self.text, _binding(analysis)):
            raise StopRun("游戏现场或任务进度已变化，请重新确认。")
        if decision == "stock" and self.public["stockFeasible"]:
            return 0
        if decision == "purchase" and analysis.payable > 0:
            return analysis.payable
        if decision == "execute" and not analysis.payable:
            return 0
        raise StopRun("请确认本次购买的种子数量和金额。")


def _journey(analysis, info):
    task, plan, trip = analysis.task, analysis.budget, analysis.previous
    kind = task.production.mode if task.production else task.mode
    info.update(kind="buy" if kind == "buy_return" else kind, seed=task.seed)
    if analysis.resume:
        cp = trip.production
        info.update(kind="repeat" if trip.phase == "done" else "resume",
                    expected=cp.expected if cp else task.buy or 0,
                    feasible=len(cp.steps) if cp else trip.purchase,
                    purchase=trip.purchase - trip.bought, price=trip.price)
        if info["purchase"] and (analysis.world.time >= CLOSE or analysis.world.prices[trip.seed] != trip.price):
            raise StopRun("商店已打烊或报价已变化，无法继续购买。")
    elif plan:
        info.update(expected=plan.expected, feasible=plan.feasible, purchase=plan.purchase,
                    price=plan.price, reason=plan.reason)
        if plan.purchase and task.buy is None and kind == "grow":
            info["stockFeasible"] = budget(replace(task, cap=0), analysis.world, analysis.farm).feasible
        if kind == "outbound" and analysis.world.time >= CLOSE:
            raise StopRun("杂货店今天已经打烊。")


def _production(task, raw, root, farm, info):
    memory = ProductionMemory(root)
    previous = memory.previous_text(raw, require_confirmed=True)
    if task.mode == "resume" or (previous and not task.extra and parse_production(previous) == task):
        cp = memory.latest(raw)
        if not cp:
            raise StopRun("当前没有可以继续的种植任务。")
        todo = remaining(cp)
        info.update(kind="resume" if todo else "repeat", seed=cp.task.seed, expected=cp.expected,
                    feasible=len(cp.steps) - len(todo) + max_batch(farm.state, todo, cp.task.seed))
        return cp
    if task.extra and not task.seed:
        cp = memory.latest(raw)
        if not cp or not cp.task.seed:
            raise StopRun("请指定要种植的作物。")
        task = replace(task, seed=cp.task.seed)
    jobs = task.jobs(farm)
    expected = task.quantity or len(jobs)
    feasible = max_batch(farm.state, jobs, task.seed, expected)
    info.update(kind=task.mode, seed=task.seed, expected=expected, feasible=feasible)
    if feasible < expected:
        info["reason"] = "可用土地、种子、工具、水量或体力不足。"
    return task


def prepare(text: str, raw: dict, root: Path) -> Prepared:
    if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > 200 or "sk-" in text.lower():
        raise StopRun("请用不超过 200 字的单行中文描述任务，不要输入密钥。")
    world, farm = _observe(raw)
    clock = raw["GameState"]["Time"]
    info = dict(kind="survey", seed=None, expected=0, feasible=0, purchase=0, price=0, stock=0,
                stockFeasible=None, money=world.money if world else None, reason="")
    # 纯浇水按土壤干湿筛选，会选中成熟株。面板的幼苗按钮必须锁定实际需要水的幼苗。
    seedlings = re.fullmatch(r"只浇(上排|下排)?缺水幼苗", "".join(text.split()))
    if farm and seedlings:
        row = {"上排": "A", "下排": "B", None: ""}[seedlings[1]]
        dry = farm.survey()[WATER] if farm.state.v4 else farm.dry
        names = [name for name in dry if name.startswith(row)]
        if not names:
            raise StopRun("这里没有需要浇水的幼苗。")
        text = "浇" + "和".join(names)

    task = resolve(text, raw, root)
    pending = _pending(raw, root, world, farm)
    if isinstance(task, JourneyTask):
        analysis = analyze_journey(text, raw, root)
        _journey(analysis, info)
        info["stock"] = world.seeds.get(info["seed"], 0)
        return Prepared(text, info, clock, (text, _binding(analysis)))

    if not farm:
        raise StopRun("请先回农场，再安排农田任务。")
    if pending and world and task.mode not in ("survey", "report"):
        raise StopRun("还有未完成的行程，请先继续或结束行程。")
    if task.mode in ("survey", "report"):
        return Prepared(text, info, clock, (text, farm, task))
    if isinstance(task, ProductionTask):
        task = _production(task, raw, root, farm, info)
        info["stock"] = farm.state.seeds().get(info["seed"], 0)
    elif isinstance(task, CareTask):
        if task.mode == "resume":
            info["kind"] = "care"  # 由采收执行器列出可选的后续范围
        else:
            jobs = task.jobs(farm)
            info.update(kind=task.mode, seed=task.seed, expected=task.quantity or len(jobs), feasible=len(jobs))
    else:
        if task.mode == "next":
            last = SessionMemory(root).latest(raw)
            task = task.continuation(last["strategy"] if last and last.get("version") != 4 else None)
        count = len(targets(task, farm).dry)
        info.update(kind="water", expected=count, feasible=min(count, capacity(task, farm.state)))
    return Prepared(text, info, clock, (text, farm, task))
