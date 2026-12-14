"""离线回放本地轨迹。只读取已有记录，不初始化游戏或模型客户端。"""

import json
import re
from pathlib import Path

from watering.evaluator import StopRun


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
    if entry.get("screenshot") is None:
        return text + "\n[截图] " + entry.get("screenshot_error", "未记录")
    path = _child(directory, entry["screenshot"])
    if path.suffix != ".png" or not path.is_file():
        raise StopRun("记录引用的截图缺失或文件名不正确。")
    return f"{text}\n[截图] {path}"


def _render(entry: dict, directory: Path) -> str:
    event = entry["event"]
    if event == "task_start":
        return f"[任务] {entry['task']} · {entry['mode']}"
    if event == "survey":
        return (f"[盘点] 已浇 {len(entry['wet'])}，未浇 {len(entry['dry'])} · "
                f"水 {entry['water_left']} · 体力 {entry['stamina']}\n[未浇] {' '.join(entry['dry']) or '无'}")
    if event == "options":
        labels = [f"{i}. {text}" for i, text in enumerate(entry["choices"], 1)]
        return "\n".join([*labels, f"[用户选择] {entry['selected'] or '未选择'}"])
    if event == "resume":
        return f"[延续] {entry['source']} · 上一批方向 {entry['strategy']['strategy']}"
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
        labels = {"move": "移动", "turn": "转向", "choose_item": "选工具", "use": "使用", "water_crop": "浇水"}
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
        return (f"[任务结果] {entry['status']} · {entry['reason']}\n"
                f"[完成目标] {', '.join(entry['completed']) or '无'}\n"
                f"[合计] 调用 {entry['calls']} 次 · {_usage(entry)}")
    # 新增事件也能回看，避免错误原因丢失。
    return json.dumps(entry, ensure_ascii=False)


def replay(root: Path, run_id: str) -> None:
    """按事件顺序重现同一次运行，V2 只有 task_end 能判定整轮结果。"""
    number = 0
    last = None
    is_task = False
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
                if last in ("task_start", "model_request", "model_response", "decision", "progress"):
                    is_task = True
                # 模型原文可能含终端控制序列，转成可见字符，不执行。
                text = _render(entry, directory)
                print(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]",
                             lambda m: f"\\x{ord(m[0]):02x}", text))
    except OSError as exc:
        raise StopRun(f"无法读取本地回放记录。{exc}") from exc
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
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
