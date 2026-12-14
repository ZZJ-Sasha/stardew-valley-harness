"""操作真实实验游戏与百炼。仅从标题或初始 V6 现场开始，通过面板 API 验收，不保存。"""

import argparse
import json
import time
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from game.adapter import AdapterError, StarDojoAdapter
from game.constants import JOURNEY_ID
from game.observation import inspect
from game.world import inspect_world
from runtime.errors import StopRun
from runtime.lock import game_lock
from runtime.paths import RUNS
from runtime.recorder import Recorder
from tests import live_v4, live_v6

ORIGIN = "http://127.0.0.1:10784"
AUTO = live_v6.CASES["auto"]
CASES = {
    "auto": AUTO,
    "lower": live_v6.CASES["lower"],
    "no-buy": replace(live_v6.CASES["no-buy"], text=AUTO.text),
    "buy": replace(live_v6.SPLIT[1], path=live_v6.OUT),
    "care": live_v6.Case(live_v4.TASK, 0, 0),
    "partial-resume": AUTO,
    "resume": AUTO,
}


def check(condition, reason):
    if not condition:
        raise StopRun(reason)


def request(client, path, body=None):
    response = client.get(path) if body is None else client.post(path, json=body)
    check(response.is_success, f"{path} 返回 {response.status_code}，{response.text[:250]}")
    return response.json()


def submit(client, text, purchase, *, stock=False, stop_at=""):
    """只有报价符合指定案例才确认。断点等候真实停止请求，不伪造执行结果。"""
    quote = request(client, "/api/tasks/prepare", {"text": text})
    check(quote["purchase"] == purchase and (not purchase or quote["price"] == 20 and quote["seed"] == "472"),
          "面板给出的购买品种、数量或单价与预期不同。")
    if stock:
        check(quote["stockFeasible"] == 2, "库存方案应能种两格。")
    decision = "stock" if stock else "purchase" if purchase else "execute"
    path = "/api/tasks/resume" if text == "继续" else "/api/tasks"

    directories = []
    reached, release = Event(), Event()
    record = Recorder.record

    def observe_event(log, event, **data):
        record(log, event, **data)
        if event == "task_start":
            directories.append(log.directory)
        if event == "journey_progress" and (
                stop_at == "partial-resume" and data["phase"] == "shopping" and data["bought"] == 1
                or stop_at == "resume" and data["phase"] == "returning" and data["location"] == "SeedShop"):
            # 此事件在交易/关店检查点落盘之后发布，下一条动作之前由面板发出停止请求。
            reached.set()
            check(release.wait(15), "等待面板发出停止请求超时。")

    with patch.object(Recorder, "record", observe_event):
        task = request(client, path, {"token": quote["token"], "decision": decision})
        ident = task["id"]
        last = None
        deadline = time.monotonic() + 600
        while True:
            if reached.is_set() and not release.is_set():
                request(client, f"/api/tasks/{ident}/stop", {})
                release.set()
            if time.monotonic() >= deadline:
                request(client, f"/api/tasks/{ident}/stop", {})
                raise StopRun("任务超时，已请求面板停止。")
            task = request(client, "/api/tasks/current")["task"]
            check(task and task["id"] == ident, "面板当前任务发生变化。")
            progress = (task["status"], task["phase"], task["location"], task["bought"], task["resolved"])
            if progress != last:
                print("[进度]", *progress, flush=True)
                last = progress
            if task["status"] not in ("running", "stopping"):
                break
            time.sleep(.5)
    check(not stop_at or release.is_set(), f"未抵达指定断点。{task['reason']}")
    check(len(directories) == 1 and directories[0].parent.resolve() == RUNS.resolve()
          and not directories[0].is_symlink(), "面板任务未产生独立的本地记录。")
    return task, directories[0]


