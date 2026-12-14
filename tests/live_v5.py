"""手动运行 uv run python -m tests.live_v5。会操作独立 V5 实验档并产生百炼费用。"""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from game.adapter import AdapterError, StarDojoAdapter
from game.constants import PRODUCTION_ID
from game.observation import inspect, parse_point
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.paths import ROOT, RUNS
from tests.live_v3 import TILES, valid_png

BY_TILE = {value: name for name, value in TILES.items()}
LOWER = {f"B{i}" for i in range(1, 7)}
UPPER = {"A2", "A3", "A4", "A5"}
DEBRIS = {"B1": ("weeds", "674"), "B2": ("twig", "294"), "B3": ("stone", "343")}
BARE = {"A2", "A3", "B4"}
TILLED = {"A4", "A5", "B5", "B6"}


@dataclass(frozen=True)
class Case:
    text: str
    seed: str
    count: int
    allowed: set[str]


CASES = {
    "lower": Case("把下排六格可用土地全部种上防风草", "472", 6, LOWER),
    "auto": Case("帮我种五格防风草", "472", 5, LOWER | UPPER),
    "kale": Case("在上排种三格羽衣甘蓝", "477", 3, UPPER),
    "extra": Case("再种两格防风草", "472", 2, LOWER | UPPER),
}


def fields(raw: dict) -> dict[str, dict]:
    return {item["id"]: item for item in raw["LandTiles"]}


def crops(raw: dict) -> dict[str, dict]:
    # 背包可容纳性随拾取变化，不属于作物生长状态。
    return {BY_TILE[parse_point(c["position"])]: {k: v for k, v in c.items() if k != "can_store"}
            for c in raw["Crops"]}


def seeds(raw: dict) -> dict[str, int]:
    bag = raw["Player"]["Inventory"][:raw["MaxItems"]]
    return {seed: sum(i["Quantity"] for i in bag if i and i.get("ItemId") == seed) for seed in ("472", "477")}


def check_world(raw: dict) -> None:
    state = inspect(raw)
    if state.save_id != PRODUCTION_ID or not state.v5 or state.busy or state.drops_pending:
        raise StopRun("V5 实验档未就绪或仍有掉落待处理。")


def check_initial(raw: dict) -> None:
    check_world(raw)
    land, existing = fields(raw), crops(raw)
    if (raw["WaterLeft"] != 40 or raw["Player"]["Stamina"] != 270
            or parse_point(raw["Player"]["Position"]) != (64, 15)
            or seeds(raw) != {"472": 15, "477": 15}
            or set(existing) != TILES.keys() - LOWER - UPPER):
        raise StopRun("V5 起点、资源或作物范围与预设不符。")
    for name, tile in land.items():
        if ((parse_point(tile["position"]) != TILES[name])
                or (tile["obstacle"], tile["obstacle_id"]) != DEBRIS.get(name, (None, None))
                or tile["tillable"] != (name in BARE) or tile["plantable"] != (name in TILLED)
                or tile["tilled"] != (name in TILLED or name in existing)
                or tile["watered"] != (name == "B6")):
            raise StopRun(f"V5 原始地块 {name} 与预设不符。")
    for name, crop in existing.items():
        if (crop["isDead"] or crop["id"] != ("477" if name == "A1" else "472")
                or crop["isWatered"] or crop["ready_to_harvest"] != (name == "A1")):
            raise StopRun(f"V5 已有作物 {name} 与预设不符。")


def load_sample(game: StarDojoAdapter) -> dict:
    if game.observe().get("WorldReady") is not False:
        raise StopRun("请先返回标题页，验收不会退出已经打开的存档。")
    if game._request("load_game_record%AgentV5_596780005", timeout=15).lower() != b"true":
        raise StopRun("未收到 V5 读档确认。")
    for _ in range(30):
        time.sleep(.5)
        raw = game.observe()
        if raw.get("WorldReady") is False:
            continue
        if raw.get("SaveId") != PRODUCTION_ID:
            raise StopRun("载入存档与 V5 不符，停止操作。")
        if not raw.get("PlayerBusy"):
            check_initial(raw)
            return raw
    raise StopRun("等待 V5 样例载入超时。")


def expected_steps(targets: list[str], seed: str) -> tuple[list, list]:
    # 独立依据样例坐标计算必要步骤，不使用 Agent 的分类、预算或计划。
    steps, commands = [], []
    for name in targets:
        pos = TILES[name]
        if name in DEBRIS:
            kind, item_id = DEBRIS[name]
            steps.append((name, "clear_" + kind))
            commands.append(("clear_tile", [*pos, item_id]))
        if name not in TILLED:
            steps.append((name, "till_soil"))
            commands.append(("till_soil", list(pos)))
        steps.append((name, "plant_seed"))
        commands.append(("plant_seed", [*pos, seed]))
        if name != "B6":
            steps.append((name, "water_crop"))
            commands.append(("water_crop", [*pos, seed]))
    return steps, commands


