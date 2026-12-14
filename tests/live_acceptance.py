"""手动启动的九轮实机验收，会调用百炼并反复重载官方样例。单元测试不运行此模块。"""

import json
import subprocess
import sys
import time
from pathlib import Path

from runtime.errors import StopRun
from runtime.paths import ROOT, RUNS
from watering.adapter import StarDojoAdapter
from watering.evaluator import inspect

CASES = {
    "浇上排最右边的三株作物": {(65, 18), (66, 18), (67, 18)},
    "浇下排最左边的两株作物": {(59, 19), (60, 19)},
    "浇距离我最近的一株作物": {(64, 18)},
}


def load_sample(game: StarDojoAdapter):
    # 只从标题页面打开指定样例，已有存档在运行时绝不自动重置。
    if game.observe().get("WorldReady") is not False:
        raise StopRun("请先自行退回标题页。")
    if game._request("load_game_record%StarDojo_396780002", timeout=15).lower() != b"true":
        raise StopRun("样例载入请求未获确认。")
    for _ in range(24):
        time.sleep(.5)
        raw = game.observe()
        if raw.get("WorldReady") is False or raw.get("PlayerBusy"):
            continue
        state = inspect(raw)
        if (state.v2 and state.position == (64, 15) and state.item == "Axe"
                and state.water_left == 40 and state.stamina == 270 and len(state.crops) == 16
                and not any(wet for _, wet in state.crops.values())):
            return state
        raise StopRun("不是指定的初始状态，放弃测试。")
    raise StopRun("等待实验档就绪超时。")


def verify(directory: Path, task: str, before, after) -> dict:
    records = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
    end = records[-1]
    # 验收使用预先定义的坐标集合和独立回读，不复用模型选点或任务判分逻辑。
    wet = {p for p, (_, watered) in after.crops.items() if watered}
    shots = [r.get("screenshot") for r in records if r["event"] == "snapshot"]
    sent = [r["args"] for r in records if r["event"] == "action" and r["name"] == "water_crop"]
    expected = CASES[task]
    passed = (end.get("event") == "task_end" and end.get("status") == "success"
              and records[0]["task"] == task and wet == expected
              and len(sent) == len(expected) and {tuple(p[:2]) for p in sent} == expected
              and before.water_left - after.water_left == len(expected)
              and before.crops.keys() == after.crops.keys()
              and all(before.crops[p][0] == after.crops[p][0] for p in before.crops)
              and shots and all(pic and (directory / pic).is_file() for pic in shots))
    return {"run_id": directory.name, "task": task, "passed": bool(passed),
            "wet": sorted(wet), "shots": len(shots), "result": end}


def main() -> None:
    game = StarDojoAdapter()
    results = []
    for task in CASES:
        for round_id in range(1, 4):
            before = load_sample(game)
            print(f"\n[实机 {round_id}/3] {task}", flush=True)
            proc = subprocess.run([sys.executable, "-u", "main.py", "agent", task],
                                  cwd=ROOT, stdout=subprocess.PIPE, text=True)
            print(proc.stdout, flush=True)
            first = proc.stdout.splitlines()[0]
            directory = Path(first.removeprefix("[记录] ")).resolve()
            if directory.parent != RUNS.resolve():
                raise StopRun("未找到本次任务的独立记录。")
            after = inspect(game.observe())
            report = verify(directory, task, before, after)
            report["passed"] = report["passed"] and proc.returncode == 0
            results.append(report)
            print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
            if after.busy or game._request("exit_title") != b"Message received":
                raise StopRun("无法安全退出样例，请检查游戏状态。")
            time.sleep(4)
            if game.observe().get("WorldReady") is not False:
                raise StopRun("尚未回到标题页。")
    count = sum(item["passed"] for item in results)
    print(f"[验收] 通过 {count}/{len(results)}")
    if count != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
