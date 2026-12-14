"""离线回放本地轨迹。只读取已有记录，不初始化游戏或模型客户端。"""

import json
import re
from pathlib import Path

from watering.evaluator import StopRun

_SKILLS = {"harvest_crop": "采摘", "harvest_with_scythe": "镰刀收割", "water_crop": "浇水"}
_GROUPS = {**_SKILLS, "healthy": "健康", "empty": "空地", "dead": "枯死"}
_ORDERS = {"harvest_first": "先收获", "water_first": "先浇水", "interleave": "交替收获和浇水"}
_ROUTES = {"left_to_right": "从左到右", "right_to_left": "从右到左",
           "nearest_first": "就近", "snake": "蛇形"}
_PRODUCTS = {"24": "防风草", "250": "羽衣甘蓝"}


def _step(item: dict) -> str:
    return f"{_SKILLS[item['skill']]} {item['target']}"


def _gains(delta: dict, *, include_zero: bool = False) -> str:
    return "，".join(f"{label} {delta.get(key, 0):+d}" for key, label in _PRODUCTS.items()
                    if include_zero or delta.get(key))


def format_work(completed: list[dict], skipped: list[dict], pending: list[dict]) -> str:
    """现场和回放共用任务摘要，只统计经过游戏回读验证的操作。"""
    harvested = watered = 0
    gains = dict.fromkeys(_PRODUCTS, 0)
    for item in completed:
        if item["result"] != "success" or item["skill"] not in _SKILLS:
            raise ValueError("完成列表包含未确认的操作。")
        if item["skill"] == "water_crop":
            watered += 1
            continue
        # 收获株数和背包入袋数量不同，不能用成功次数推算产量。
        harvested += 1
        for key in gains:
            gains[key] += item["inventory_delta"].get(key, 0)

    lines = [f"[已完成] 收获 {harvested} 株（{_gains(gains, include_zero=True)}） · 浇水 {watered} 株"]
    if skipped:
        reasons = "，".join(f"{_step(item)}（{item['reason']}）" for item in skipped)
        lines.append(f"[跳过] {len(skipped)} 项 · {reasons}")
    if pending:
        lines.append(f"[待处理] {len(pending)} 项 · " + "、".join(map(_step, pending)))
    return "\n".join(lines)


def _survey(entry: dict) -> str:
    groups = entry["groups"]
    counts = []
    for key, label in _GROUPS.items():
        names = groups.get(key, [])
        counts.append(f"{label} {len(names)}" + (f"（{' '.join(names)}）" if names else ""))
    products = " · ".join(f"{label} {entry['products'][key]}" for key, label in _PRODUCTS.items())
    return ("[盘点] " + " · ".join(counts) + "\n"
            f"[资源] 水 {entry['water_left']} · 体力 {entry['stamina']} · "
            f"背包空位 {entry['free_slots']} · {'有' if entry['scythe'] else '无'}镰刀 · {products}")


def format_plan(strategy: str, route: str, reason: str, steps: list[dict]) -> str:
    order = " → ".join(map(_step, steps)) or "无"
    return f"[计划] {_ORDERS[strategy]} · {_ROUTES[route]} · {reason}\n[顺序] {order}"


def format_skill(entry: dict) -> str:
    if entry["result"] == "skipped":
        return f"[跳过] {_step(entry)} · {entry['reason']}"
    if entry["result"] != "success":
        raise ValueError("未知的技能结果。")
    details = [_step(entry), _gains(entry["inventory_delta"]), entry.get("reason")]
    return "[单株验证] " + " · ".join(part for part in details if part)


def _child(parent: Path, name: str) -> Path:
    # 运行编号和截图文件名都只能是一个路径分量，不能借链接跳转。
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*", name):
        raise StopRun("运行编号或截图名称无效，禁止使用路径。")
    child = parent / name
    if child.is_symlink():
        raise StopRun("回放不允许使用符号链接。")
    return child


