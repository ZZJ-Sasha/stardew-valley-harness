"""V5 按地块拆分生产步骤，在开工前为整格预留资源。"""

import re
from dataclasses import dataclass

from agent.tasks.parsing import parse_number
from game.constants import OBSTACLES, PLANT, PLOT, PRODUCE, SEEDS, TILL, WATER, WATERING_CAN
from game.farm import Farm
from game.models import Observation
from runtime.errors import StopRun

TOOLS = {
    "clear_weeds": "Scythe", "clear_twig": "Axe", "clear_stone": "Pickaxe",
    TILL: "Hoe", WATER: WATERING_CAN,
}
_COSTS = {"clear_weeds": 0, "clear_twig": 2, "clear_stone": 2, TILL: 2, PLANT: 0, WATER: 2}


@dataclass(frozen=True)
class ProductionTask:
    mode: str
    seed: str | None = None
    scope: str = "all"
    quantity: int | None = None
    ids: tuple[str, ...] = ()
    extra: bool = False
    preference: str = "auto"

    def jobs(self, farm: Farm) -> dict[str, list[str]]:
        state = farm.state
        if not state.v5 or state.land.keys() != PLOT.keys():
            raise StopRun("生产任务需要 Agent V5 或 V6 的完整地块观察。")
        if self.mode not in ("grow", "plant", "clear", "till"):
            raise StopRun("请明确指定本次生产操作。")
        if self.mode in ("grow", "plant") and self.seed not in PRODUCE:
            raise StopRun("请指定防风草或羽衣甘蓝。")
        jobs = {}
        for name, position in PLOT.items():
            if ((self.scope != "all" and name[0] != self.scope)
                    or (self.ids and name not in self.ids) or name in farm.unreachable):
                continue
            tile = state.land[name]
            # 新任务不接管已有作物。断点续作的浇水授权来自已核验的播种记录。
            if tile.seed_id or position in state.crops or position in state.dead:
                continue
            steps = []
            if tile.obstacle:
                if (self.mode not in ("grow", "clear")
                        or tile.obstacle_id not in OBSTACLES.get(tile.obstacle, ())):
                    continue
                steps.append("clear_" + tile.obstacle)
            elif tile.occupied or self.mode == "clear":
                continue
            if self.mode != "clear":
                if tile.tilled:
                    if not tile.plantable or self.mode == "till":
                        continue
                elif self.mode == "plant" or (not steps and not tile.tillable):
                    continue
                else:
                    # 有杂物时先计划整地。清理后由执行器再次核实地表可锄。
                    steps.append(TILL)
                if self.mode in ("grow", "plant"):
                    steps.append(PLANT)
                    if self.mode == "grow" and not tile.watered:
                        steps.append(WATER)
            jobs[name] = steps
        return jobs


def cost(steps: list[str]) -> int:
    return sum(_COSTS[step] for step in steps)


def unavailable(state: Observation, steps: list[str], seed: str | None, *, incoming: int = 0) -> str | None:
    """可传一格的剩余步骤，也可传模型选中的整批步骤做总量校验。"""
    # incoming 只给出发前的 V6 规划使用。返场与每次执行检查均依据实有库存。
    if PLANT in steps and state.seeds().get(seed, 0) + incoming < steps.count(PLANT):
        return "指定品种的种子不足"
    for step in steps:
        tool = TOOLS.get(step)
        item_id = {"Scythe": "47", WATERING_CAN: "WateringCan"}.get(tool, tool)
        if tool and not any(item and item.item_id == item_id and name == tool
                            for item, name in zip(state.bag, state.inventory)):
            return f"缺少工具 {tool}"
    if WATER in steps and (state.water_left or 0) < steps.count(WATER):
        return "水壶余量不足"
    if state.stamina < cost(steps) + 1:
        return "体力不足，需保留至少 1 点"
    return None


def max_batch(state: Observation, jobs: dict[str, list[str]], seed: str | None,
              limit: int | None = None, *, incoming: int = 0) -> int:
    """求可完整完成的最大格数，具体地块留给模型选择。"""
    seeds, water = state.seeds().get(seed, 0) + incoming, max(0, state.water_left or 0)
    limit = len(jobs) if limit is None else limit
    # 相同格数、种子和用水量只保留最低体力成本，兼容湿地和已播未浇的续作。
    budgets = {(0, 0, 0): 0}
    for steps in jobs.values():
        if unavailable(state, steps, seed, incoming=incoming):
            continue
        for (count, s, w), energy in list(budgets.items()):
            key = (count + 1, s + steps.count(PLANT), w + steps.count(WATER))
            total = energy + cost(steps)
            if key[0] <= limit and key[1] <= seeds and key[2] <= water and total + 1 <= state.stamina:
                budgets[key] = min(total, budgets.get(key, total))
    return max(key[0] for key in budgets)


_ROWS = (("A", r"上[面边方的]*[一1]?[排行]|第[一1][排行]|A[排行]"),
         ("B", r"下[面边方的]*[一1]?[排行]|第[二2][排行]|B[排行]"))
