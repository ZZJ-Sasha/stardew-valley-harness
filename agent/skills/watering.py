"""单株浇水策略、执行循环和结果验证。"""

import time
from dataclasses import asdict, dataclass, replace

from agent.skills.base import SkillContext
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from game.constants import SAMPLE_PLAYERS, WATER, WATERING_CAN
from game.geometry import nearby_approaches
from game.models import Goal, Observation
from runtime.errors import StopRun, Unreachable
from runtime.recorder import Recorder


@dataclass(frozen=True)
class Action:
    name: str
    args: tuple[int, ...] = ()


def decide(goal: Goal, observation: Observation, history: list[Action]) -> Action:
    return _decide(goal, observation, history, nearby=False)


def decide_nearby(goal: Goal, observation: Observation, history: list[Action]) -> Action:
    """V3 尽量减少移动。V1、V2 仍按原来的站位顺序执行。"""
    return _decide(goal, observation, history, nearby=True)


def _decide(goal: Goal, observation: Observation, history: list[Action], *, nearby: bool) -> Action:
    if observation.watered(goal):
        raise StopRun("目标已经浇过水，无需重复操作。")
    if observation.busy or observation.stamina < 3:
        raise StopRun("角色正忙或体力不足。")
    slot = observation.can_slot()
    approaches = goal.approaches()
    if observation.position not in approaches:
        tried = {a.args for a in history if a.name == "move"}
        candidates = nearby_approaches(goal, observation.position) if nearby else approaches
        for tile in candidates:
            if tile not in tried:
                return Action("move", tile)
        raise Unreachable("作物四周均无法到达。")
    if observation.slot != slot or observation.item != WATERING_CAN:
        return Action("choose_item", (slot,))
    facing = approaches[observation.position]
    if observation.facing != facing:
        return Action("turn", (facing,))
    return Action("use")


def evaluate(goal: Goal, before: Observation, after: Observation) -> bool:
    """只认目标格的干湿变化，同时排除误浇其他作物。"""
    if before.watered(goal):
        raise StopRun("动作前作物已经浇过水。")
    wet = after.watered(goal)
    expected = {**before.crops, goal.tile: (goal.seed, wet)}
    if after.crops != expected:
        raise StopRun("其他作物状态发生变化，不能确认只浇了一株。")
    return wet and not after.busy


def validate(action: Action, goal: Goal, state: Observation) -> None:
    if state.busy or state.drops_pending or state.stamina < 3 or state.watered(goal):
        raise StopRun("当前角色或目标状态不允许操作。")
    slot = state.can_slot()
    direction = goal.approaches().get(state.position)
    selected = state.slot == slot and state.item == WATERING_CAN
    if action.name == "move" and action.args in goal.approaches():
        return
    if direction is not None:
        if action == Action("choose_item", (slot,)):
            return
        if selected and action == Action("turn", (direction,)):
            return
        if selected and state.facing == direction and action == Action("use"):
            return
    raise StopRun("动作、站位或工具与目标不符。")


def check_water_land(goal: Goal, before: Observation, after: Observation) -> None:
    """V5 浇水时除目标干湿和需水标记外，整块实验田保持原状。"""
    if not before.v5:
        return
    if (after.save_id != before.save_id or after.load_id != before.load_id or after.drops_pending
            or after.money != before.money
            or after.dead != before.dead or after.bag != before.bag):
        raise StopRun("浇水期间存档或背包异常变化。")
    crop = after.details.get(goal.tile)
    tile = next((t for t in before.land.values() if t.position == goal.tile), None)
    if not crop or not tile or tile.seed_id != goal.seed:
        raise StopRun("浇水目标作物已变化。")
    updated = replace(before.details[goal.tile], needs_water=crop.needs_water)
    wet_tile = replace(tile, watered=after.watered(goal))
    if (after.land != {**before.land, tile.id: wet_tile}
            or after.details != {**before.details, goal.tile: updated}):
        raise StopRun("浇水期间地块或作物出现非预期变化。")


