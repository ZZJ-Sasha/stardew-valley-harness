"""将用户明确的范围和资源上限转换为批量任务的执行边界。"""

import re
from dataclasses import dataclass, replace

from agent.tasks.parsing import parse_number
from game.constants import PLOT
from game.farm import Farm
from runtime.errors import StopRun

STRATEGIES = ("left_to_right", "right_to_left", "nearest_first", "snake")
_NUMBER = r"[0-9零一二两三四五六七八九十百]+"


@dataclass(frozen=True)
class Task:
    mode: str                       # report / fixed / middle / alternate / ids / count / next / fill
    scope: str = "all"
    strategy: str = "auto"
    quantity: int | None = None
    ids: tuple[str, ...] = ()
    minimum_stamina: int = 1
    minimum_water: int = 0
    maximum_water: int | None = None
    edge: str | None = None

    def continuation(self, previous: dict | None) -> "Task":
        if self.mode != "next":
            return self
        if not previous and (self.scope == "all" or self.quantity is None):
            raise StopRun("没有匹配的上一批，请指定范围，例如“从上排右边再浇三株”。")
        prev = previous or {}
        if prev.get("mode") in ("ids", "middle", "alternate") and (self.scope == "all" or not self.quantity):
            raise StopRun("上一批是点名、中间或隔株任务，请明确指定下一批的行和数量。")
        scope = prev.get("scope", "all") if self.scope == "all" else self.scope
        strategy = prev.get("strategy", "auto") if self.strategy == "auto" else self.strategy
        return replace(self, scope=scope, strategy=strategy, edge=self.edge or prev.get("edge"),
                       quantity=self.quantity or prev.get("quantity"),
                       minimum_water=max(self.minimum_water, prev.get("minimum_water", 0)),
                       minimum_stamina=max(self.minimum_stamina, prev.get("minimum_stamina", 1)),
                       maximum_water=self.maximum_water if self.maximum_water is not None
                       else prev.get("maximum_water"))


