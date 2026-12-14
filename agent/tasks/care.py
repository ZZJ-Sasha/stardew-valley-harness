"""区分查看、采收和综合管理。纯浇水继续交给 V3。"""

import re
from dataclasses import dataclass

from agent.tasks.parsing import parse_number
from game.constants import GRAB, PLOT, SCYTHE, WATER
from game.farm import Farm
from runtime.errors import StopRun

SKILLS = (GRAB, SCYTHE, WATER)


@dataclass(frozen=True)
class CareTask:
    mode: str
    scope: str = "all"
    quantity: int | None = None
    order: str = "auto"
    seed: str | None = None
    nearby: bool = False
    ids: tuple[str, ...] = ()

    def jobs(self, farm: Farm) -> dict[str, str]:
        groups = farm.survey()
        names = {name: skill for skill in SKILLS for name in groups[skill]
                 if self.mode == "care" or skill != WATER}
        # 先限定用户范围，再按初始位置取最近的 N 株，避免走动中更换目标。
        crops = [c for c in farm.describe()["crops"] if c["id"] in names
                 and (self.scope == "all" or c["id"].startswith(self.scope))
                 and (not self.ids or c["id"] in self.ids)
                 and (not self.seed or c["seed"] == self.seed)]
        if self.nearby or self.quantity:
            crops.sort(key=lambda c: (c["distance"], c["id"]))
        return {c["id"]: names[c["id"]] for c in crops[:self.quantity]}


def parse_care(text: str) -> CareTask | None:
    s = re.sub(r"\s+", "", text).upper()
    harvest = re.search("收获|采收|采摘|收割|收菜|摘取", s)
    manage = re.search("打理|照料|管理|照顾", s)
    query = re.search(r"查看|盘点|检查|看看|有没有|哪些|是否|多少|了吗|了没|[?？]", s)
    if query and (harvest or manage or "成熟" in s or "漏掉" in s
                  or ("农场" in s and not re.search("浇|补水", s))):
        return CareTask("survey")
    if not (harvest or manage):
        return None
    if re.search(r"别|不|禁止|取消|未成熟|勿|只浇|仅浇|除了|排除|跳过|卖|买|播种|施肥|锄|过夜|去镇|砍|[.～~至－/\-]|半", s):
        raise StopRun("指令含未支持的限制或技能，请单独指定要收获或打理的范围。")
    if re.search("最左|最右|中间|隔|保留|最多|体力|份水|最远", s):
        raise StopRun("采收任务请使用上排、下排、编号、作物名称或最近几株。")
    mode = "care" if manage or "浇" in s or "补水" in s else "harvest"
    if mode == "care" and re.search("只收|仅收", s):
        raise StopRun("请把限定采收和浇水分成两条指令。")
    rows = [row for row, pattern in (("A", r"上[面边方的]*[一1]?[排行]|第[一1][排行]|A[排行]"),
                                     ("B", r"下[面边方的]*[一1]?[排行]|第[二2][排行]|B[排行]"))
            if re.search(pattern, s)]
    if len(rows) > 1 or re.search(r"第(?![一二12][排行])|[C-Z][排行]", s):
        raise StopRun("请指定一排或整块农田。")
    scope = rows[0] if rows else "all"
    ids = tuple(re.findall(r"[A-Z][0-9]+", s))
    if (len(ids) != len(set(ids)) or any(n not in PLOT or (rows and n[0] != scope) for n in ids)
            or (ids and "到" in s)):
        raise StopRun("目标编号无效。")
    counts = re.findall(r"([0-9零一二两三四五六七八九十百]+)[株棵颗个格]", s)
    if len(counts) > 1 or (counts and (mode == "care" or ids)):
        raise StopRun("请单独指定采收数量。")
    quantity = parse_number(counts[0]) if counts else None
    if quantity is not None and not 1 <= quantity <= 16:
        raise StopRun("采收数量须为 1～16 株。")
    kinds = [k for k, name in (("472", "防风草"), ("477", "羽衣甘蓝")) if name in s]
    if len(kinds) > 1 or (kinds and mode == "care"):
        raise StopRun("按作物名筛选时请只指定一个采收品种。")
    # 即便包含“浇水”，也不能把陌生品种或描述作物状态的短语扩大成全田管理。
    rest = re.sub(r"防风草|羽衣甘蓝|农作物|作物|成熟|全部|全都|所有|帮我|把|[上下][面边方的]*[一1]?[排行]|"
                  r"收获|采收|采摘|收割|收菜|摘取|最近|距离|离我|继续|只|仅|再|的|一下|一共|请|"
                  r"[A-Z]\d+|[AB][排行]|第[一二12][排行]|[0-9零一二两三四五六七八九十百]+[株棵颗个格]|[和与、，,。！!]", "", s)
    if mode == "care":
        rest = re.sub(r"今天|农场|农田|整片|打理好?|管理|照顾|照料|缺水|需要水|浇水|补水|"
                      r"先|然后|穿插|交替|就近|尽量|少走路|顺便|并且|并", "", rest)
    if rest:
        raise StopRun("未识别任务范围，请明确指定成熟作物、防风草或羽衣甘蓝。")
    order = "harvest_first" if mode == "harvest" else "auto"
    if mode == "care" and "先" in s:
        if re.search(r"先[^，,]*(?:浇|补水).*?再.*?(?:收|摘)", s):
            order = "water_first"
        elif re.search(r"先[^，,]*(?:收|摘).*?再.*?(?:浇|补水)", s):
            order = "harvest_first"
        else:
            raise StopRun("请明确先收获再浇水，或先浇水再收获。")
    if "穿插" in s:
        if order != "auto":
            raise StopRun("执行顺序冲突。")
        order = "interleave"
    return CareTask(mode, scope, quantity, order, kinds[0] if kinds else None,
                    "近" in s or "少走" in s, ids)
