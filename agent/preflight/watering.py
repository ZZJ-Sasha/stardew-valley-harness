"""与批量浇水执行器共享的候选范围、续浇与用水预算。"""

from dataclasses import dataclass

from agent.memory.session import SessionMemory
from agent.tasks.watering import Targets, Task, targets
from game.farm import Farm
from game.models import Observation


def capacity(task: Task, state: Observation, used: int = 0) -> int:
    """当前样例的普通水壶每株消耗 2 体力、1 份水。保留量与总用量分别约束。"""
    by_energy = int((state.stamina - task.minimum_stamina) // 2)
    by_water = (state.water_left or 0) - task.minimum_water
    by_quota = 16 if task.maximum_water is None else task.maximum_water - used
    return max(0, min(by_energy, by_water, by_quota))


@dataclass(frozen=True)
class WateringAnalysis:
    task: Task
    selected: Targets
    limit: int
    previous: dict | None

    @property
    def feasible(self) -> int:
        return min(len(self.selected.dry), self.limit)


def analyze_watering(task: Task, raw: dict, farm: Farm, session: SessionMemory) -> WateringAnalysis:
    """只有“再浇”需要读上批方向，采收记录不能充当浇水批次。"""
    last = session.latest(raw) if task.mode == "next" else None
    if last and last.get("version") == 4:
        last = None
    task = task.continuation(last["strategy"] if last else None)
    return WateringAnalysis(task, targets(task, farm), capacity(task, farm.state), last)
