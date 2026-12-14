"""跨命令只延续最近一次成功任务，现场不匹配时不猜测旧进度。"""

import json
import re
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from watering.evaluator import SAMPLE_PLAYER, StopRun, _point, inspect

from .tasks import STRATEGIES
from .world import Farm


def _fingerprint(raw: dict) -> tuple[str, int]:
    # 只比较存档、地图、日期和全部作物。站位可变，时钟只允许正常前进。
    game = raw["GameState"]
    clock = game["Time"]
    if (type(clock) is not int or not 600 <= clock < 2400 or clock % 100 >= 60
            or raw.get("WorldReady", True) is not True or raw.get("Multiplayer", False) is not False
            or raw["Player"].get("Name", SAMPLE_PLAYER) != SAMPLE_PLAYER):
        raise ValueError
    crops = sorted((*_point(c["position"]), c["id"], c["isDead"], c["isWatered"])
                   for c in raw["Crops"])
    state = [raw["SaveId"], raw["Player"]["Location"], game["Year"], game["Season"],
             game["DayOfMonth"], crops]
    return sha256(json.dumps(state, allow_nan=False).encode()).hexdigest(), clock


def _validate(raw: dict, entry: dict) -> None:
    # 旧日志和 SQLite 一律当作外部输入，已完成编号必须能在本局找到对应湿株。
    farm = Farm(inspect(raw))
    task, plan, done = entry["task"], entry["strategy"], entry["completed"]
    wet = {c["id"] for c in farm.describe()["crops"] if c["watered"]}
    scope, qty = plan["scope"], plan["quantity"]
    if (set(entry) != {"task", "strategy", "completed", "run_id"}
            or not re.fullmatch(r"[\w-][\w.-]{0,127}", entry["run_id"])
            or not isinstance(task, str) or not task.strip() or len(task) > 200 or not task.isprintable()
            or scope not in ("A", "B", "all") or plan["strategy"] not in STRATEGIES
            or not isinstance(done, list) or not done or len(set(done)) != len(done)
            or not set(done) <= wet or (scope != "all" and any(n[0] != scope for n in done))
            or (qty is not None and (type(qty) is not int or not len(done) <= qty <= 16))):
        raise ValueError
    for key in ("minimum_stamina", "minimum_water", "maximum_water"):
        value = plan.get(key, 0)
        if key == "maximum_water" and value is None:
            continue
        if type(value) is not int or value < 0:
            raise ValueError
    content = json.dumps(entry, ensure_ascii=False, allow_nan=False).lower()
    if len(content) > 8192 or re.search(r"\bsk-|screenshot|api_key", content):
        raise ValueError


def _legacy(root: Path) -> tuple[str, int, dict] | None:
    # 只读旧版轨迹。找到最近一次成功即返回，是否可复用由调用方统一核对。
    logs = (d / "events.jsonl" for d in root.iterdir() if not d.is_symlink() and d.is_dir())
    files = [p for p in logs if not p.is_symlink() and p.is_file()]
    for path in sorted(files, key=lambda p: (p.stat().st_mtime_ns, p.parent.name), reverse=True):
        events = {}
        last = None
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                event = json.loads(line)
                last = event["event"]
                if last in ("task_start", "decision", "snapshot", "task_end"):
                    events[last] = event
        if last != "task_end" or events[last]["status"] != "success":
            continue
        start = events["task_start"]
        if start["mode"] != "agent" or start.get("version") == 3:
            continue
        decision = events["decision"]
        if (decision.get("action", "water_crop") != "water_crop"
                or decision["quantity"] != len(events[last]["completed"])):
            return None
        strategy = {
            "scope": {"A": "A", "B": "B", "any": "all"}[decision["row"]],
            "strategy": {"right": "right_to_left", "left": "left_to_right",
                         "nearest": "nearest_first", "any": "snake"}[decision["priority"]],
            "quantity": decision["quantity"],
        }
        return (*_fingerprint(events["snapshot"]["observation"]),
                dict(task=start["task"], strategy=strategy, completed=events[last]["completed"],
                     run_id=path.parent.name))
    return None


class SessionMemory:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "session.sqlite3"

    def remember(self, raw: dict, task: str, strategy: dict, completed: list[str], run_id: str) -> None:
        # 不保存原始帧、背包或截图。一次事务只写入一条已验证的成功记录。
        entry = dict(task=task, strategy=strategy, completed=completed, run_id=run_id)
        try:
            _validate(raw, entry)
            signature, clock = _fingerprint(raw)
            if self.root.is_symlink() or self.path.is_symlink():
                raise ValueError
            self.root.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY, "
                           "signature TEXT NOT NULL, clock INTEGER NOT NULL, context TEXT NOT NULL, "
                           "world TEXT NOT NULL)")
                game, player = raw["GameState"], raw["Player"]
                world = {"save_id": raw["SaveId"], "map": player["Location"],
                         "game_day": [game["Year"], game["Season"], game["DayOfMonth"]],
                         "last_position": _point(player["Position"]), "water_left": raw.get("WaterLeft"),
                         "stamina": player["Stamina"]}
                db.execute("INSERT INTO sessions (signature, clock, context, world) VALUES (?, ?, ?, ?)",
                           (signature, clock, json.dumps(entry, ensure_ascii=False), json.dumps(world)))
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, RecursionError) as exc:
            raise StopRun("无法安全保存本次浇水记忆。") from exc

    def _last(self) -> tuple[str, int, dict] | None:
        if self.path.exists():
            with closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                    row = db.execute("SELECT signature, clock, context FROM sessions "
                                     "ORDER BY id DESC LIMIT 1").fetchone()
                    if row:
                        return row[0], row[1], json.loads(row[2])
        return _legacy(self.root)

    def latest(self, raw: dict) -> dict | None:
        if not self.root.is_dir() or self.root.is_symlink() or self.path.is_symlink():
            return None
        try:
            last = self._last()
            if last is None:
                return None
            signature, clock, entry = last
            current, now = _fingerprint(raw)
            if current != signature or type(clock) is not int or not 600 <= clock <= now or clock % 100 >= 60:
                return None
            _validate(raw, entry)
            return entry
        except (StopRun, sqlite3.Error, OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return None
