"""手动运行 uv run python -m tests.live_v4。真实游戏、真实百炼调用，三轮都从标题页载入 V4。"""

import json
import subprocess
import time
from pathlib import Path

from game.adapter import AdapterError, StarDojoAdapter
from game.constants import MIXED_ID
from game.observation import inspect, parse_point
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.paths import ROOT, RUNS
from tests.live_v3 import TILES, valid_png

TASK = "成熟的收获，缺水的浇水"
GRAB = {"A2", "A3", "B1", "B2", "B3"}
SCYTHE = {"A1"}
WATER = {"A4", "A5", "B4", "B5"}
HEALTHY = {"A6", "A8", "A9", "B6"}
EMPTY = {"A7", "B7"}
HARVEST = GRAB | SCYTHE
BY_TILE = {tile: name for name, tile in TILES.items()}


def check_world(raw: dict) -> None:
    state = inspect(raw)
    if state.save_id != MIXED_ID or not state.v4 or state.busy:
        raise StopRun("目标必须是已就绪的 Agent V4 单人农场。")


def cells(raw: dict) -> dict[str, dict]:
    # 验收只用预定坐标和插件原始字段，不能用 Agent 自己的分类结果作答案。
    check_world(raw)
    return {BY_TILE[parse_point(c["position"])]: c for c in raw["Crops"]}


def products(raw: dict) -> dict[str, int]:
    # 同一个产物可能分散在多个品质堆叠中。
    totals = {"24": 0, "250": 0}
    for item in raw["Player"]["Inventory"][:raw["MaxItems"]]:
        if item and item.get("ItemId") in totals:
            totals[item["ItemId"]] += item["Quantity"]
    return totals


def check_initial(raw: dict) -> None:
    tiles = cells(raw)
    if (raw["WaterLeft"] != 40 or raw["Player"]["Stamina"] != 270
            or parse_point(raw["Player"]["Position"]) != (64, 15)
            or set(tiles) != set(TILES) - EMPTY or any(products(raw).values())):
        raise StopRun("混合样例起点、资源、空格或背包与原始状态不一致。")
    for name, crop in tiles.items():
        seed, product, method = ("477", "250", "scythe") if name in SCYTHE else ("472", "24", "grab")
        if (crop["isDead"] or crop["regrows"] or crop["id"] != seed
                or crop["harvest_item_id"] != product or crop["harvest_method"] != method
                or crop["ready_to_harvest"] != (name in HARVEST)
                or crop["isWatered"] != (name in HEALTHY | {"A3", "B3"})
                or (name in WATER and not crop["needs_watering"])):
            raise StopRun(f"混合样例 {name} 的成熟度、干湿或产物不符合预期。")


def load_sample(game: StarDojoAdapter) -> dict:
    if game.observe().get("WorldReady") is not False:
        raise StopRun("请先返回标题页，验收不会替你退出已载入的游戏。")
    if game._request("load_game_record%AgentV4_496780004", timeout=15).lower() != b"true":
        raise StopRun("未收到混合样例载入确认。")
    for _ in range(30):
        time.sleep(.5)
        raw = game.observe()
        if raw.get("WorldReady") is False:
            continue
        if raw.get("SaveId") != MIXED_ID:
            raise StopRun("加载的不是 V4 样例，停止操作。")
        if not raw.get("PlayerBusy"):
            check_initial(raw)
            return raw
    raise StopRun("等待 V4 样例载入超时。")