def execute(client, game, name, before, repeat=False):
    case = CASES[name]
    stop_at = name if name in live_v6.RESUME else ""
    stock = name == "no-buy"
    quote = 0 if repeat else AUTO.bought if stock else case.bought
    task, log = submit(client, case.text, quote, stock=stock, stop_at=stop_at)
    paths = [log]
    if stop_at:
        with game_lock():
            middle = inspect_world(game.observe())
        count = 1 if name == "partial-resume" else 3
        check(task["status"] == "stopped" and task["bought"] == count and middle.location == "SeedShop"
              and middle.shop == (count == 1) and middle.money == 500 - count * 20
              and middle.seeds == {"472": 2 + count, "477": 0}, "停止后的菜单、交易或面板进度不符。")
        resume = request(client, "/api/state")["resume"]
        check(resume and resume["bought"] == count and resume["purchase"] == 3, "面板未正确恢复跨图进度。")
        task, log = submit(client, "继续", 3 - count)
        paths.append(log)

    with game_lock():
        after = game.observe()
    check(task["status"] == case.status, f"任务结果异常。{task['reason']}")
    if name == "care":
        report = live_v4.verify(log, before, after, 0, repeat)
        check((task["harvested"], task["watered"]) == (6, 4), "面板汇总收获或浇水结果错误。")
    else:
        report = live_v6.verify(paths, case, before, after, repeat=repeat)
        check(task["bought"] == report["bought"] and task["spent"] == report["bought"] * 20
              and task["location"] == report["path"][-1], "面板交易或位置与游戏结果不同。")
        if case.planted and not repeat:
            check(task["resolved"] == case.planted and task["expected"] == (5 if stock else case.planted),
                  "面板地块完成数或目标数量错误。")
    print("[核对]", json.dumps(report, ensure_ascii=False), flush=True)
    check(not report["failed"], "面板任务未通过实机核对。")
    return after


def exit_sample(game, expected):
    """仅退出已核实的同一实验现场。单买后角色仍在商店，用行程状态核实。"""
    current = game.observe()
    if expected["SaveId"] == JOURNEY_ID:
        old, now = inspect_world(expected), inspect_world(current)
        check(not now.shop and now.time >= old.time and now == replace(old, time=now.time), "行程现场已变化。")
        if now.location == "Farm":
            check(inspect(current) == inspect(expected), "农场现场已变化。")
    else:
        live_v4.check_world(expected)
        check(inspect(current) == inspect(expected), "混合农场现场已变化。")
    check(game._request("exit_title") == b"Message received", "未收到返回标题确认。")
    time.sleep(4)
    check(game.observe().get("WorldReady") is False, "未返回标题。")


def run(client, game, key, restore_v6=False):
    loads = set()
    with game_lock():
        current = game.observe()
        if current.get("WorldReady") is not False:
            live_v6.check_initial(current)
            loads.add(current["LoadId"])
            exit_sample(game, current)
    for name in (CASES if key == "all" else (key,)):
        print(f"[面板验收] {name}", flush=True)
        with game_lock():
            raw = (live_v4 if name == "care" else live_v6).load_sample(game)
        scene = request(client, "/api/state")
        check(scene["ready"] and scene["location"] == "Farm", "面板未连接实验农场。")
        if name == "care":
            check((scene["harvest"], scene["thirsty"]) == (6, 4), "V4 面板初始盘点错误。")
        else:
            check(raw["LoadId"] not in loads, "重复读档标识。")
            loads.add(raw["LoadId"])
            check((scene["harvest"], scene["thirsty"], scene["available"], scene["money"]) == (1, 5, 10, 500),
                  "V6 面板初始盘点错误。")
        final = execute(client, game, name, raw)
        if name == "auto":
            final = execute(client, game, name, final, repeat=True)
        with game_lock():
            exit_sample(game, final)
        print(f"[已通过] {name}，已返回标题。", flush=True)
    if restore_v6:
        with game_lock():
            fresh = live_v6.load_sample(game)
        check(fresh["LoadId"] not in loads, "恢复时读档标识未变化。")
        print("[就绪] 已载入新的 V6 初始农场。")


def main():
    from web.app import create_app
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("all", *CASES), default="auto")
    parser.add_argument("--restore-v6", action="store_true", help="全部通过后重新载入 V6 初始农场")
    args = parser.parse_args()
    with TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        run(client, StarDojoAdapter(), args.case, args.restore_v6)


if __name__ == "__main__":
    try:
        main()
    except (StopRun, AdapterError, OSError, KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"[停止] {exc} 保留现场。") from None
