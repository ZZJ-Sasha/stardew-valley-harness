"""每次启动任务都重新建档，不把旧存档的进度带入新的一局。"""

from dataclasses import dataclass, field

from agent.planning.single import Decision, Intent, check_instruction, target_pool
from game.farm import Farm
from runtime.errors import StopRun


@dataclass
class TaskMemory:
    task: str
    initial: Farm
    intent: Intent | None = None
    allowed: list[str] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)
    unreachable: set[str] = field(default_factory=set)

    def verify_progress(self, farm: Farm) -> None:
        # 每轮用初始作物集合和已验证的执行记录复算，避免把外部变化计入成果。
        expected = self.initial.state.crops.copy()
        for name in self.completed:
            goal = self.initial.goal(name)
            expected[goal.tile] = (goal.seed, True)
        if farm.state.crops != expected:
            raise StopRun("作物与本轮进度不一致，停止操作。")

    def candidates(self, farm: Farm) -> list[str]:
        self.verify_progress(farm)
        pool = self.allowed if self.intent else farm.dry
        return [name for name in pool if name in farm.dry and name not in self.unreachable]

    def accept(self, choice: Decision, farm: Farm) -> None:
        if self.intent is None:
            # 首轮锁定总数和空间约束。模型仍然决定范围内具体先浇哪一株。
            check_instruction(self.task, choice.intent)
            self.allowed = target_pool(self.initial, choice.intent)
            self.intent = choice.intent
        elif self.intent != choice.intent:
            raise StopRun("模型更改了本轮任务的数量、行或方向。")
        candidates = self.candidates(farm)
        if choice.target not in candidates:
            raise StopRun("模型选点不在本次任务范围内。")
        if len(candidates) < self.intent.quantity - len(self.completed):
            raise StopRun("能到达的作物数量不足，无法完成本次任务。")
