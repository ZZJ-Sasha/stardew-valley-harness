"""本地实验入口。只连接已经启动的 StarDojo 游戏。"""

import argparse
import fcntl
import sys
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from watering.adapter import AdapterError, StarDojoAdapter
from watering.evaluator import Goal, JOURNEY_ID, SAMPLE_PLAYERS, StopRun, inspect
from watering.harness import Harness
from watering.recorder import Recorder

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
GAME = Path.home() / "Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS"
MOD = Path.home() / "Library/Application Support/StardewHarness/Mods/StardojoMod"
SAVE = Path.home() / ".config/StardewValley/Saves/StarDojo_396780002"
MIXED_SAVE = SAVE.parent / "AgentV4_496780004"
PRODUCTION_SAVE = SAVE.parent / "AgentV5_596780005"
JOURNEY_SAVE = SAVE.parent / f"AgentV6_{JOURNEY_ID}"


def journey_summary(raw: dict) -> str:
    from agent.navigation import inspect_world
    world = inspect_world(raw)
    return (f"Agent V6 · {world.location} {world.position} · {world.time // 100:02}:{world.time % 100:02}"
            f" · 金币 {world.money} G · 防风草 {world.seeds['472']} 颗 · 羽衣甘蓝 {world.seeds['477']} 颗"
            + (" · 皮埃尔商店菜单已打开" if world.shop else ""))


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
    if all((MIXED_SAVE / f).is_file() for f in (MIXED_SAVE.name, "SaveGameInfo")):
        print("[文件] Agent V4 混合样例就绪")
    else:
        print("[提示] 缺少 Agent V4 混合样例，仍可使用原实验档。")
    ready = all((PRODUCTION_SAVE / f).is_file() for f in (PRODUCTION_SAVE.name, "SaveGameInfo"))
    print("[文件] Agent V5 生产样例就绪" if ready else "[提示] 缺少 Agent V5 生产样例。")
    ready = all((JOURNEY_SAVE / f).is_file() for f in (JOURNEY_SAVE.name, "SaveGameInfo"))
    print("[文件] Agent V6 采购样例就绪" if ready else "[提示] 缺少 Agent V6 采购样例。")
    raw = adapter.observe()
    print(f"[连接] 127.0.0.1:{adapter.port} 已返回观察")
    if raw.get("WorldReady") is False:
        print("[提示] 跨图采购选 Agent V6，种植选 Agent V5，综合管理选 Agent V4，原样例选 Agent Farming。")
        return
    if raw.get("SaveId") == JOURNEY_ID:
        summary = journey_summary(raw)
        if raw["Player"]["Location"] == "Farm":
            inspect(raw)
        print(f"[插件] V6 跨地图导航与自主采购\n[就绪] {summary}")
        return
    state = inspect(raw)
    print(f"[插件] {'V5 农业生产' if state.v5 else 'V4 采收与浇水' if state.v4 else 'V2 动态目标' if state.v2 else 'V1 单株模式'}")
    print(f"[就绪] {SAMPLE_PLAYERS[state.save_id]} · Farm {state.position}，角色{'正忙' if state.busy else '空闲'}")


def observe(adapter: StarDojoAdapter) -> None:
    raw = adapter.observe()
    if raw.get("SaveId") == JOURNEY_ID:
        print(f"[行程] {journey_summary(raw)}")
        if raw["Player"]["Location"] != "Farm":
            log = Recorder(RUNS)
            log.snapshot(raw, step=0, phase="observe")
            print(f"[记录] {log.directory}")
            return
    state = inspect(raw)
    goal = Goal()
    log = Recorder(RUNS)
    log.snapshot(raw, step=0, phase="observe")
    print(f"[观察] {SAMPLE_PLAYERS[state.save_id]} · Farm {state.position}，面向{'上右下左'[state.facing]}方")
    print(f"[背包] 当前 {state.item}，体力 {state.stamina:g}")
    print(f"[农场] {len(state.crops)} 株存活，{sum(not wet for _, wet in state.crops.values())} 株未浇水")
    print(f"[记录] {log.directory}")
    if state.v4:
        from agent.world import Farm
        print(f"[分类] {Farm(state).survey()}")
        if state.v5:
            from agent.production_runner import land_report
            print(land_report(Farm(state)))
    elif goal.tile in state.crops:
        print(f"[目标] {goal.tile} {'已浇水' if state.watered(goal) else '尚未浇水'}")


@contextmanager
def game_lock(root: Path | None = None):
    # 单株和批量任务共享同一个游戏实例，不能交错下发动作。
    if root is None:
        root = RUNS
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".water-one.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StopRun("已有农场任务运行中。") from None
        yield


def dispatch(text: str, adapter: StarDojoAdapter, log: Recorder, *, preview=False,
             authorize=None, choose=None) -> list:
    """调用方持有 game_lock。面板注入购买确认及后续任务选择，命令行保留原交互。"""
    from agent.batch import BatchRunner
    from agent.care import CareTask
    from agent.care_runner import CareRunner
    from agent.choices import offer
    from agent.dispatch import resolve
    from agent.journey_plan import JourneyTask, handles
    from agent.production import ProductionTask
    from agent.production_runner import ProductionRunner

    raw = adapter.observe() if handles(text) else None
    task = resolve(text, raw, log.directory.parent)
    if isinstance(task, JourneyTask):
        from agent.journey import JourneyRunner
        runner = JourneyRunner(adapter, None, log, authorize=authorize)
    elif isinstance(task, ProductionTask):
        runner = ProductionRunner(adapter, None, log)
    elif isinstance(task, CareTask):
        runner = CareRunner(adapter, None, log, choose=choose)
    else:
        runner = BatchRunner(adapter, None, log, offer=partial(offer, choose=choose))
    return runner.run(text, preview=preview)


def command_line():
    parser = argparse.ArgumentParser(description="星露谷实验农场 · 规则操作与百炼决策")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="检查本机安装及游戏连接")
    commands.add_parser("observe", help="读取样例农场状态和截图")
    commands.add_parser("water-one", help="按原有规则给 (64, 18) 浇水")
    for name, help_text in (("plan", "只预览路线、目标与资源预算"), ("agent", "检查、导航、采购、开垦、种植、采收或浇水")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("task", help="中文任务，例如“成熟的收获，缺水的浇水”")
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
                    dispatch(args.task, adapter, log, preview=args.command == "plan")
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