def parse_task(text: str) -> Task:
    s = re.sub(r"\s+", "", text).upper()
    if not s or len(text) > 200 or not text.isprintable() or "SK-" in s:
        raise StopRun("请输入不含密钥、不超过 200 字的单行任务。")
    # “查看是否浇完”只盘点，复合指令必须明确要求动手补漏。
    if re.search(r"是否|了吗|了没|[?？]", s):
        return Task("report")
    if re.search(r"检查|查看|看看|还有多少|有没有|哪些|几株没|报告", s) and not re.search(
            r"(?:把|将).*(?:补上|补浇|浇完|浇好)|[，,再并]补浇", s):
        return Task("report")
    s = s.replace("不耗尽体力", "保留1点体力").replace("没有浇水的", "缺水的")
    if re.search(r"不|禁止|别浇|取消|跳过|除了|排除|勿|采收|收获|买|卖|过夜|播种|砍|最远|半|[0-9][.～~至－/-]", s):
        raise StopRun("未支持该限制或操作，只处理当前实验农田的浇水任务。")
    if not re.search(r"浇|补水|继续|再来", s):
        raise StopRun("请明确要检查农场还是浇水。")
    rows = [r for r, pat in (("A", r"上[方面边的]*[一1]?[排行]|第[一1][排行]|A[排行]"),
                             ("B", r"下[方面边的]*[一1]?[排行]|第[二2][排行]|B[排行]"))
            if re.search(pat, s)]
    if len(rows) > 1 or re.search(r"第(?![一二12][排行])|[C-Z][排行]", s):
        raise StopRun("请指定上排、下排或全田。")
    scope = rows[0] if rows else "all"
    bounds = {}
    for key, pattern in (
        ("minimum_stamina", rf"(?:保留|留出|留下|留)({_NUMBER})点?体力"),
        ("minimum_water", rf"(?:保留|留出|留下|留)({_NUMBER})份?水"),
        ("maximum_water", rf"(?:最多|至多)(?:使用|用|消耗)?({_NUMBER})份?水"),
    ):
        matches = re.findall(pattern, s)
        if len(matches) > 1:
            raise StopRun("同一资源请只指定一个限制。")
        if matches:
            bounds[key] = max(int(key == "minimum_stamina"), parse_number(matches[0]))
            s = re.sub(pattern, "", s)
    if re.search(r"保留|至少留|体力|份水|最多|至多", s):
        raise StopRun("资源限制不清，请用“保留 250 点体力”或“最多使用 5 份水”。")
    direction = "auto"
    if "蛇形" in s:
        direction = "snake"
    elif "近" in s or "少走" in s:
        direction = "nearest_first"
    elif re.search(r"右[往到向]左|[往向]左", s):
        direction = "right_to_left"
    elif re.search(r"左[往到向]右|[往向]右", s):
        direction = "left_to_right"
    elif "左" in s and "右" in s:
        raise StopRun("方向不明确。")
    elif "右" in s:
        direction = "right_to_left"
    elif "左" in s:
        direction = "left_to_right"
    # 选哪一边与采用哪种走法可以不同。“最右三株，按蛇形走”不能变成最左三株。
    edge = None
    if direction in ("nearest_first", "snake"):
        if "最右" in s:
            edge = "right_to_left"
        elif "最左" in s:
            edge = "left_to_right"
    options = dict(scope=scope, strategy=direction, edge=edge, **bounds)
    ids = re.findall(r"[A-Z][0-9]+", s)
    if ids:
        if (len(set(ids)) != len(ids) or any(not re.fullmatch("A[1-9]|B[1-7]", n) for n in ids)
                or re.search(r"到|至|\d[株棵颗格]", s) or (rows and any(n[0] != scope for n in ids))):
            raise StopRun("请逐一列出不重复的有效编号，例如“浇 A3 和 B5”。")
        return Task("ids", ids=tuple(ids), quantity=len(ids), **options)
    if "隔" in s:
        if not rows or not re.search(r"隔[一1][株棵颗格]浇[一1][株棵颗格]", s):
            raise StopRun("隔株任务请指定一排，并使用“隔一株浇一株”。")
        return Task("alternate", **options)
    counts = re.findall(rf"({_NUMBER})[株棵颗个格]", s)
    if len(counts) > 1:
        raise StopRun("一次只处理一组浇水目标。")
    n = parse_number(counts[0]) if counts else None
    if n is not None and not 1 <= n <= 16:
        raise StopRun("数量必须在 1～16 株之间。")
    if "中间" in s or "中央" in s:
        if not rows or not n or n % 2 == 0:
            raise StopRun("请指定一排和奇数株，例如“上排中间三株”。")
        return Task("middle", quantity=n, **options)
    if not n and re.search(r"全部|所有|全田|浇完|剩下|漏浇", s):
        return Task("fill", **options)
    if re.search("再浇|再来|继续|接着", s):
        return Task("next", quantity=n, **options)
    if n is not None:
        fixed = ("左" in s or "右" in s) and not re.search(r"剩|干|未浇|缺水|漏浇", s)
        return Task("fixed" if fixed else "count", quantity=n, **options)
    if bounds or re.search(r"全|剩|漏|补|浇完|尽可能|尽量多|所有|整排", s):
        return Task("fill", **options)
    raise StopRun("请指定数量、范围或资源限制，例如“浇三株”或“把上排浇完”。")


@dataclass(frozen=True)
class Targets:
    dry: tuple[str, ...]
    satisfied: tuple[str, ...] = ()


