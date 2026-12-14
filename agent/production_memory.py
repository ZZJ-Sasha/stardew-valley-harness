"""V5 只在同一次读档内恢复已锁定的地块。生产进度不覆盖 V3/V4 的成功记录。"""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path

from agent.production import ProductionTask
from game.constants import OBSTACLES, PLANT, PLOT, PRODUCE, TILL, WATER
from game.farm import Farm
from game.models import Observation
from game.observation import inspect
from runtime.errors import StopRun

from .production_plan import parse_production


@dataclass
class Checkpoint:
    text: str
    task: ProductionTask
    steps: dict[str, list[str]]
    done: dict[str, list[str]]
    run_id: str
    expected: int


_CLEAR = [["clear_" + kind] for kind in OBSTACLES]
_CHAINS = {
    "clear": _CLEAR, "till": [[TILL]], "plant": [[PLANT]],
    "grow": [[PLANT], [PLANT, WATER], [TILL, PLANT, WATER],
             *(steps + [TILL, PLANT, WATER] for steps in _CLEAR)],
}
_ERRORS = (sqlite3.Error, OSError, AttributeError, KeyError, TypeError, ValueError, RecursionError)


def _check_progress(state: Observation, cp: Checkpoint, original: ProductionTask | None = None) -> None:
    task = cp.task
    if original is None:
        original = parse_production(cp.text)
    if original and original.extra and original.seed is None and task.seed in PRODUCE:
        original = replace(original, seed=task.seed)
    allowed = {n for n in PLOT if (task.scope == "all" or n[0] == task.scope)
               and (not task.ids or n in task.ids)}
    if (task != original or task.mode not in _CHAINS or type(task.extra) is not bool
            or task.quantity is not None and type(task.quantity) is not int
            or not re.fullmatch(r"[\w-][\w.-]{0,127}", cp.run_id)
            or type(cp.expected) is not int or not 1 <= len(cp.steps) <= cp.expected <= len(allowed)
            or task.quantity is not None and task.quantity != cp.expected
            or cp.steps.keys() != cp.done.keys() or not cp.steps.keys() <= allowed):
        raise ValueError
    jobs = task.jobs(Farm(state))
    for name, chain in cp.steps.items():
        done = cp.done[name]
        if chain not in _CHAINS[task.mode] or done != chain[:len(done)]:
            raise ValueError
        # 已播的格子不会再出现在新种植候选里，必须直接核对活株、品种与干湿。
        tile = state.land[name]
        if PLANT in done:
            crop = state.details.get(tile.position)
            if (not crop or crop.ready or crop.phase != 0 or crop.seed != task.seed
                    or task.mode == "grow" and tile.watered != (WATER not in chain or WATER in done)):
                raise ValueError
        elif (jobs.get(name, []) != chain[len(done):]
              or done in _CLEAR and not tile.tillable
              or TILL in done and (not tile.plantable or tile.watered)):
            raise ValueError


def _status(cp: Checkpoint) -> str:
    return "success" if cp.steps == cp.done and len(cp.steps) == cp.expected else "partial"


def _signature(raw: dict, state: Observation, context: str, clock: int, status: str) -> str:
    # 允许时钟前进、移动、整理背包。排除可入包状态，保留生长阶段和所有地表变化。
    game = raw["GameState"]
    now = game["Time"]
    if (not state.v5 or state.busy or state.drops_pending or type(now) is not int or now % 100 >= 60
            or type(clock) is not int or not 600 <= clock <= now or clock % 100 >= 60):
        raise ValueError
    crops = sorted((pos, c.seed, c.phase, c.ready, c.needs_water, c.method, c.product, c.regrows)
                   for pos, c in state.details.items())
    world = [state.save_id, state.load_id, raw["Player"]["Location"], game["Year"], game["Season"],
             game["DayOfMonth"], [asdict(state.land[n]) for n in PLOT], sorted(state.dead), crops,
             state.seeds(), clock, status, context]
    return sha256(json.dumps(world, allow_nan=False).encode()).hexdigest()


class ProductionMemory:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "session.sqlite3"

    def save(self, raw: dict, cp: Checkpoint, *, uncertain: bool = False) -> None:
        """动作前先提交 uncertain，结果核验后另写一条进度。进程中断时不能退回旧行。"""
        try:
            state = inspect(raw)
            _check_progress(state, cp)
            status = "uncertain" if uncertain else _status(cp)
            context = json.dumps(asdict(cp), ensure_ascii=False, allow_nan=False)
            if (len(context) > 8192 or re.search(r"\bsk-|screenshot|api_key", context, re.I)
                    or self.root.is_symlink() or self.path.is_symlink()):
                raise ValueError
            clock = raw["GameState"]["Time"]
            signature = _signature(raw, state, context, clock, status)
            self.root.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS production_v5 (id INTEGER PRIMARY KEY, "
                           "load_id TEXT NOT NULL, task TEXT NOT NULL, status TEXT NOT NULL, "
                           "clock INTEGER NOT NULL, context TEXT NOT NULL, signature TEXT NOT NULL)")
                db.execute("INSERT INTO production_v5 (load_id, task, status, clock, context, signature) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (state.load_id, cp.text, status, clock, context, signature))
        except _ERRORS as exc:
            raise StopRun("无法核实或保存生产进度，已停止。") from exc

    def _last(self, state: Observation) -> tuple | None:
        if not state.v5:
            return None
        if self.root.is_symlink() or self.path.is_symlink():
            raise StopRun("拒绝通过符号链接读取生产进度。")
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_v5'").fetchone():
                return None
            return db.execute("SELECT task, status, clock, context, signature FROM production_v5 "
                              "WHERE load_id=? ORDER BY id DESC LIMIT 1", (state.load_id,)).fetchone()

    def previous_text(self, raw: dict, *, require_confirmed: bool = False) -> str | None:
        """只用于区分新任务和重跑。不能根据这段文字直接恢复执行。"""
        try:
            row = self._last(inspect(raw))
            if not row:
                return None
            if require_confirmed and row[1] not in ("partial", "success"):
                raise StopRun("上次生产动作结果未确认，禁止重发。请检查现场并重新载入实验档。")
            text = row[0]
            if not isinstance(text, str) or not text.strip() or len(text) > 200 or not text.isprintable():
                raise ValueError
            return text
        except _ERRORS as exc:
            raise StopRun("无法安全读取上批生产指令。") from exc

    def latest(self, raw: dict) -> Checkpoint | None:
        try:
            state = inspect(raw)
            row = self._last(state)
            if not row:
                return None
            text, status, clock, context, signature = row
            if status == "uncertain":
                raise StopRun("上次生产动作结果未确认，禁止自动续作，请先检查农田。")
            if (not isinstance(context, str) or len(context) > 8192
                    or signature != _signature(raw, state, context, clock, status)):
                raise ValueError
            data = json.loads(context)
            data["task"]["ids"] = tuple(data["task"]["ids"])
            data["task"] = ProductionTask(**data["task"])
            cp = Checkpoint(**data)
            if cp.text != text or _status(cp) != status:
                raise ValueError
            _check_progress(state, cp)
            return cp
        except _ERRORS as exc:
            raise StopRun("生产进度与当前农田不一致或记录已损坏，已拒绝续作。") from exc