def _usage(entry: dict) -> str:
    def unit(key: str, suffix: str) -> str:
        return f"{entry[key]} {suffix}" if entry[key] is not None else "未知"

    return (f"耗时 {entry['elapsed_ms']} ms · 输入 {unit('input_tokens', 'Token')} · "
            f"输出 {unit('output_tokens', 'Token')} · 估算费用 {unit('cost_yuan', '元')}")


def _snapshot(entry: dict, directory: Path) -> str:
    player = entry["observation"]["Player"]
    point = player["Position"]
    item = player["CurrentInventory"]["CurrentItem"]
    text = (f"[观察] {entry['phase']} · {player['Location']} ({point['X']}, {point['Y']})"
            f" · {item} · 体力 {player['Stamina']}")
    if entry["observation"].get("JourneyV6"):
        clock = entry["observation"]["GameState"]["Time"]
        text += f" · {clock // 100:02}:{clock % 100:02} · 金币 {player['Money']} G"
    if entry.get("screenshot") is None:
        return text + "\n[截图] " + entry.get("screenshot_error", "未记录")
    path = _child(directory, entry["screenshot"])
    if path.suffix != ".png" or not path.is_file():
        raise StopRun("记录引用的截图缺失或文件名不正确。")
    return f"{text}\n[截图] {path}"


def _render(entry: dict, directory: Path, *, care: bool = False) -> str:
    event = entry["event"]
    if event == "task_start":
        return f"[任务] {entry['task']} · {entry['mode']}"
    if event in ("production_plan", "production_step", "production_report", "production_skip",
                 "production_limit", "land_survey", "production_resume", "navigation", "shop",
                 "journey_plan", "journey_step", "journey_report", "journey_progress", "waiting_open"):
        return entry["message"]
    if event == "farm_survey":
        return _survey(entry)
    if event == "care_plan":
        return format_plan(entry["strategy"], entry["route"], entry["reason"], entry["steps"])
    if event == "skill_result":
        return format_skill(entry)
    if event == "survey":
        return (f"[盘点] 已浇 {len(entry['wet'])}，未浇 {len(entry['dry'])} · "
                f"水 {entry['water_left']} · 体力 {entry['stamina']}\n[未浇] {' '.join(entry['dry']) or '无'}")
    if event == "options":
        labels = [f"{i}. {text}" for i, text in enumerate(entry["choices"], 1)]
        return "\n".join([*labels, f"[用户选择] {entry['selected'] or '未选择'}"])
    if event == "resume":
        plan = entry["strategy"]
        direction = plan["route"] if "route" in plan else plan["strategy"]
        return f"[延续] {entry['source']} · 上一批方向 {direction}"
    if event == "scope":
        return f"[范围] 待选 {' '.join(entry['dry'])} · 原本已湿 {' '.join(entry['satisfied']) or '无'}"
    if event == "strategy":
        return f"[第 {entry['round']} 次规划] {entry['strategy']} · {entry['reason']}"
    if event == "route":
        return "[路线] " + " → ".join(entry["targets"])
    if event == "unreachable":
        return f"[不可达] {entry['target']}"
    if event == "model_request":
        if not isinstance(entry["request"], dict):
            raise ValueError
        body = json.dumps(entry["request"], ensure_ascii=False, indent=2)
        return f"\n[第 {entry['round']} 轮 · 模型输入]\n{body}"
    if event == "model_response":
        if not isinstance(entry["content"], str):
            raise ValueError
        return (f"[第 {entry['round']} 轮 · {entry['model']} 原始输出]\n"
                f"{entry['content']}\n[调用] {_usage(entry)}")
    if event == "decision":
        return (f"[决策] {entry['action']} · 目标 {entry['target']} · 数量 {entry['quantity']}"
                f"\n[理由] {entry['reason']}")
    if event == "progress":
        resources = (f" · 水 {entry['water_left']} · 体力 {entry['stamina']}"
                     if "water_left" in entry else "")
        return f"[进度] 已浇 {', '.join(entry['completed'])} · 目标数量 {entry['quantity']}{resources}"
    if event == "start":
        return f"[单株任务] 目标格 {entry['goal']['tile']}"
    if event == "snapshot":
        return _snapshot(entry, directory)
    if event == "action":
        labels = {"move": "移动", "turn": "转向", "choose_item": "选工具", "use": "使用",
                  "clear_tile": "清理", "till_soil": "锄地", "plant_seed": "播种",
                  "travel": "导航", "wait_open": "等待开门", "shop_open": "打开商店",
                  "buy_seed": "购买种子", "shop_close": "关闭商店", **_SKILLS}
        args = ", ".join(map(str, entry["args"]))
        return f"[步骤 {entry['step']}] {labels.get(entry['name'], '')} {entry['name']}({args})"
    if event == "ack":
        return f"[回执] {entry['result'] if entry['result'] is not None else '已收到'}"
    if event == "timeout":
        return f"[超时] {entry['name']} 未收到回执"
    if event == "success":
        return f"[单株验证] {entry['tile']} · isWatered {entry['before']} → {entry['after']}"
    if event == "stopped":
        return f"[单株停止] {entry['reason']}"
    if event == "task_end":
        completed = entry["completed"]
        if not isinstance(completed, list):
            raise ValueError
        # 新版也能执行旧浇水任务。优先依据完成记录形状，空列表再参考任务版本。
        mixed = isinstance(completed[0], dict) if completed else care or "skipped" in entry or "pending" in entry
        if entry.get("production"):
            work = (f"[本次] 完成 {len(completed)} 个生产步骤 · "
                    f"待处理 {len(entry['pending'])} 步 · 跳过 {len(entry['skipped'])} 格")
        elif mixed:
            work = format_work(completed, entry.get("skipped", []), entry.get("pending", []))
        else:
            work = "[完成目标] " + (", ".join(completed) or "无")
        return (f"[任务结果] {entry['status']} · {entry['reason']}\n"
                f"{work}\n[合计] 调用 {entry['calls']} 次 · {_usage(entry)}")
    # 只显示未知事件名，不展开来源和用途不明的字段。
    return "[其他事件] " + json.dumps(event, ensure_ascii=False)


