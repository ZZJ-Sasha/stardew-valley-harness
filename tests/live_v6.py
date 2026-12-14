"""手动验收 V6 跨图采购。只从标题页载入独立样例，使用真实游戏和百炼，不保存进度。"""

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path
from unittest.mock import patch

from game.adapter import AdapterError, StarDojoAdapter
from game.constants import JOURNEY_ID
from game.observation import inspect, parse_point
from game.world import inspect_world
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.paths import JOURNEY_SAVE, ROOT, RUNS
from runtime.recorder import Recorder
from tests.live_v3 import TILES, valid_png
from tests.live_v5 import BARE, DEBRIS, LOWER, TILLED, UPPER, crops, expected_steps, fields, seeds

OUT = ("Farm", "BusStop", "Town", "SeedShop")
BACK = OUT[::-1]
ROUND_TRIP = OUT + BACK[1:]
PRICES = {"472": 20, "477": 70}


@dataclass(frozen=True)
class Case:
    text: str
    planted: int
    bought: int
    path: tuple[str, ...] = ("Farm",)
    seed: str = "472"
    allowed: frozenset[str] = frozenset(LOWER | UPPER)
    status: str = "success"


CASES = {
    "auto": Case("帮我种五格防风草", 5, 3, ROUND_TRIP),
    "lower": Case("把下排六格可用土地全部种上防风草", 6, 4, ROUND_TRIP, allowed=frozenset(LOWER)),
    "kale": Case("在上排种三格羽衣甘蓝", 3, 3, ROUND_TRIP, "477", frozenset(UPPER)),
    "budget": Case("种五格防风草，最多花40金", 4, 2, ROUND_TRIP, status="partial"),
    "no-buy": Case("种五格防风草，不买种子", 2, 0, status="partial"),
    "stock": Case("种两格防风草", 2, 0),
    "exact": Case("买五颗防风草种子，回来种五格", 5, 5, ROUND_TRIP),
}
SPLIT = (
    Case("去皮埃尔杂货店", 0, 0, OUT),
    Case("买五颗防风草种子", 0, 5, ("SeedShop",)),
    Case("回农场", 0, 0, BACK),
    Case("种五格防风草", 5, 0),
)
RESUME = ("partial-resume", "resume")


def check_initial(raw: dict) -> None:
    world, farm = inspect_world(raw), inspect(raw)
    if (world.seeds != {"472": 2, "477": 0} or world.money != 500 or world.position != (64, 15)
            or not 600 <= world.time < 900 or world.water != 40 or world.stamina != 270
            or farm.drops_pending or farm.busy or not farm.v5):
        raise StopRun("V6 起点、金币、库存或体力与样例不一致。")
    existing = crops(raw)
    if set(existing) != TILES.keys() - LOWER - UPPER:
        raise StopRun("V6 实验田的已有作物范围有误。")
    for name, tile in fields(raw).items():
        if (parse_point(tile["position"]) != TILES[name]
                or (tile["obstacle"], tile["obstacle_id"]) != DEBRIS.get(name, (None, None))
                or tile["tillable"] != (name in BARE) or tile["plantable"] != (name in TILLED)
                or tile["tilled"] != (name in TILLED or name in existing)
                or tile["watered"] != (name == "B6")):
            raise StopRun(f"V6 原始地块 {name} 与预设不符。")
    for name, crop in existing.items():
        if (crop["isDead"] or crop["id"] != ("477" if name == "A1" else "472")
                or crop["isWatered"] or crop["ready_to_harvest"] != (name == "A1")):
            raise StopRun(f"V6 已有作物 {name} 与预设不符。")


def load_sample(game: StarDojoAdapter) -> dict:
    if game.observe().get("WorldReady") is not False:
        raise StopRun("验收只从标题页开始，不会退出已打开的存档。")
    if game._request(f"load_game_record%{JOURNEY_SAVE.name}", timeout=15).lower() != b"true":
        raise StopRun("未收到 V6 读档确认。")
    for _ in range(40):
        time.sleep(.5)
        raw = game.observe()
        if raw.get("WorldReady") is False:
            continue
        if raw.get("SaveId") != JOURNEY_ID:
            raise StopRun("载入的存档不是 Agent V6。")
        if not raw.get("PlayerBusy") and not raw.get("Transit"):
            check_initial(raw)
            return raw
    raise StopRun("V6 样例载入超时。")


