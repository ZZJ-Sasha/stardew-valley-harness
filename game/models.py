"""实验农场的值对象和一次观察到的状态。"""

from dataclasses import dataclass, field

from game.constants import PARSNIP_SEED, PLOT, PRODUCE, SAMPLE_ID, WATERING_CAN
from runtime.errors import StopRun

Point = tuple[int, int]


@dataclass(frozen=True)
class Goal:
    tile: Point = PLOT["A6"]
    seed: str = PARSNIP_SEED

    def approaches(self) -> dict[Point, int]:
        """站位对应面向作物需要的方向。上、右、下、左分别为 0、1、2、3。"""
        x, y = self.tile
        return {(x, y - 1): 2, (x + 1, y): 3, (x, y + 1): 0, (x - 1, y): 1}


@dataclass(frozen=True)
class Crop:
    seed: str
    product: str
    phase: int
    ready: bool
    needs_water: bool
    method: str
    regrows: bool
    can_store: bool = field(compare=False)  # 背包变化不能被误判为邻格变动


@dataclass(frozen=True)
class Stack:
    item_id: str
    quantity: int
    quality: int


@dataclass(frozen=True)
class LandTile:
    id: str
    position: Point
    obstacle: str | None
    obstacle_id: str | None
    tillable: bool
    tilled: bool
    watered: bool
    plantable: bool
    seed_id: str | None
    occupied: bool


@dataclass(frozen=True)
class Observation:
    position: Point
    facing: int
    inventory: tuple[str | None, ...]
    slot: int
    item: str
    stamina: float
    busy: bool
    crops: dict[Point, tuple[str, bool]]  # 坐标 -> (种子 ID，土壤是否已浇水)
    water_left: int | None = None
    v2: bool = False
    save_id: str = SAMPLE_ID
    v4: bool = False
    details: dict[Point, Crop] = field(default_factory=dict)
    dead: frozenset[Point] = frozenset()
    bag: tuple[Stack | None, ...] = ()
    v5: bool = False
    land: dict[str, LandTile] = field(default_factory=dict)
    load_id: str = ""
    drops_pending: bool = False
    money: int | None = None

    def seeds(self) -> dict[str, int]:
        return {seed: sum(s.quantity for s in self.bag if s and s.item_id == seed) for seed in PRODUCE}

    def products(self) -> dict[str, int]:
        # 收获可能叠到旧槽位，也可能因品质不同创建新堆叠。
        totals = {product: 0 for product, _, _ in PRODUCE.values()}
        for stack in self.bag:
            if stack and stack.item_id in totals:
                totals[stack.item_id] += stack.quantity
        return totals

    def scythe_slot(self) -> int | None:
        return next((i for i, stack in enumerate(self.bag)
                     if stack and stack.item_id == "47" and self.inventory[i] == "Scythe"), None)

    def can_slot(self) -> int:
        try:
            return self.inventory.index(WATERING_CAN)
        except ValueError:
            raise StopRun("背包中没有水壶。") from None

    def watered(self, goal: Goal) -> bool:
        if goal.tile not in self.crops or self.crops[goal.tile][0] != goal.seed:
            raise StopRun(f"目标 {goal.tile} 没有预期的存活作物。")
        return self.crops[goal.tile][1]
