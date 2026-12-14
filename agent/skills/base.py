"""通用动作上下文、相邻地块操作和跨地图行程的状态检查。"""

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Protocol

from game.adapter import RequestTimeout, StarDojoAdapter
from game.constants import GRAB, SCYTHE
from game.geometry import nearby_approaches
from game.models import Goal, Observation
from game.observation import inspect
from game.world import World, inspect_world
from runtime.errors import StopRun, Unreachable
from runtime.recorder import Recorder


def _send(adapter: StarDojoAdapter, log: Recorder, step: int, name: str, *args, **options) -> bool | None:
    """只接受本地技能产生的动作，动作回执和超时都写入同一份轨迹。"""
    log.record("action", step=step, name=name, args=args)
    try:
        result = getattr(adapter, name)(*args, **options)
    except RequestTimeout:
        log.record("timeout", step=step, name=name)
        raise
    log.record("ack", step=step, result=result)
    return result


@dataclass
class SkillContext:
    """共用连接与记录器。每个动作只发送一次，调用方决定如何回读。"""

    adapter: StarDojoAdapter
    recorder: Recorder

    def observe(self, step: int, phase: str) -> Observation:
        raw = self.adapter.observe()
        state = inspect(raw)  # 先核对身份，个人存档不会写入日志或截图。
        self.recorder.snapshot(raw, step=step, phase=phase)
        return state

    def send(self, step: int, name: str, *args, **options) -> bool | None:
        return _send(self.adapter, self.recorder, step, name, *args, **options)


class Skill(Protocol):
    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        """返回明确无法执行的原因，能执行时返回 None。"""
        ...

    def execute(self, context: SkillContext, state: Observation, goal: Goal) -> Observation: ...

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        """验证完毕返回背包净变化，None 表示没有足够的完成证据。"""
        ...


class Unavailable(StopRun):
    """动作尚未发出且确定缺少条件，允许处理下一个目标。"""


class AdjacentSkill(ABC):
    """采收与生产共用站位、选物、朝向和回读逻辑。"""

    @abstractmethod
    def can_execute(self, state: Observation, goal: Goal) -> str | None: ...

    @abstractmethod
    def slot(self, state: Observation, goal: Goal) -> int | None: ...

    @abstractmethod
    def command(self, state: Observation, goal: Goal) -> tuple[str, tuple]: ...

    @abstractmethod
    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None: ...

    def execute(self, context: SkillContext, state: Observation, goal: Goal) -> Observation:
        step = 0
        current = context.observe(step, "before_skill")
        if current != state:
            raise StopRun("技能执行前游戏状态已变化。")

        def send(name: str, *args):
            nonlocal step
            step += 1
            options = {"v5": True} if state.v5 and name in (GRAB, SCYTHE) else {}
            return context.send(step, name, *args, **options)

        def read_back() -> Observation:
            observed = context.observe(step, "skill_position")
            # 准备期间只有站位、朝向和选中槽位可以变化。
            expected = replace(state, position=observed.position, facing=observed.facing,
                               slot=observed.slot, item=observed.item)
            if observed != expected:
                raise StopRun("移动或切换工具时农场状态已变化。")
            return observed

        approaches = goal.approaches()
        if current.position not in approaches:
            for tile in nearby_approaches(goal, current.position):
                moved = send("move", *tile)
                current = read_back()
                if current.position == tile:
                    break
                if moved or current.position != state.position:
                    raise StopRun("未能核实技能站位。")
            else:
                raise Unreachable("四个相邻站位均不可达。")

        stand = current.position
        index = self.slot(current, goal)
        if index is not None and current.slot != index:
            send("choose_item", index)
            current = read_back()
            if current.slot != index or current.position != stand:
                raise StopRun("选择工具失败或站位已变化。")
        if current.facing != approaches[stand]:
            send("turn", approaches[stand])
            current = read_back()
        fresh = read_back()
        if fresh != current or fresh.position != stand or fresh.facing != approaches[stand]:
            raise StopRun("技能执行前站位或朝向已变化。")
        if index is not None and (fresh.slot != index or fresh.item != fresh.inventory[index]):
            raise StopRun("未能核实选中槽位或工具。")
        reason = self.can_execute(fresh, goal)
        if reason:
            raise Unavailable(reason)

        name, args = self.command(fresh, goal)
        send(name, *args)
        # 原生工具动作和拾取可能跨帧。只回读，不重发。清理物品要等连续两帧稳定。
        deadline = time.monotonic() + 7
        previous = None
        for _ in range(28):
            time.sleep(.2)
            after = context.observe(step, "after_" + name)
            if after.position != stand:
                raise StopRun("技能执行后角色意外移动。")
            if self.verify(state, after, goal) is not None and not after.drops_pending:
                if name != "clear_tile" or previous == after:
                    return after
            previous = after
            if time.monotonic() >= deadline:
                break
        raise StopRun(f"未能确认 {name} 的完整结果，已停止，未重复发送。")


def check_session(before: World, after: World) -> None:
    if (before.load_id != after.load_id or after.time < before.time
            or before.water != after.water or before.stamina != after.stamina):
        raise StopRun("行程期间读档、时间、水量或体力发生异常变化。")


def check_resources(before: World, after: World) -> None:
    check_session(before, after)
    if before.money != after.money or before.bag != after.bag:
        raise StopRun("行程期间金币或背包发生异常变化。")


class TravelContext:
    """导航与交易共享同一次行程的观察基线和动作序号。"""

    def __init__(self, adapter: StarDojoAdapter, log: Recorder, initial: dict | None = None):
        self.adapter, self.log = adapter, log
        self.last = inspect_world(initial) if initial is not None else None
        self.step = 0

    def report(self, kind: str, message: str, **details) -> None:
        self.log.record(kind, message=message, **details)
        print(message, flush=True)

    def current(self) -> tuple[dict, World]:
        raw = self.adapter.observe()
        now = inspect_world(raw)
        if self.last:
            check_resources(self.last, now)
            if (self.last.location, self.last.position, self.last.shop) != (now.location, now.position, now.shop):
                raise StopRun("操作前角色位置或菜单已变化。")
        self.last = now
        return raw, now

    def send(self, name: str, *args) -> None:
        self.step += 1
        _send(self.adapter, self.log, self.step, name, *args)