def _trades(events: list[dict], case: Case, start: dict) -> bool:
    # 以每次真实发包前后的菜单观察核对扣款，避免净库存相等掩盖多扣、漏买或错买。
    checks = []
    for i, event in enumerate(events):
        if event["event"] == "task_end" and len(checks) % 3:
            return False  # 禁止跨进程补齐一笔缺失回执的交易。
        if event["event"] == "action" and event["name"] == "buy_seed":
            checks.append(event)
        if event["event"] != "snapshot" or event["phase"] not in ("before_buy_seed", "after_buy_seed"):
            continue
        # 停止恰好发生在截图与发包之间。仅当紧接着任务中止且资产未变，才允许没有对应购买动作。
        following = events[i + 1] if i + 1 < len(events) else {}
        if (event["phase"] == "before_buy_seed" and following.get("event") == "task_end"
                and following.get("status") == "stopped"):
            previous = checks[-1]["observation"] if checks and len(checks) % 3 == 0 else start
            old, new = previous["Player"], event["observation"]["Player"]
            if (len(checks) % 3 or old["Money"] != new["Money"]
                    or old["Inventory"] != new["Inventory"]):
                return False
            continue
        checks.append(event)
    if len(checks) != case.bought * 3:
        return False
    expected = seeds(start)
    price, money = PRICES[case.seed], start["Player"]["Money"]
    for index in range(0, len(checks), 3):
        first, sent, last = checks[index:index + 3]
        if (first.get("phase") != "before_buy_seed" or last.get("phase") != "after_buy_seed"
                or first["step"] != sent["step"] or sent["step"] != last["step"]
                or sent.get("args") != [case.seed, price]):
            return False
        old, new = first["observation"], last["observation"]
        if any(r["Player"]["Location"] != "SeedShop" or r["PierreShop"] is not True
               or not r["MenuOpen"] or not 900 <= r["GameState"]["Time"] < 1700
               or r["SeedPrices"].get(case.seed) != price for r in (old, new)):
            return False
        if old["Player"]["Money"] != money or seeds(old) != expected:
            return False
        expected[case.seed] += 1
        money -= price
        if new["Player"]["Money"] != money or seeds(new) != expected:
            return False
        # 非目标物品不得在交易中消失或移位。
        for a, b in zip(old["Player"]["Inventory"], new["Player"]["Inventory"], strict=True):
            if a != b and ((a and a.get("ItemId") not in (None, case.seed))
                           or not b or b.get("ItemId") != case.seed):
                return False
    return True


