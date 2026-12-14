"""命令行与面板共用的任务分类和执行入口。resolve 只读，dispatch 由调用方持锁。"""

from functools import partial
from pathlib import Path

from agent.memory.production import ProductionMemory
from agent.memory.session import SessionMemory
from agent.tasks.care import CareTask, parse_care
from agent.tasks.journey import JourneyTask, handles, parse_journey
from agent.tasks.production import ProductionTask, parse_production
from agent.tasks.watering import Task, parse_task
from game.adapter import StarDojoAdapter
from game.constants import JOURNEY_ID
from runtime.errors import StopRun
from runtime.recorder import Recorder


def resolve(text: str, raw: dict | None, root: Path) -> JourneyTask | ProductionTask | CareTask | Task:
    """普通浇水、采收不需要额外读帧。续作只在执行器复核现场后才生效。"""
    if handles(text):
        if raw is None:
            raise StopRun("请先检查当前游戏状态。")
        # 先判断行程，避免把“买种子”误当成种植。店内没有可观察的农田。
        if raw.get("SaveId") == JOURNEY_ID:
            return parse_journey(text)
        if text.strip() == "继续":
            if ProductionMemory(root).previous_text(raw):
                return ProductionTask("resume")
            previous = SessionMemory(root).latest(raw)
            if previous and previous.get("version") == 4:
                return CareTask("resume")
    return parse_production(text) or parse_care(text) or parse_task(text)


def dispatch(text: str, adapter: StarDojoAdapter, log: Recorder, *, preview=False,
             authorize=None, choose=None) -> list:
    """调用方持有 game_lock。面板注入购买确认及后续任务选择，命令行保留原交互。"""
    from agent.runners.care import CareRunner
    from agent.runners.choices import offer
    from agent.runners.production import ProductionRunner
    from agent.runners.watering import BatchRunner

    raw = adapter.observe() if handles(text) else None
    task = resolve(text, raw, log.directory.parent)
    if isinstance(task, JourneyTask):
        from agent.runners.journey import JourneyRunner
        runner = JourneyRunner(adapter, None, log, authorize=authorize)
    elif isinstance(task, ProductionTask):
        runner = ProductionRunner(adapter, None, log)
    elif isinstance(task, CareTask):
        runner = CareRunner(adapter, None, log, choose=choose)
    else:
        runner = BatchRunner(adapter, None, log, offer=partial(offer, choose=choose))
    return runner.run(text, preview=preview)
