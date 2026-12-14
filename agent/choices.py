"""指定区域已经浇完时，展示可选范围。只有现场明确选择才更换任务。"""

import sys
from dataclasses import replace

from watering.recorder import Recorder

from .tasks import Task, targets
from .world import Farm


def _count(n: int) -> str:
    # 样例农场最多 16 株。
    if n == 2:
        return "两"
    digits = "零一二三四五六七八九十"
    return digits[n] if n <= 10 else "十" + digits[n - 10]


def _options(task: Task, farm: Farm, satisfied: tuple[str, ...]) -> list[tuple[str, Task]]:
    options = []
    seen = set()

    def add(proposal: Task, label: str) -> None:
        names = targets(proposal, farm).dry
        key = frozenset(names)
        if not names or key in seen or key & farm.unreachable:
            return
        seen.add(key)
        options.append((label.format(count=_count(len(names)), ids="、".join(names)), proposal))

    # 点名同一排时可建议补齐这排，但不能把点名、中间、隔株推断为连续批次。
    rows = {name[0] for name in satisfied}
    scope = task.scope
    if scope == "all" and len(rows) == 1:
        scope = next(iter(rows))
    dry_here = [name for name in farm.dry if name.startswith(scope)]
    side = task.edge or task.strategy
    if (task.mode == "fixed" and task.quantity and task.quantity < len(dry_here)
            and side in ("right_to_left", "left_to_right")):
        direction = "左" if side == "right_to_left" else "右"
        add(replace(task, mode="next", scope=scope, ids=()),
            "继续往" + direction + "浇{count}株（{ids}）")

    # 只剩另一排时，明确写出换排，不重复列出范围相同的“全部”。
    fill = replace(task, mode="fill", quantity=None, ids=())
    for row, label in (("A", "上排"), ("B", "下排")):
        if not dry_here or row == scope:
            add(replace(fill, scope=row), "浇完" + label + "剩余{count}株")
    add(replace(fill, scope="all"), "浇完全部剩余{count}株")
    return options


def offer(task: Task, farm: Farm, log: Recorder, *, preview: bool = False) -> Task | None:
    current = targets(task, farm)
    if current.dry or task.mode == "report":
        return None
    wet = [c["id"] for c in farm.describe()["crops"] if c["watered"]]
    state = farm.state
    water = "未知" if state.water_left is None else f"{state.water_left} 份"
    print(f"[农田] 共 {len(wet)+len(farm.dry)} 株，已浇 {len(wet)} 株（{'、'.join(wet) or '无'}），"
          f"未浇 {len(farm.dry)} 株（{'、'.join(farm.dry) or '无'}）")
    print(f"[资源] 水壶剩余 {water}，体力 {state.stamina:g} 点")
    options = _options(task, farm, current.satisfied)
    if task.maximum_water is not None or task.minimum_water or task.minimum_stamina > 1:
        print("[限制] 继续沿用原任务的水量和体力限制，达到限制即停。")
    labels = [label for label, _ in options] + ["结束任务"]
    for i, label in enumerate(labels, 1):
        print(f"{i}. {label}")

    # 管道、预览、EOF 及无效编号都不能隐式采用默认选项。
    selected = None
    if options and not preview and sys.stdin is not None and sys.stdin.isatty():
        try:
            answer = input("请选择编号，回车结束任务 > ").strip()
        except EOFError:
            answer = ""
        for i in range(1, len(labels) + 1):
            if answer == str(i):
                selected = i
                break
    log.record("options", choices=labels, selected=selected)
    if selected is None or selected == len(labels):
        return None
    return options[selected - 1][1]
