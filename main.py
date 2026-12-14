"""本地实验入口。只连接已经启动的 StarDojo 游戏。"""

import argparse
import fcntl
import sys
from contextlib import closing, contextmanager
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
    print(f"[插件] {'V2 动态目标' if state.v2 else 'V1 单株模式'}")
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


@contextmanager
def game_lock():
    # V1 和 V2 共享同一个游戏实例，两个进程不能交错下发动作。
    RUNS.mkdir(exist_ok=True)
    with (RUNS / ".water-one.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StopRun("已有浇水任务运行中。") from None
        yield


def command_line():
    parser = argparse.ArgumentParser(description="星露谷实验农场 · 规则操作与百炼决策")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="检查本机安装及游戏连接")
    commands.add_parser("observe", help="读取样例农场状态和截图")
    commands.add_parser("water-one", help="按原有规则给 (64, 18) 浇水")
    for name, help_text in (("plan", "只预览模型的第一步"), ("agent", "让模型逐株决策并执行")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("task", help="中文浇水任务，例如“浇上排最右三株”")
    commands.add_parser("replay", help="离线回放本地轨迹").add_argument("run_id")
    return parser.parse_args()


def main() -> int:
    args = command_line()
    try:
        if args.command == "replay":
            from agent.replay import replay
            replay(RUNS, args.run_id)
            return 0
        adapter = StarDojoAdapter()
        if args.command == "doctor":
            doctor(adapter)
        elif args.command == "observe":
            observe(adapter)
        else:
            with game_lock():
                log = Recorder(RUNS)
                print(f"[记录] {log.directory}")
                if args.command == "water-one":
                    Harness(adapter, log).run()
                else:
                    # 即使没配置百炼密钥，旧版规则模式和回放也可以独立运行。
                    from agent.model import Bailian
                    from agent.runner import AgentRunner
                    with closing(Bailian()) as model:
                        AgentRunner(adapter, model, log).run(args.task, preview=args.command == "plan")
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
