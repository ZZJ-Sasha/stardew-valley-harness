"""V6 同一读档的采购、返程与逐格检查点。扣费和生产动作必须先落待确认记录。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from agent.memory.production import Checkpoint, check_progress
from agent.planning.map_routes import route
from agent.tasks.journey import parse_journey
from agent.tasks.production import ProductionTask
from game.constants import PLANT
from game.models import Observation
from game.observation import inspect
from game.world import inspect_world
from runtime.errors import StopRun


def _digest(value) -> str:
    return sha256(json.dumps(value, allow_nan=False).encode()).hexdigest()


def field_signature(state: Observation) -> str:
    """比较已校验的地表及作物，不包含角色位置和随背包变化的可收纳标记。"""
    crops = sorted((pos, c.seed, c.phase, c.ready, c.needs_water, c.method, c.product, c.regrows)
                   for pos, c in state.details.items())
    return _digest([[asdict(tile) for tile in state.land.values()], sorted(state.dead), crops])


def resources(raw: dict) -> str:
    """途中只允许购入的种子变化；体力、水量和其他物品返回后再由 V5 技能核实。"""
    bag = raw["Player"]["Inventory"][:raw["MaxItems"]]
    other = sorted((item["ItemId"], item["Quality"], item["Quantity"]) for item in bag
                   if item and item.get("ItemId") and item["ItemId"] not in ("472", "477"))
    return _digest([other, raw["WaterLeft"], raw["Player"]["Stamina"]])


@dataclass
class Journey:
    text: str
    run_id: str
    load_id: str
    phase: str
    location: str
    clock: int
    money: int
    seeds: dict[str, int]
    seed: str | None
    purchase: int
    price: int
    goods: str
    field: str = ""
    production: Checkpoint | None = None
    bought: int = 0
    crossings: int = 0
    destination: str | None = None  # 已准备发往哪一张相邻图，location 保持为出发地直至核实

    def check(self, raw: dict) -> None:
        world = inspect_world(raw)
        if world.load_id != self.load_id or world.time < self.clock:
            raise StopRun("读档标记发生变化或时钟回退，不能继续原行程。")
        if self.destination is not None and (raw.get("NavigationError") != "" or world.shop):
            raise StopRun("导航仍有错误或菜单尚未关闭，不能确认切图结果。")
        if world.location not in (self.location, self.destination):
            raise StopRun("当前位置与上次确认的地图不符，已停止。")
        expected = self.seeds.copy()
        if self.seed:
            planted = sum(PLANT in done for done in self.production.done.values()) if self.production else 0
            expected[self.seed] += self.bought - planted
        if (not 0 <= self.bought <= self.purchase or world.money != self.money - self.price * self.bought
                or expected != world.seeds or resources(raw) != self.goods):
            raise StopRun("金币、种子、背包或资源与原行程不符，禁止重复购买或生产。")
        if world.location == "Farm" and self.production:
            state = inspect(raw)
            if state.busy or state.drops_pending or field_signature(state) != self.field:
                raise StopRun("农田与原计划不一致，停止生产。")
            try:
                check_progress(state, self.production, parse_journey(self.text).production)
            except (ValueError, TypeError, KeyError) as exc:
                raise StopRun("无法核实原计划的地块及步骤，停止生产。") from exc


_ERRORS = (sqlite3.Error, OSError, AttributeError, TypeError, KeyError, ValueError, RecursionError)


class JourneyMemory:
    def __init__(self, root: Path):
        self.path = root / "session.sqlite3"
        self.current: Journey | None = None

    def _safe(self):
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise StopRun("禁止通过符号链接访问行程记录。")

    def depart(self, origin: str, destination: str):
        """在发包之前只授权本趟路线的下一段，避免中断时误接管其他相邻地图。"""
        trip = self.current
        end = {"outbound": "SeedShop", "returning": "Farm"}.get(trip.phase)
        if (not end or trip.location != origin or trip.destination is not None
                or route(origin, end)[1:2] != [destination]):
            raise StopRun("即将切换的地图与当前行程不符。")
        trip.destination = destination
        self._write(uncertain=False)

    def track(self, raw: dict, *, uncertain=False):
        """旅途每次到达、交易前后、切换阶段均写检查点。只认最后一条，绝不回落旧进度。"""
        trip = self.current
        world = inspect_world(raw)
        trip.check(raw)
        if trip.location != world.location:
            trip.crossings += 1
        trip.destination = None
        trip.location, trip.clock = world.location, world.time
        self._write(uncertain=uncertain)

    def _write(self, *, uncertain):
        self._safe()
        trip = self.current
        try:
            context = json.dumps(asdict(trip), ensure_ascii=False, allow_nan=False)
            if len(context) > 16384:
                raise ValueError
            status = "uncertain" if uncertain else trip.phase
            signature = _digest([trip.load_id, status, context])
            self.path.parent.mkdir(exist_ok=True, parents=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS journey_v6 (id INTEGER PRIMARY KEY, "
                           "load_id TEXT NOT NULL, status TEXT NOT NULL, context TEXT NOT NULL, "
                           "signature TEXT NOT NULL)")
                db.execute("INSERT INTO journey_v6(load_id,status,context,signature) VALUES(?,?,?,?)",
                           (trip.load_id, status, context, signature))
        except _ERRORS as exc:
            raise StopRun("无法保存行程，已停止。") from exc

    def save(self, raw: dict, cp: Checkpoint, *, uncertain=False):
        """复用 V5 逐格执行器的存储接口，确保交易与生产不会各维护一份陈旧进度。"""
        trip = self.current
        if trip.production is not cp or trip.phase != "production" or trip.bought != trip.purchase:
            raise StopRun("返场前或任务不一致时禁止生产。")
        if not uncertain:
            trip.field = field_signature(inspect(raw))
            trip.goods = resources(raw)
        self.track(raw, uncertain=uncertain)

    def latest(self, raw: dict) -> Journey | None:
        self._safe()
        if not self.path.exists():
            return None
        world = inspect_world(raw)
        try:
            with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journey_v6'").fetchone():
                    return None
                row = db.execute("SELECT status,context,signature FROM journey_v6 "
                                 "WHERE load_id=? ORDER BY id DESC LIMIT 1", (world.load_id,)).fetchone()
            if not row:
                return None
            status, context, signature = row
            if status == "uncertain":
                raise StopRun("上次购买或生产结果未确认，请检查现场并重载实验档，禁止自动重发。")
            if len(context) > 16384 or signature != _digest([world.load_id, status, context]):
                raise ValueError
            data = json.loads(context)
            if data["production"]:
                cp = data["production"]
                cp["task"]["ids"] = tuple(cp["task"]["ids"])
                cp["task"] = ProductionTask(**cp["task"])
                data["production"] = Checkpoint(**cp)
            trip = Journey(**data)
            if trip.phase != status or trip.load_id != world.load_id:
                raise ValueError
            return trip
        except _ERRORS as exc:
            raise StopRun("无法安全读取上批行程或记录已损坏。") from exc