def replay(root: Path, run_id: str) -> None:
    """按事件顺序重现同一次运行，V2 起只有 task_end 能判定整轮结果。"""
    number = 0
    last = None
    is_task = False
    care = False
    try:
        if root.is_symlink():
            raise StopRun("回放根目录不能是符号链接。")
        directory = _child(root.resolve(), run_id)
        log = _child(directory, "events.jsonl")
        if not log.is_file():
            raise StopRun("未找到本次运行的 events.jsonl。")
        print(f"[回放] {run_id}")
        with log.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                entry = json.loads(line)
                last = entry["event"]
                if not isinstance(last, str) or not last:
                    raise ValueError
                if (last == "task_start" and entry.get("version") == 4) or last in (
                        "farm_survey", "care_plan", "skill_result"):
                    care = True
                if care or last in ("task_start", "model_request", "model_response", "decision", "progress"):
                    is_task = True
                # 模型原文可能含终端控制序列，转成可见字符，不执行。
                text = _render(entry, directory, care=care)
                print(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]",
                             lambda m: f"\\x{ord(m[0]):02x}", text))
    except OSError as exc:
        raise StopRun(f"无法读取本地回放记录。{exc}") from exc
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise StopRun(f"回放记录已损坏，请检查 events.jsonl 第 {max(number, 1)} 行。") from exc
    if not number:
        raise StopRun("回放记录为空。")
    if last == "task_end":
        return
    if not is_task and last in ("success", "stopped"):
        print("[任务结果] " + ("单株浇水成功" if last == "success" else "已停止"))
    elif not is_task and last == "snapshot" and entry.get("phase") == "observe":
        print("[回放] 仅观察，未执行动作。")
    else:
        print("[未完成] 记录中没有最终任务结果。")
