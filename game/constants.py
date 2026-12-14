"""实验档身份、地块、物品和游戏动作名。"""

WATERING_CAN = "Watering Can"
SAMPLE_ID = "396780002"
SAMPLE_PLAYER = "Agent Farming"
MIXED_ID = "496780004"
PRODUCTION_ID = "596780005"
JOURNEY_ID = "696780006"
SAMPLE_PLAYERS = {
    SAMPLE_ID: SAMPLE_PLAYER,
    MIXED_ID: "Agent V4",
    PRODUCTION_ID: "Agent V5",
    JOURNEY_ID: "Agent V6",
}
PLOT = {f"{row}{i}": (58 + i, y) for row, y, n in (("A", 18, 9), ("B", 19, 7)) for i in range(1, n + 1)}
OBSTACLES = {
    "weeds": frozenset(("674", "675", "784")),
    "twig": frozenset(("294", "295")),
    "stone": frozenset(("343", "450")),
}


PARSNIP_SEED = "472"
KALE_SEED = "477"
SEEDS = {"防风草": PARSNIP_SEED, "羽衣甘蓝": KALE_SEED}
PRODUCE = {PARSNIP_SEED: ("24", "Parsnip", "grab"), KALE_SEED: ("250", "Kale", "scythe")}
ITEMS = {
    **{item: name + "种子" for name, item in SEEDS.items()},
    "388": "木材",
    "390": "石头",
    "771": "纤维",
    "770": "混合种子",
}

WATER = "water_crop"
GRAB = "harvest_crop"
SCYTHE = "harvest_with_scythe"
TILL = "till_soil"
PLANT = "plant_seed"
CLEAR_TOOLS = {"weeds": "Scythe", "twig": "Axe", "stone": "Pickaxe"}
STEP_TOOLS = {
    **{"clear_" + kind: tool for kind, tool in CLEAR_TOOLS.items()},
    TILL: "Hoe",
    WATER: WATERING_CAN,
}

# 对外只暴露相邻地图名，不能把未经核验的坐标或任意插件指令发给游戏。
TRAVEL_EXITS = {
    "Farm": ("BusStop",),
    "BusStop": ("Farm", "Town"),
    "Town": ("BusStop", "SeedShop"),
    "SeedShop": ("Town",),
}
