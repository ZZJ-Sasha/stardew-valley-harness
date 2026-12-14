"""手动执行 uv run python -m tests.live_v3。从标题载入一次样例，六轮共用同一局，会产生模型费用。"""

import json
import subprocess
import time
from pathlib import Path

from game.adapter import AdapterError, StarDojoAdapter
from game.models import Observation
from game.observation import inspect
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.paths import ROOT, RUNS
from tests.live_acceptance import load_sample

# 验收答案独立于模型、路线规划和任务记忆。空集合表示只检查，不发游戏动作。
CASES = (
    ("浇上排最右边三株", {"A7", "A8", "A9"}),
    ("再浇三株", {"A4", "A5", "A6"}),
    ("检查农场还有多少株没有浇水", set()),
    ("把上排剩下的全部浇完", {"A1", "A2", "A3"}),
    ("把下排全部浇完", {"B1", "B2", "B3", "B4", "B5", "B6", "B7"}),
    ("检查有没有漏浇", set()),
)
TILES = {f"A{i}": (58 + i, 18) for i in range(1, 10)}
TILES.update({f"B{i}": (58 + i, 19) for i in range(1, 8)})


def wet_ids(state: Observation) -> set[str]:
    if not state.v2 or state.busy or state.crops.keys() != set(TILES.values()):
        raise StopRun("角色未就绪或样例作物范围发生变化。")
    return {name for name, tile in TILES.items() if state.crops[tile][1]}


def valid_png(directory: Path, name: str | None) -> bool:
    if not name or Path(name).name != name or not name.endswith(".png"):
        return False
    path = directory / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size < 45:
        return False
    with path.open("rb") as image:
        header = image.read(8)
        image.seek(-12, 2)
        return header == b"\x89PNG\r\n\x1a\n" and image.read() == b"\0\0\0\0IEND\xae\x42\x60\x82"


def verify(directory: Path, task: str, expected: set[str], before: Observation,
           after: Observation, returncode: int) -> dict:
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    if not events or events[-1].get("event") != "task_end":
        raise StopRun(f"{directory.name} 没有最终 task_end。")
    end = events[-1]
    done = end.get("completed", [])
    shots = [e.get("screenshot") for e in events if e["event"] == "snapshot"]
    actions = [e for e in events if e["event"] == "action"]
    sent = [tuple(e["args"]) for e in actions if e["name"] == "water_crop"]
    targets = {(*TILES[name], before.crops[TILES[name]][0]) for name in expected}
    wet_before, wet_after = wet_ids(before), wet_ids(after)
    dry = TILES.keys() - wet_after
    count = len(expected)
    checks = {
        "任务结果": (returncode == 0 and events[0].get("task") == task and end.get("status") == "success"
                     and len(done) == count and set(done) == expected),
        "湿格": (not wet_before.intersection(expected) and wet_after == wet_before | expected
                 and all(before.crops[p][0] == after.crops[p][0] for p in before.crops)),
        "消耗": (before.water_left - after.water_left == count and before.stamina - after.stamina == 2 * count),
        "动作": (len(sent) == count and set(sent) == targets and not any(e["name"] == "use" for e in actions)),
        "截图": bool(shots) and all(valid_png(directory, name) for name in shots),
    }
    if expected:
        checks["模型调用"] = end.get("calls") == 1
    else:
        # 报告必须与实机一致，且不能移动、切换工具或花费模型调用。
        surveys = [e for e in events if e["event"] == "survey"]
        checks["只读"] = (before == after and not actions and end.get("calls") == 0
                          and not any(e["event"] in ("model_request", "model_response") for e in events))
        checks["盘点"] = bool(surveys) and (
            sorted(surveys[-1]["dry"]) == sorted(dry) and sorted(surveys[-1]["wet"]) == sorted(wet_after)
            and surveys[-1]["water_left"] == after.water_left and surveys[-1]["stamina"] == after.stamina)
    return {
        "run_id": directory.name, "task": task, "status": end["status"],
        "completed": done, "count": len(done), "wet_before": sorted(wet_before),
        "wet_after": sorted(wet_after), "dry_count": len(dry), "shots": len(shots),
        "water_left": [before.water_left, after.water_left], "stamina": [before.stamina, after.stamina],
        "calls": end["calls"], "cost_yuan": end["cost_yuan"], "elapsed_ms": end["elapsed_ms"],
        "failed": [label for label, passed in checks.items() if not passed],
    }


def main() -> None:
    game = StarDojoAdapter()
    with game_lock():
        last = load_sample(game)
    results = []
    for number, (task, expected) in enumerate(CASES, 1):
        before = inspect(game.observe())
        if before != last:
            raise StopRun("两轮间游戏状态发生变化，停止验收。")
        wet_ids(before)
        print(f"\n[实机 {number}/{len(CASES)}] {task}", flush=True)
        proc = subprocess.run(["uv", "run", "python", "main.py", "agent", task],
                              cwd=ROOT, stdout=subprocess.PIPE, text=True)
        print(proc.stdout, flush=True)
        paths = [line.removeprefix("[记录] ") for line in proc.stdout.splitlines() if line.startswith("[记录] ")]
        if len(paths) != 1 or (directory := Path(paths[0]).resolve()).parent != RUNS.resolve():
            raise StopRun("未找到本次任务的独立记录。")
        last = inspect(game.observe())
        report = verify(directory, task, expected, before, last, proc.returncode)
        print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
        if report["failed"]:
            raise StopRun("核对失败，保留现场，不再执行后续步骤。")
        results.append(report)

    # 只有六轮通过且最后状态没有变化，才从实验档退到标题。
    with game_lock():
        if inspect(game.observe()) != last or game._request("exit_title") != b"Message received":
            raise StopRun("无法安全退出样例，请检查游戏状态。")
        time.sleep(4)
        if game.observe().get("WorldReady") is not False:
            raise StopRun("尚未回到标题页。")
    print(f"[验收] 通过 {len(results)}/{len(CASES)}，16 株全部浇完，已返回标题。")


if __name__ == "__main__":
    try:
        main()
    except (StopRun, AdapterError, OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"[停止] {exc}") from None