def verify(directories: list[Path], case: Case, before: dict, after: dict, *, repeat=False) -> dict:
    """只使用原始游戏观察和发包轨迹判分，不以调度器声称完成为依据。"""
    start, final = inspect_world(before), inspect_world(after)
    records, ends = [], []
    for i, directory in enumerate(directories):
        log = directory / "events.jsonl"
        batch = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if (not batch or batch[0].get("event") != "task_start" or batch[0].get("version") != 6
                or batch[0]["task"] != ("继续" if i else case.text) or batch[0]["mode"] != "agent"
                or batch[-1].get("event") != "task_end"):
            raise StopRun(f"{directory.name} 任务记录不完整。")
        shots = [r for r in batch if r["event"] == "snapshot"]
        if not shots or not all(valid_png(directory, r.get("screenshot")) for r in shots):
            raise StopRun(f"{directory.name} 截图缺失或损坏。")
        records.extend(batch)
        ends.append(batch[-1])
    if repeat:
        case = replace(case, planted=0, bought=0, path=(start.location,))
    frames = [r["observation"] for r in records if r["event"] == "snapshot"]
    actions = [r for r in records if r["event"] == "action"]
    calls = sum(r["event"] == "model_request" for r in records)
    path = tuple(k for k, _ in groupby(r["Player"]["Location"] for r in frames))
    arrivals = [r["observation"] for r in records if r["event"] == "snapshot"
                and r["phase"] == "after_travel" and not r["observation"]["NavigationError"]]
    journeys = [a["args"] for a in actions if a["name"] == "travel"]
    seeds_after = start.seeds
    seeds_after[case.seed] += case.bought - case.planted
    checks = {
        "任务结果": [r["status"] for r in ends] == ["stopped"] * (len(ends)-1) + [case.status],
        "同一局": start.load_id == final.load_id and all(
            f["LoadId"] == start.load_id and f["SaveId"] == JOURNEY_ID and not f["Transit"] for f in frames),
        "往返路线": (path == case.path and path[0] == start.location and path[-1] == final.location
                     and [f["Player"]["Location"] for f in arrivals] == list(path[1:])
                     and [tuple(k) for k, _ in groupby(journeys)] == list(zip(path, path[1:]))),
        "交易核验": _trades(records, case, before),
        "结余": final.seeds == seeds_after and final.money == start.money - case.bought * PRICES[case.seed],
        "退出菜单": not final.shop,
        "模型调用": (calls == sum(r["event"] == "model_response" for r in records)
                     == sum(e["calls"] for e in ends) == int(bool(case.planted))
                     and all(e["calls"] == 0 for e in ends[1:])),
    }
    if "SeedShop" in path and start.time < 900:
        checks["自然等待"] = final.time >= 900 and any(a["name"] == "wait_open" for a in actions)
    if repeat:
        checks["重复零动作"] = not actions and replace(start, time=final.time) == final
    done = [s for e in ends for s in e["completed"]]
    actual = [(a["name"], a["args"]) for a in actions if a["name"] not in (
        "travel", "wait_open", "shop_open", "shop_close", "buy_seed", "turn", "move", "choose_item")]
    grown = set()
    if start.location == final.location == "Farm":
        old, new = crops(before), crops(after)
        first, last = fields(before), fields(after)
        grown = new.keys() - old.keys()
        order = list(dict.fromkeys(d["target"] for d in done))
        steps, sent = expected_steps(order, case.seed)
        checks.update({
            "种植范围": len(grown) == case.planted and grown <= case.allowed and set(order) == grown,
            "存活且湿润": all(last[n]["tilled"] and last[n]["watered"] and not last[n]["obstacle"]
                           and last[n]["seed_id"] == new[n]["id"] == case.seed and new[n]["isWatered"]
                           and new[n]["current_phase"] == 0 and not new[n]["isDead"] for n in grown),
            "非目标地块": all(first[n] == last[n] for n in TILES.keys() - grown)
                         and all(new.get(n) == c for n, c in old.items()),
            "生产步骤": [(d["target"], d["skill"]) for d in done] == steps and actual == sent,
            "耗水与体力": start.water - final.water == len(grown - {"B6"}) and start.stamina - final.stamina
                         == 2 * (len(grown - {"B6"}) + len(grown - TILLED) + len(grown & {"B2", "B3"})),
        })
        inspect(after)
    else:
        checks["无生产"] = (not actual and not done and start.stamina == final.stamina and start.water == final.water)
    return {"task": case.text, "run_ids": [d.name for d in directories], "repeat": repeat, "path": path,
            "planted": sorted(grown), "bought": case.bought, "seeds": [start.seeds, final.seeds],
            "money": [start.money, final.money], "water": [start.water, final.water],
            "stamina": [start.stamina, final.stamina], "calls": calls, "shots": len(frames),
            "cost_yuan": sum(e["cost_yuan"] for e in ends) if all(e["cost_yuan"] is not None for e in ends) else None,
            "elapsed_ms": sum(e["elapsed_ms"] for e in ends),
            "failed": [k for k, ok in checks.items() if not ok]}


def interrupt(game: StarDojoAdapter, case: Case, partial: bool) -> Path:
    """仅在真实采购并提交断点后中断，下次从新的 CLI 进程恢复。"""
    from agent.memory.journey import JourneyMemory
    from agent.runners.journey import JourneyRunner

    track = JourneyMemory.track
    log = Recorder(RUNS)

    def checkpoint(memory, raw, *, uncertain=False):
        track(memory, raw, uncertain=uncertain)
        trip = memory.current
        if not uncertain and ((partial and trip.phase == "shopping" and trip.bought == 1)
                              or (not partial and trip.phase == "returning" and trip.location == "SeedShop"
                                  and trip.bought == case.bought)):
            raise KeyboardInterrupt

    print(f"[中断记录] {log.directory}", flush=True)
    with patch.object(JourneyMemory, "track", checkpoint):
        try:
            JourneyRunner(game, None, log).run(case.text)
        except KeyboardInterrupt:
            middle = inspect_world(game.observe())
            bought = 1 if partial else case.bought
            if (middle.location == "SeedShop" and middle.shop is partial
                    and middle.money == 500 - bought * 20 and middle.seeds == {"472": 2 + bought, "477": 0}):
                return log.directory
    raise StopRun("中断时的实际地图、菜单、金币或种子不符合预期。")


