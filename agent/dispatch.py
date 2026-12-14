"""命令行与面板预核算使用同一套任务分类，只读取已有进度。"""

from pathlib import Path

from agent.memory.production import ProductionMemory
from agent.memory.session import SessionMemory
from agent.tasks.care import CareTask, parse_care
from agent.tasks.journey import JourneyTask, handles, parse_journey
from agent.tasks.production import ProductionTask, parse_production
from agent.tasks.watering import Task, parse_task
from game.constants import JOURNEY_ID
from runtime.errors import StopRun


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
