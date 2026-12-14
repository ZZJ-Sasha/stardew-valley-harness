"""实验档身份、地块、物品和游戏动作名。"""

WATERING_CAN = "Watering Can"
SAMPLE_ID = "396780002"
SAMPLE_PLAYER = "Agent Farming"
MIXED_ID = "496780004"
PRODUCTION_ID = "596780005"
JOURNEY_ID = "696780006"
SAMPLE_PLAYERS = {SAMPLE_ID: SAMPLE_PLAYER, MIXED_ID: "Agent V4", PRODUCTION_ID: "Agent V5", JOURNEY_ID: "Agent V6"}
PLOT = {f"{row}{i}": (58 + i, y) for row, y, n in (("A", 18, 9), ("B", 19, 7))
        for i in range(1, n + 1)}
OBSTACLES = {"weeds": frozenset(("674", "675", "784")), "twig": frozenset(("294", "295")),
             "stone": frozenset(("343", "450"))}
PRODUCE = {"472": ("24", "Parsnip", "grab"), "477": ("250", "Kale", "scythe")}

WATER = "water_crop"
GRAB = "harvest_crop"
SCYTHE = "harvest_with_scythe"
TILL = "till_soil"
PLANT = "plant_seed"
SEEDS = {"防风草": "472", "羽衣甘蓝": "477"}