def verify(directory: Path, before: dict, after: dict, code: int, repeat: bool) -> dict:
    start, end = cells(before), cells(after)
    products_before, products_after = products(before), products(after)
    gained = {key: products_after[key] - products_before[key] for key in products_before}
    records = [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    if not records or records[0].get("event") != "task_start" or records[-1].get("event") != "task_end":
        raise StopRun(f"{directory.name} 缺少任务开始或结束记录。")
    last = records[-1]
    snapshots = [r.get("screenshot") for r in records if r["event"] == "snapshot"]
    calls = sum(r["event"] == "model_request" for r in records)
    completed = last.get("completed", [])
    removed = start.keys() - end.keys()
    newly_wet = {name for name in start.keys() & end.keys()
                 if not start[name]["isWatered"] and end[name]["isWatered"]}
    checks = {
        "任务状态": code == 0 and records[0].get("task") == TASK and last["status"] == "success",
        "模型调用": calls == last["calls"] == (0 if repeat else 1),
        "截图": bool(snapshots) and all(valid_png(directory, shot) for shot in snapshots),
    }
    if repeat:
        checks["重复任务零操作"] = (
            not completed and inspect(before) == inspect(after)
            and not any(e["event"] in ("action", "model_response") for e in records)
        )
    else:
        check_initial(before)
        expected = ({("harvest_crop", n) for n in GRAB} | {("harvest_with_scythe", n) for n in SCYTHE}
                    | {("water_crop", n) for n in WATER})
        checks["技能和编号"] = (len(completed) == len(expected)
                            and all(item["result"] == "success" for item in completed)
                            and {(item["skill"], item["target"]) for item in completed} == expected)
        checks["收获格"] = removed == HARVEST and end.keys() == WATER | HEALTHY
        checks["浇水格"] = newly_wet == WATER and before["WaterLeft"] - after["WaterLeft"] == 4
        checks["产物入袋"] = gained["24"] >= 5 and gained["250"] >= 1
        checks["产物记账"] = all(
            sum(item["inventory_delta"].get(key, 0) for item in completed) == count
            for key, count in gained.items()
        )
        # 背包可容纳性会随入袋发生变化，不能用它判断邻格是否受影响。
        stable = ("id", "isDead", "current_phase", "ready_to_harvest", "harvest_method", "harvest_item_id")
        checks["其他作物"] = all(
            name in start and crop["isWatered"] and all(crop[k] == start[name][k] for k in stable)
            for name, crop in end.items()
        )
    return {
        "run_id": directory.name, "repeat": repeat, "status": last["status"], "calls": calls,
        "harvested": sorted(removed), "watered": sorted(newly_wet), "inventory_delta": gained,
        "water_left": [before["WaterLeft"], after["WaterLeft"]],
        "stamina": [before["Player"]["Stamina"], after["Player"]["Stamina"]],
        "cost_yuan": last.get("cost_yuan"), "elapsed_ms": last.get("elapsed_ms"),
        "shots": len(snapshots), "evidence": str(directory / "events.jsonl"),
        "failed": [key for key, passed in checks.items() if not passed],
    }


def execute(game: StarDojoAdapter, before: dict, repeat: bool) -> dict:
    with game_lock():
        if inspect(game.observe()) != inspect(before):
            raise StopRun("执行前农场已变化，停止验收。")
    proc = subprocess.run(["uv", "run", "python", "main.py", "agent", TASK], cwd=ROOT,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    print(proc.stdout, flush=True)
    paths = [line.removeprefix("[记录] ") for line in proc.stdout.splitlines() if line.startswith("[记录] ")]
    if len(paths) != 1 or (directory := Path(paths[0]).resolve()).parent != RUNS.resolve():
        raise StopRun("未找到当前任务记录。")
    with game_lock():
        after = game.observe()
    report = verify(directory, before, after, proc.returncode, repeat)
    print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
    if report["failed"]:
        raise StopRun("现场与验收目标不符，保留现场，不再继续。")
    return after


def main() -> None:
    game = StarDojoAdapter()
    for number in range(1, 4):
        print(f"\n[实机 {number}/3] {TASK}", flush=True)
        with game_lock():
            before = load_sample(game)
        after = execute(game, before, repeat=False)
        final = execute(game, after, repeat=True)
        # 仅在两次核验均成功且仍是同一实验现场时退出标题，不保存本轮进度。
        with game_lock():
            if inspect(game.observe()) != inspect(final) or game._request("exit_title") != b"Message received":
                raise StopRun("状态变化或未能正常退出样例。")
            time.sleep(4)
            if game.observe().get("WorldReady") is not False:
                raise StopRun("尚未回到标题界面。")
        print(f"[已通过] {number}/3，已返回标题。", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (StopRun, AdapterError, OSError, KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"[停止] {exc}") from None
