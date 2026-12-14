"""与 V5 实验档匹配的原始观察，地表与作物分别上报。"""

from tests.test_farm_state import mixed_frame
from watering.evaluator import PLOT, PRODUCTION_ID


def frame5():
    r = mixed_frame()
    r.update(SaveId=PRODUCTION_ID, ProductionV5=True, LoadId="a" * 32,
             DropsPending=False, LandTiles=[], MaxItems=36)
    r["Player"]["Name"] = "Agent V5"
    bag = r["Player"]["Inventory"]
    bag.extend([None] * (36 - len(bag)))
    for i, (seed, name) in enumerate((("472", "Parsnip Seeds"), ("477", "Kale Seeds")), 5):
        bag[i] = dict(Name=name, ItemId=seed, Quantity=15, Quality=0)
    r["Crops"] = []
    debris = {"B1": ("weeds", "674"), "B2": ("twig", "294"), "B3": ("stone", "343")}
    for name, (x, y) in PLOT.items():
        pos = f"{x}, {y}"
        kale = name == "A1"
        seed = "477" if kale else "472" if name in ("A6", "A7", "A8", "A9", "B7") else None
        if seed:
            r["Crops"].append(dict(id=seed, position=pos, isDead=False, isWatered=False,
                                   current_phase=4 if kale else 1, ready_to_harvest=kale,
                                   needs_watering=not kale, harvest_method="scythe" if kale else "grab",
                                   harvest_item_id="250" if kale else "24", can_store=True, regrows=False))
        kind, obj = debris.get(name, (None, None))
        empty = name in ("A4", "A5", "B5", "B6")
        r["LandTiles"].append(dict(id=name, position=pos, obstacle=kind, obstacle_id=obj,
                                   tillable=name in ("A2", "A3", "B4"), tilled=empty or bool(seed),
                                   watered=name == "B6", plantable=empty, seed_id=seed,
                                   occupied=bool(seed or kind)))
    return r