class WateringHarness(SkillContext):
    """单株浇水循环。批量技能选择就近站位，单株模式保留原始顺序。"""

    def __init__(self, adapter: StarDojoAdapter, recorder: Recorder, policy=decide, *,
                 stop_on_timeout: bool = False):
        super().__init__(adapter, recorder)
        self.policy = policy
        self.stop_on_timeout = stop_on_timeout

    def _execute(self, action: Action, step: int, target: Goal | None = None, *, v5=False) -> bool | None:
        name, args = action.name, action.args
        if name == "use" and target is not None:
            # 模型只能指定作物编号。坐标和种子来自本地观察。
            name, args = WATER, (*target.tile, target.seed)
        try:
            options = {"v5": True} if name == WATER and v5 else {}
            return self.send(step, name, *args, **options)
        except RequestTimeout:
            # 批量任务不能让不确定的动作影响下一株。保留单株模式的只读复核。
            if self.stop_on_timeout or action.name != "use":
                raise
            print("[核实] 浇水回执超时，只回读游戏状态，不重发。")
            return None

    def _verify_use(self, goal: Goal, before: Observation, step: int) -> Observation:
        # use 回执可能早于动画结束。进入这里后本轮绝不再发送动作。
        for attempt in range(12):
            time.sleep(0.2)
            after = self.observe(step, "after_use")
            if after.position != before.position:
                raise StopRun("浇水期间角色位置发生变化。")
            check_water_land(goal, before, after)
            if evaluate(goal, before, after):
                if before.v5 and after.water_left != before.water_left - 1:
                    raise StopRun("浇水后水量变化与单格用量不一致。")
                self.recorder.record("success", step=step, tile=goal.tile, seed=goal.seed,
                                     before=False, after=True, watered=1)
                print(f"[验证] {goal.tile} isWatered false → true")
                return after
        raise StopRun("未确认目标变湿，请检查水壶余量和游戏画面。没有重发浇水指令。")

    def run(self, goal: Goal = Goal(), *, expected: Observation | None = None) -> Observation:
        self.recorder.record("start", goal=asdict(goal))
        try:
            return self._run(goal, expected)
        except (StopRun, AdapterError, KeyboardInterrupt) as exc:
            self.recorder.record("stopped", reason=str(exc) or "用户中断")
            raise

    def _run(self, goal: Goal, expected: Observation | None) -> Observation:
        history: list[Action] = []
        state = self.observe(0, "initial")
        if expected is not None:
            # 模型等待期间游戏可能继续推进。重新观察后只允许时钟自然变化。
            if state != expected:
                raise StopRun("决策期间游戏状态发生变化，已丢弃旧决策。")
            if not state.v2 or not state.water_left or state.water_left < 0:
                raise StopRun("需要 V2 插件和有水的水壶。")
        print(f"[观察] {SAMPLE_PLAYERS[state.save_id]} · Farm {state.position}")
        if state.watered(goal):
            raise StopRun("目标已经浇过水，无需重复操作。")
        print(f"[目标] 作物 {goal.tile}，尚未浇水")
        # 最多尝试四个站位，再选工具、转向、使用各一次。
        for step in range(1, 8):
            action = self.policy(goal, state, history.copy())
            validate(action, goal, state)
            if action in history:
                raise StopRun("相同动作已经发送过，停止重复操作。")
            if action.name == "use":
                # 重新核实目标身份、站位、工具和朝向，避免执行过期的决策。
                fresh = self.observe(step, "before_use")
                if fresh != state:
                    raise StopRun("浇水前站位或作物状态发生变化。")
                validate(action, goal, fresh)
                state = fresh
                print("[执行] 使用水壶")
            result = self._execute(action, step, goal if expected is not None else None, v5=state.v5)
            history.append(action)
            if action.name == "use":
                after = self._verify_use(goal, state, step)
                if expected is None:
                    print("[完成] 成功浇水 1 株")
                return after
            next_state = self.observe(step, "after_action")
            if state.v5 and next_state != replace(state, position=next_state.position,
                                                   facing=next_state.facing, item=next_state.item,
                                                   slot=next_state.slot):
                raise StopRun("浇水准备期间土地或资源已变化。")
            if next_state.save_id != state.save_id or next_state.bag != state.bag or next_state.dead != state.dead:
                raise StopRun("执行时存档、背包或枯死地块发生变化。")
            if next_state.crops != state.crops:
                raise StopRun("浇水前作物状态发生变化。")
            if action.name == "move":
                if next_state.position == action.args:
                    print(f"[移动] 到达 {next_state.position}")
                elif result is False and next_state.position == state.position:
                    print(f"[移动] {action.args} 不可达，改试其他相邻格。")
                else:
                    raise StopRun("移动结果与目标站位不一致。")
            elif next_state.position != state.position:
                raise StopRun("角色意外移动。")
            elif action.name == "choose_item":
                if next_state.item != WATERING_CAN or next_state.slot != action.args[0]:
                    raise StopRun("水壶没有选中。")
                print(f"[工具] 已选择 {WATERING_CAN}，下标 {next_state.slot}")
            elif action.name == "turn":
                if next_state.facing != action.args[0]:
                    raise StopRun("角色朝向与目标不符。")
                print(f"[转向] 面向{'上右下左'[next_state.facing]}方")
            state = next_state
        raise StopRun("超过动作步数上限。")


class WaterSkill:
    def can_execute(self, state: Observation, goal: Goal) -> str | None:
        if state.watered(goal):
            return "已经浇过水"
        if WATERING_CAN not in state.inventory or state.water_left is None or state.water_left < 1:
            return "缺少水壶或水量不足"
        if state.stamina < 3:
            return "体力不足"
        return None

    def execute(self, context: SkillContext, state: Observation, goal: Goal) -> Observation:
        harness = WateringHarness(context.adapter, context.recorder, policy=decide_nearby, stop_on_timeout=True)
        return harness.run(goal, expected=state)

    def verify(self, before: Observation, after: Observation, goal: Goal) -> dict[str, int] | None:
        check_water_land(goal, before, after)
        if not evaluate(goal, before, after):
            return None
        if before.water_left - 1 != after.water_left or before.bag != after.bag:
            raise StopRun("浇水后水量或背包出现非预期变化。")
        return {}