_COUNT = r"([0-9零一二两三四五六七八九十百]+)(?:格子?|株|棵|颗|个格子?|块|个)"
_ACTION = r"种植|播种|种上?|清理|锄好|锄地?|翻地"
_SAVING = r"节省体力|省体力|节约体力"
_NEAR = r"少走路|就近|距离最近|离我最近|最近"


def parse_production(text: str) -> ProductionTask | None:
    s = re.sub(r"\s+", "", text).upper()
    if not re.search(r"种|播|清理|锄|开垦|整地|翻地|杂物", s) and (
            "浇" in s or not re.search(r"土地|地块", s)):
        return None
    if not text.isprintable() or len(text) > 200 or "SK-" in s:
        raise StopRun("请使用不含密钥的单行任务，最多 200 字。")
    if re.search(r"查看|盘点|检查|看看|有没有|哪些|是否|多少|了吗|了没|[?？]", s):
        return ProductionTask("survey")
    if re.fullmatch(r"继续(?:种植|播种|整地|锄地|清理|未完成的种植)[。！!]?", s):
        return ProductionTask("resume")

    # “已清理好的土地”限定可锄范围，不能因此额外授权清理。
    if re.search("锄|翻地", s):
        s = re.sub("已(?:经)?清理好的", "", s)
    if re.search("只|仅", s) and "播种" in s:
        s = re.sub("已(?:经)?锄好的", "", s)
    species = re.findall("防风草|羽衣甘蓝", s)
    seed = SEEDS[species[0]] if len(species) == 1 else None
    s = re.sub(r"(?:防风草|羽衣甘蓝)(?:种子)?", "", s)
    actions = re.findall(_ACTION, s)
    if len(actions) != 1 or len(species) > 1:
        raise StopRun("请单独指定清理、锄地或一种作物的种植任务。")
    action = actions[0]
    only = bool(re.search("只|仅", s))
    extra = bool(re.search("再(?:种|播种)", s))
    if action == "清理":
        mode = "clear"
    elif action in ("锄", "锄地", "锄好", "翻地"):
        mode = "till"
    elif action == "播种" and only:
        mode, seed = "plant", seed or "472"
    else:
        mode = "grow"
        if (not seed and not extra) or (only and not re.search(r"(?:只|仅)在", s)):
            raise StopRun("完整种植请指定防风草或羽衣甘蓝，仅撒种请说“只播种”。")
    if (mode in ("clear", "till") and seed) or (mode != "grow" and "浇" in s):
        raise StopRun("种植、清理、锄地的操作限制冲突。")
    if mode == "grow" and "浇" in s:
        if s.index("浇") < s.index(action):
            raise StopRun("完整种植只支持先种后浇。")
        s = s.replace("先" + action, action)
    if extra:
        s = s.replace("再" + action, action)

    scopes = [key for key, pattern in _ROWS if re.search(pattern, s)]
    scope = scopes[0] if scopes else "all"
    for _, pattern in _ROWS:
        s = re.sub(pattern, "", s)
    ids = tuple(re.findall(r"[A-Z][0-9]+", s))
    counts = re.findall(_COUNT, s)
    if (len(scopes) > 1 or len(counts) > 1 or (ids and counts) or len(ids) != len(set(ids))
            or any(n not in PLOT or scope != "all" and n[0] != scope for n in ids)):
        raise StopRun("请指定一排、数量或逐一列出有效地块编号。")
    quantity = parse_number(counts[0]) if counts else len(ids) or None
    if quantity is not None and not 1 <= quantity <= {"all": 16, "A": 9, "B": 7}[scope]:
        raise StopRun("数量超出指定农田范围。")
    if mode == "grow" and not quantity and not scopes and not re.search("全部|所有|全田|整片|全都", s):
        raise StopRun("请明确种植数量、地块编号、行或全部可用土地。")
    if re.search(_SAVING, s) and re.search(_NEAR, s):
        raise StopRun("请在节省体力和少走路中指定一个优先项。")
    preference = "save_energy" if re.search(_SAVING, s) else "short_walk" if re.search(_NEAR, s) else "auto"

    # 仅消去已经支持的词；禁止把未知作物、否定词和附加动作误当作全田操作。
    rest = re.sub(rf"{_COUNT}|[A-Z][0-9]+|{_ACTION}|{_SAVING}|{_NEAR}|"
                  r"帮我|请|一下|把|给|将|在|只|仅|的|地块|土地|农田|田地|地|全部|全都|所有|"
                  r"全田|整片|可用|和|与|尽量|优先|[、，,。！!]", "", s)
    if mode == "clear":
        rest = rest.replace("杂物", "")
    if mode == "grow":
        rest = re.sub(r"(?:然后|并且|并|再)?浇(?:好)?水", "", rest)
    if rest:
        raise StopRun("无法确认生产范围或操作限制，请明确指定任务。")
    return ProductionTask(mode, seed, scope, quantity, ids, extra, preference)
