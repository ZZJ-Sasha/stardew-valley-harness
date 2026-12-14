"""本地实验入口。只连接已经启动的 StarDojo 游戏。"""

import argparse
import fcntl
import sys
from pathlib import Path

from watering.adapter import AdapterError, StarDojoAdapter
from watering.evaluator import Goal, StopRun, inspect
from watering.harness import Harness
from watering.recorder import Recorder

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
GAME = Path.home() / "Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS"
MOD = Path.home() / "Library/Application Support/StardewHarness/Mods/StardojoMod"
SAVE = Path.home() / ".config/StardewValley/Saves/StarDojo_396780002"


def doctor(adapter: StarDojoAdapter) -> None:
    missing = []
    for name, files in (
        ("SMAPI", [GAME / "StardewModdingAPI", GAME / "StardewModdingAPI.dll"]),
        ("StarDojoMod", [MOD / "manifest.json", MOD / "StardojoMod.dll"]),
        ("Agent Farming", [SAVE / "SaveGameInfo", SAVE / SAVE.name]),
    ):
        if not all(path.is_file() for path in files):
            missing.append(name)
            print(f"[缺失] {name}")
        else:
            print(f"[文件] {name} 就绪")
    if missing:
        raise StopRun("请检查实验环境安装。")
    raw = adapter.observe()
    print(f"[连接] 127.0.0.1:{adapter.port} 已返回观察")
    if raw.get("WorldReady") is False:
        print("[提示] 游戏尚未载入，请手动选择 Agent Farming。")
        return
    state = inspect(raw)
    print(f"[就绪] Agent Farming · Farm {state.position}，角色{'正忙' if state.busy else '空闲'}")


def observe(adapter: StarDojoAdapter) -> None:
    raw = adapter.observe()
    state = inspect(raw)
    goal = Goal()
    log = Recorder(RUNS)
    log.snapshot(raw, step=0, phase="observe")
    print(f"[观察] Agent Farming · Farm {state.position}，面向{'上右下左'[state.facing]}方")
    print(f"[背包] 当前 {state.item}，体力 {state.stamina:g}")
    print(f"[农场] {len(state.crops)} 株存活，{sum(not wet for _, wet in state.crops.values())} 株未浇水")
    print(f"[记录] {log.directory}")
    print(f"[目标] {goal.tile} {'已浇水' if state.watered(goal) else '尚未浇水'}")


def water_one(adapter: StarDojoAdapter) -> None:
    RUNS.mkdir(exist_ok=True)
    with (RUNS / ".water-one.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StopRun("已有浇水任务运行中。") from None
        log = Recorder(RUNS)
        print(f"[记录] {log.directory}")
        Harness(adapter, log).run()


def main() -> int:
    commands = {"doctor": doctor, "observe": observe, "water-one": water_one}
    parser = argparse.ArgumentParser(description="StarDojo 单株浇水实验")
    parser.add_argument("command", choices=commands)
    command = parser.parse_args().command
    try:
        commands[command](StarDojoAdapter())
        return 0
    except KeyboardInterrupt:
        print("[停止] 已中断，不再发送指令。", file=sys.stderr)
        return 130
    except (AdapterError, StopRun, OSError) as exc:
        print(f"[停止] {exc}", file=sys.stderr)
        if isinstance(exc, AdapterError):
            print("请核对 ./start-game.command 启动的 SMAPI 窗口和插件日志。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