def verify(directory: Path, case: Case, before: dict, after: dict, code: int, repeat: bool = False) -> dict:
    check_world(before)
    check_world(after)
    path = directory / "events.jsonl"
    with path.open(encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    if not records or records[0].get("event") != "task_start" or records[-1].get("event") != "task_end":
        raise StopRun(f"{directory.name} 缺少任务开始或结束记录。")
    first, last = records[0], records[-1]
    snapshots = [r for r in records if r["event"] == "snapshot"]
    actions = [r for r in records if r["event"] == "action"]
    calls = sum(r["event"] == "model_request" for r in records)
    replies = sum(r["event"] == "model_response" for r in records)
    done = last["completed"]
    old, new = crops(before), crops(after)
    grown = new.keys() - old.keys()
    start, end = fields(before), fields(after)
    prior, final = seeds(before), seeds(after)
    counts = Counter(item["skill"] for item in done)
    checks = {
        "任务结果": (code == 0 and first["version"] == 5 and first["task"] == case.text
                   and first["mode"] == "agent" and last["status"] == "success"
                   and not last.get("skipped") and not last.get("pending")),
        "同局观察": before["LoadId"] == after["LoadId"] and all(
            s["observation"]["LoadId"] == before["LoadId"] and s["observation"]["SaveId"] == PRODUCTION_ID
            for s in snapshots),
        "模型调用": calls == replies == last["calls"] == (0 if repeat else 1),
        "截图": bool(snapshots) and all(valid_png(directory, s.get("screenshot")) for s in snapshots),
    }
    if repeat:
        checks["重复任务零动作"] = not actions and not done and inspect(before) == inspect(after)
    else:
        # 目标集合取自游戏；按日志首次出现的地块顺序独立展开，检查逐格完成和实际发包一致。
        order = list(dict.fromkeys(d["target"] for d in done if d["target"] in grown))
        steps, commands = expected_steps(order, case.seed)
        sent = [(a["name"], a["args"]) for a in actions if a["name"] not in ("move", "choose_item", "turn")]
        checks.update({
            "目标数量与范围": len(grown) == case.count and grown <= case.allowed and set(order) == grown,
            "种植与浇水": all(
                end[n]["tilled"] and end[n]["watered"] and not end[n]["obstacle"]
                and end[n]["seed_id"] == new[n]["id"] == case.seed and new[n]["isWatered"]
                and new[n]["current_phase"] == 0 and not new[n]["isDead"] and not new[n]["ready_to_harvest"]
                for n in grown),
            "非目标地块": (all(end[n] == start[n] for n in TILES.keys() - grown)
                      and all(new.get(n) == c for n, c in old.items())),
            "种子消耗": all(prior[s] - final[s] == (case.count if s == case.seed else 0) for s in prior),
            "水量消耗": before["WaterLeft"] - after["WaterLeft"] == len(grown - {"B6"}),
            "体力消耗": before["Player"]["Stamina"] - after["Player"]["Stamina"]
                       == 2 * (len(grown - {"B6"}) + len(grown - TILLED) + len(grown & {"B2", "B3"})),
            "技能顺序": ([(d["target"], d["skill"]) for d in done] == steps
                     and all(d["result"] == "success" for d in done)),
            "实际动作": sent == commands,
            "播种记账": all(d["inventory_delta"] == {case.seed: -1} for d in done if d["skill"] == "plant_seed"),
        })
    return {
        "run_id": directory.name, "task": case.text, "repeat": repeat, "status": last["status"],
        "planted": sorted(grown), "skills": dict(counts), "seeds": [prior, final],
        "water_left": [before["WaterLeft"], after["WaterLeft"]],
        "stamina": [before["Player"]["Stamina"], after["Player"]["Stamina"]],
        "calls": calls, "elapsed_ms": last["elapsed_ms"], "cost_yuan": last["cost_yuan"],
        "shots": len(snapshots), "evidence": str(path),
        "failed": [label for label, ok in checks.items() if not ok],
    }


def execute(game: StarDojoAdapter, before: dict, case: Case, repeat: bool = False) -> tuple[dict, dict]:
    with game_lock():
        check_world(before)
        if inspect(game.observe()) != inspect(before):
            raise StopRun("执行前实验现场已变化。")
    paths = []
    # 使用当前虚拟环境启动独立 CLI 进程，实时转发进度，也验证跨命令 SQLite 记忆。
    with subprocess.Popen([sys.executable, "-u", "main.py", "agent", case.text], cwd=ROOT,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            print(line, end="", flush=True)
            if line.startswith("[记录] "):
                paths.append(Path(line.removeprefix("[记录] ").strip()))
    if len(paths) != 1 or paths[0].is_symlink() or paths[0].resolve().parent != RUNS.resolve():
        raise StopRun("未找到本次任务的独立记录。")
    with game_lock():
        after = game.observe()
    report = verify(paths[0], case, before, after, proc.returncode, repeat)
    print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
    if report["failed"]:
        raise StopRun("核对失败，保留当前现场。")
    return after, report


def check_resume(game: StarDojoAdapter) -> None:
    """在真实播种和 SQLite 提交完成后中断，第二次运行只允许给 B4 浇水。"""
    from agent.runners.production import ProductionRunner
    from runtime.recorder import Recorder

    class InterruptAfterPlant(ProductionRunner):
        def report(self, kind, message, **fields):
            super().report(kind, message, **fields)
            if kind == "production_step" and fields["skill"] == "plant_seed":
                raise KeyboardInterrupt

    with game_lock():
        before = load_sample(game)
        first = Recorder(RUNS)
        print("[播种记录]", first.directory)
        try:
            InterruptAfterPlant(game, None, first).run("在B4种防风草")
        except KeyboardInterrupt:
            pass
        else:
            raise StopRun("未在预期步骤中断。")
        middle = game.observe()
        check_world(middle)
        if (crops(middle).keys() - crops(before).keys() != {"B4"}
                or crops(middle)["B4"]["id"] != "472" or fields(middle)["B4"]["watered"]
                or seeds(middle) != {"472": 14, "477": 15} or middle["WaterLeft"] != 40):
            raise StopRun("中断时未确认 B4 已播未浇。")
        second = Recorder(RUNS)
        print("[续作记录]", second.directory)
        runner = ProductionRunner(game, None, second)
        done = runner.run("继续")
        after = game.observe()
        check_world(after)
        commands = [json.loads(line) for line in (second.directory / "events.jsonl").read_text().splitlines()]
        sent = [e["name"] for e in commands if e["event"] == "action"
                and e["name"] not in ("turn", "move", "choose_item")]
        if (runner.calls or sent != ["water_crop"] or [(d["skill"], d["target"]) for d in done] != [("water_crop", "B4")]
                or seeds(middle) != seeds(after) or not fields(after)["B4"]["watered"] or after["WaterLeft"] != 39
                or before["LoadId"] != after["LoadId"]
                or any(t != fields(after)[n] for n, t in fields(before).items() if n != "B4")):
            raise StopRun("续作核验失败，保留现场。")
        if inspect(game.observe()) != inspect(after) or game._request("exit_title") != b"Message received":
            raise StopRun("退出前状态变化或未收到退出确认。")
        time.sleep(4)
        if game.observe().get("WorldReady") is not False:
            raise StopRun("尚未回到标题页。")
        print("[已通过] B4 播种后中断，续作零模型调用，只浇水一次。")


def run(game: StarDojoAdapter, case_name: str, rounds: int) -> None:
    if case_name == "resume":
        return check_resume(game)
    loads, reports = set(), []
    for key in (("lower", "auto", "kale") if case_name == "all" else (case_name,)):
        count = 1 if key == "kale" else rounds
        for index in range(1, count + 1):
            print(f"\n[实机 {key} {index}/{count}] {CASES[key].text}", flush=True)
            with game_lock():
                before = load_sample(game)
            if before["LoadId"] in loads:
                raise StopRun("重复使用了上一局的读档标识。")
            loads.add(before["LoadId"])
            after, first = execute(game, before, CASES[key])
            if key == "kale":
                final, second = execute(game, after, CASES["extra"])
            else:
                final, second = execute(game, after, CASES[key], repeat=True)
            reports.extend([first, second])
            with game_lock():
                if inspect(game.observe()) != inspect(final) or game._request("exit_title") != b"Message received":
                    raise StopRun("退出前状态变化或未收到退出确认。")
                time.sleep(4)
                if game.observe().get("WorldReady") is not False:
                    raise StopRun("尚未回到标题页。")
            print(f"[已通过] {key} {index}/{count}，已返回标题。", flush=True)
    costs = [r["cost_yuan"] for r in reports]
    total = f"{sum(costs):.8f} 元" if None not in costs else "未知"
    print(f"[验收] {len(loads)} 局 · {len(reports)} 条命令 · {sum(r['calls'] for r in reports)} 次模型调用"
          f" · 命令耗时合计 {sum(r['elapsed_ms'] for r in reports)} ms · 估算费用 {total}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("all", "lower", "auto", "kale", "resume"), default="all")
    parser.add_argument("--rounds", type=int, default=3, help="下排和自主选地各自的验收轮数，羽衣甘蓝与追加任务仅一轮")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds 必须是正整数")
    run(StarDojoAdapter(), args.case, args.rounds)


if __name__ == "__main__":
    try:
        main()
    except (StopRun, AdapterError, OSError, KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"[停止] {exc}") from None