def targets(task: Task, farm: Farm) -> Targets:
    crops = [c for c in farm.describe()["crops"] if task.scope == "all" or c["id"][0] == task.scope]
    names = [c["id"] for c in crops]
    dry = set(farm.dry)
    if task.mode == "ids":
        if not set(task.ids) <= set(names):
            raise StopRun("指定编号的作物不存在。")
        names = list(task.ids)
    elif task.mode == "fixed":
        # 收获后留下的是空格，不能把相邻活株挪进用户原来指定的边界。
        slots = [n for n in PLOT if task.scope == "all" or n[0] == task.scope]
        sign = -1 if (task.edge or task.strategy) == "right_to_left" else 1
        slots.sort(key=lambda n: (n[0], sign * PLOT[n][0]))
        selected = slots[:task.quantity]
        if any(n not in names for n in selected):
            raise StopRun("指定的固定范围内有空地或枯株，请按编号选择存活作物。")
        names = selected
    elif task.mode == "middle":
        center = 5 if task.scope == "A" else 4
        radius = task.quantity // 2
        names = [n for n in names if abs(int(n[1:]) - center) <= radius]
    elif task.mode == "alternate":
        names = [n for n in names if int(n[1:]) % 2 == 1]
    else:
        # 固定边界先选格子再补漏。“再浇”和距离优先先筛干株，才不会停在旧目标上。
        if task.mode in ("count", "next"):
            crops = [c for c in crops if c["id"] in dry]
        rank = task.edge or task.strategy
        if rank == "nearest_first":
            crops.sort(key=lambda c: c["distance"])
        elif rank in ("right_to_left", "left_to_right"):
            sign = -1 if rank == "right_to_left" else 1
            crops.sort(key=lambda c: (c["id"][0], sign * c["position"][0]))
        names = [c["id"] for c in crops]
        if task.quantity:
            names = names[:task.quantity]
    if task.quantity and len(names) < task.quantity and task.mode != "next":
        raise StopRun("范围内作物数量不足，不能移动指定边界。")
    return Targets(tuple(n for n in names if n in dry), tuple(n for n in names if n not in dry))


# V2 按第一帧锁定整批任务范围，随后每次规划只选择其中一株。
def single_bounds(text: str) -> tuple[list[str], list[str]]:
    """提取明确的行与方向，在请求前约束格式、在响应后再次核对。"""
    text = re.sub(r"\s+", "", text)
    rows = [row for row, pattern in (("A", r"上[面方边的]*[一1]?[排行]|第[一1][排行]|[Aa]排"),
                                    ("B", r"下[面方边的]*[一1]?[排行]|第[二2][排行]|[Bb]排"))
            if re.search(pattern, text)]
    priorities = [p for p, word in (("left", "左"), ("right", "右"), ("nearest", "近"))
                  if word in text]
    if not rows and "近" in text:
        rows = ["any"]
    return rows, priorities


@dataclass(frozen=True)
class Intent:
    quantity: int
    row: str
    priority: str


def single_quantity(task: str) -> int:
    """数量是操作预算。先识别用户指定的上限，避免无效指令产生模型费用。"""
    text = re.sub(r"\s+", "", task)
    if "浇" not in text or re.search(r"禁止|取消|别浇|不|勿|除外|跳过|采收|收获|买|卖|播种|砍|镇上|最远", text):
        raise StopRun("暂时只支持单一的正向浇水任务，请明确数量和范围。")
    if re.search(r"[0-9一二两三四五六七八九十][.．点到至~～－—/-]|半|第(?![一二12][排行])", text):
        raise StopRun("只支持上、下两排和明确的整数数量。")
    counts = re.findall(r"([0-9零一二两三四五六七八九十百]+)(?:株|棵|颗|个|格)", text)
    numbers = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}
    numbers.update({str(i): i for i in range(1, 6)})
    if len(counts) != 1 or counts[0] not in numbers:
        raise StopRun("请明确指定 1～5 株作物，例如“浇上排最右三株”。")
    return numbers[counts[0]]


def check_instruction(task: str, intent: Intent) -> None:
    """模型即使输出合法 JSON，也不能改变用户给定的边界。"""
    if single_quantity(task) != intent.quantity:
        raise StopRun("模型理解的数量与指令不符。")
    rows, priorities = single_bounds(task)
    if (rows and rows != [intent.row]) or (priorities and priorities != [intent.priority]):
        raise StopRun("模型理解的排或方向与指令不符。")


def target_pool(initial: Farm, intent: Intent) -> list[str]:
    """以第一帧的行、列和距离确定范围，防止走路后‘最近’指向别处。"""
    crops = [c for c in initial.describe()["crops"]
             if intent.row == "any" or c["id"].startswith(intent.row)]
    if intent.priority == "nearest":
        crops.sort(key=lambda c: c["distance"])
    elif intent.priority in ("left", "right"):
        crops.sort(key=lambda c: c["position"][0], reverse=intent.priority == "right")
    if intent.priority != "any":
        # 明确指定的边界包含已湿格，重复执行不能把目标悄悄外移。
        crops = crops[:intent.quantity]
    eligible = [c["id"] for c in crops if not c["watered"]]
    if len(eligible) < intent.quantity:
        raise StopRun("指定范围内的干作物不足，可能已浇过水。")
    return eligible
