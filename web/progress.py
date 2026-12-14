"""仅将已核实的进度和必要的现场信息交给面板，原始记录仍留在本机。"""

from time import monotonic
from uuid import uuid4

from agent.planning.map_routes import route
from game.adapter import AdapterError
from runtime.errors import StopRun

PLACES = {"Farm": "农场", "BusStop": "公交站", "Town": "鹈鹕镇", "SeedShop": "皮埃尔杂货店"}
ACTIONS = {"clear_tile": "清理杂物", "till_soil": "锄地", "plant_seed": "播种", "water_crop": "浇水",
           "harvest_crop": "采摘成熟作物", "harvest_with_scythe": "收获成熟作物", "shop_open": "核对商店报价",
           "buy_seed": "购买种子", "shop_close": "收好种子", "wait_open": "等待杂货店开门"}


def friendly(error: Exception) -> str:
    if isinstance(error, AdapterError):
        return "游戏连接中断或操作未确认。请先检查游戏现场，避免重复操作。"
    if isinstance(error, StopRun):
        message = str(error)
        if ".env" in message or "ALIYUN_API_KEY" in message:
            return "助手尚未配置好，暂时无法安排农活。请按运行指南完成配置。"
        return message
    return "这次任务未能核实，请检查游戏现场。"


class Progress:
    """由执行线程同步接收事件。调用方持锁更新和读取。"""

    def __init__(self, proposal: dict, scene: dict, decision: str):
        self.started = monotonic()
        self.ended = None
        self.outcome = "stopped"
        self.labels = []
        purchase = 0 if decision == "stock" else proposal["purchase"]
        self.data = dict(id=uuid4().hex, status="running", kind=proposal["kind"], seed=proposal.get("seed"),
                         phase="planning", action="检查现场", reason="", expected=proposal["expected"],
                         resolved=0, harvested=0, watered=0, bought=0, purchase=purchase, spent=0,
                         price=proposal["price"], steps=[], choices=[], isProduction=False,
                         **{key: scene.get(key) for key in ("location", "money", "water", "stamina", "clock")})
        if proposal["kind"] == "resume" and scene.get("resume"):
            saved = scene["resume"]
            self.data.update(bought=saved["bought"], spent=saved["spent"], purchase=saved["purchase"],
                             isProduction=bool(saved["expected"]), resolved=saved["resolved"])

    def event(self, entry: dict) -> None:
        d = self.data
        kind = entry["event"]
        if kind == "snapshot":
            raw = entry["observation"]
            player = raw["Player"]
            d.update(location=player["Location"], clock=raw["GameState"]["Time"],
                     stamina=player["Stamina"], water=raw.get("WaterLeft"))
            if d["money"] is not None and "Money" in player:
                d["money"] = player["Money"]
        elif kind == "model_request":
            d["action"] = "安排农活和路线"
        elif kind == "action":
            name = entry["name"]
            if name == "travel":
                origin, target = entry["args"]
                returning = len(route(target, "Farm")) < len(route(origin, "Farm"))
                d.update(phase="returning" if returning else "outbound",
                         action="前往" + PLACES[target])
            elif name in ACTIONS:
                if name == "wait_open":
                    d["phase"] = "waiting"
                elif name == "shop_close" and d["phase"] == "returning":
                    d["action"] = "离开柜台"
                    return
                elif name.startswith("shop") or name == "buy_seed":
                    d["phase"] = "shopping"
                else:
                    d["phase"] = "production"
                d["action"] = ACTIONS[name]
        elif kind == "waiting_open":
            d.update(phase="waiting", clock=entry["clock"], action="等待杂货店开门")
        elif kind == "journey_plan":
            d.update(purchase=entry["purchase"], price=entry["price"], seed=entry["seed"])
            d["steps"] = (["outbound"] if entry["outbound"] else []) + (
                ["shopping"] if entry["purchase"] else []) + (["returning"] if entry["returning"] else [])
        elif kind == "journey_progress" and d["kind"] not in ("repeat", "survey"):
            for key in ("phase", "location", "clock", "purchase", "bought", "spent", "price", "seed"):
                d[key] = entry[key]
            if entry["expected"]:
                d.update(isProduction=True, expected=entry["expected"], resolved=entry["resolved"])
            if d["kind"] == "resume" and not d["steps"]:
                d["steps"] = (["outbound"] if d["phase"] == "outbound" else []) + (
                    ["shopping"] if d["purchase"] else []) + (
                    ["returning"] if d["phase"] == "returning" or d["isProduction"] and d["purchase"] else [])
        elif kind == "navigation" and "destination" in entry:
            d["location"] = entry["destination"]
        elif kind == "progress":
            d.update(watered=len(entry["completed"]), resolved=len(entry["completed"]), expected=entry["quantity"])
        elif kind == "care_plan":
            d["expected"] = len(entry["steps"]) + d["resolved"]
        elif kind == "skill_result" and entry["result"] == "success":
            d["watered" if entry["skill"] == "water_crop" else "harvested"] += 1
            d["resolved"] += 1
        elif kind in ("production_step", "production_report", "production_resume") and "resolved" in entry:
            d.update(isProduction=True, resolved=entry["resolved"], expected=entry["expected"])
        elif kind == "task_end":
            self.outcome = entry["status"]
            d["reason"] = entry["reason"]
            if entry.get("skipped"):
                d["reason"] += " " + "、".join(dict.fromkeys(r["reason"] for r in entry["skipped"]))

    def finish(self, error: Exception | None = None):
        self.ended = monotonic()
        if error:
            self.data.update(status="stopped", reason=friendly(error))
        else:
            self.data["status"] = self.outcome

    def view(self):
        return dict(self.data, elapsed=int((self.ended or monotonic()) - self.started))