def execute(game: StarDojoAdapter, before: dict, case: Case, *, repeat=False, resume="") -> tuple[dict, dict]:
    with game_lock():
        current, previous = inspect_world(game.observe()), inspect_world(before)
        if current.time < previous.time or replace(current, time=previous.time) != previous:
            raise StopRun("执行前行程现场发生变化。")
        paths = [interrupt(game, case, resume == "partial-resume")] if resume else []
    task = "继续" if resume else case.text
    # 通过独立进程验证真实 CLI 路由、同局记忆和确认后的断点续作。
    with subprocess.Popen([sys.executable, "-u", "main.py", "agent", task], cwd=ROOT,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            print(line, end="", flush=True)
            if line.startswith("[记录] "):
                paths.append(Path(line.removeprefix("[记录] ").strip()))
    if (proc.returncode or len(paths) != 1 + bool(resume)
            or any(p.is_symlink() or p.resolve().parent != RUNS.resolve() for p in paths)):
        raise StopRun("任务未正常完成或未找到独立记录，保留现场。")
    with game_lock():
        after = game.observe()
    report = verify(paths, case, before, after, repeat=repeat)
    print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
    if report["failed"]:
        raise StopRun("核对失败，保留现场。")
    return after, report


def run(game: StarDojoAdapter, key: str, rounds: int) -> None:
    loads, reports = set(), []
    for name in (("auto", "lower", "kale", "stock", "no-buy", "budget", "split", *RESUME) if key == "all" else (key,)):
        count = rounds if name in ("lower", "auto") else 1
        cases = SPLIT if name == "split" else (CASES["auto" if name in RESUME else name],)
        for index in range(1, count + 1):
            print(f"\n[实机 {name} {index}/{count}]", flush=True)
            with game_lock():
                raw = load_sample(game)
            if raw["LoadId"] in loads:
                raise StopRun("前后两局读档标识重复。")
            loads.add(raw["LoadId"])
            initial = raw
            for case in cases:
                raw, report = execute(game, raw, case, resume=name if name in RESUME else "")
                reports.append(report)
                if name in ("auto", "lower") or case == SPLIT[1]:
                    raw, report = execute(game, raw, case, repeat=True)
                    reports.append(report)
                if case == SPLIT[2] and (fields(raw) != fields(initial) or crops(raw) != crops(initial)):
                    raise StopRun("分段返场后实验田发生变化。")
            with game_lock():
                if inspect(game.observe()) != inspect(raw) or game._request("exit_title") != b"Message received":
                    raise StopRun("退出前现场发生变化或无法返回标题页。")
                time.sleep(4)
                if game.observe().get("WorldReady") is not False:
                    raise StopRun("未能返回标题。")
            print(f"[已通过] {name} {index}/{count}，已返回标题。", flush=True)
    costs = [r["cost_yuan"] for r in reports]
    total = f"{sum(costs):.8f} 元" if None not in costs else "未知"
    print(f"[验收] {len(loads)} 局 · {len(reports)} 条任务 · {sum(r['calls'] for r in reports)} 次模型调用"
          f" · 命令耗时合计 {sum(r['elapsed_ms'] for r in reports)} ms · 估算费用 {total}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("all", *CASES, "split", *RESUME), default="all")
    parser.add_argument("--rounds", type=int, default=3, help="自主选地和下排采购各自的轮数")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds 必须是正整数。")
    run(StarDojoAdapter(), args.case, args.rounds)


if __name__ == "__main__":
    try:
        main()
    except (StopRun, AdapterError, OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"[停止] {exc}") from None
