"""合成切图与商店帧，确认误到达、错扣费和请求超时都不会导致重购。"""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, call, patch

from agent.planning.map_routes import route
from agent.skills.navigation import Travel
from game.adapter import AdapterError, RequestTimeout, StarDojoAdapter
from game.world import inspect_world
from runtime.errors import StopRun
from runtime.recorder import Recorder
from tests.v5_fixture import frame5


def frame6():
    raw = frame5()
    raw.update(JourneyV6=True, SaveId="696780006", Transit=False, NavigationError="",
               PierreShop=False, SeedPrices={})
    raw["Player"].update(Name="Agent V6", Money=500)
    raw["Player"]["Inventory"][5]["Quantity"] = 2
    raw["Player"]["Inventory"][6] = None
    return raw


class SimTravel:
    def __init__(self):
        self.raw = frame6()

    def observe(self):
        return deepcopy(self.raw)

    def travel(self, origin, destination):
        if origin != self.raw["Player"]["Location"]:
            raise AssertionError("出发地图错误")
        self.raw["Player"]["Location"] = destination

    def wait_open(self):
        if self.raw["Player"]["Location"] != "Town" or self.raw["GameState"]["Time"] >= 900:
            raise AssertionError("不应等待")
        self.raw["GameState"]["Time"] = 900

    def shop_open(self):
        self.raw.update(PierreShop=True, MenuOpen=True, PlayerBusy=True, SeedPrices={"472": 20, "477": 70})
        self.raw["CurrentMenuData"]["type"] = "ShopMenu"

    def buy_seed(self, seed, price):
        if not self.raw["PierreShop"] or self.raw["SeedPrices"][seed] != price:
            raise AssertionError("交易时商店没有打开，或价格错误")
        player = self.raw["Player"]
        player["Money"] -= price
        for item in player["Inventory"]:
            if item and item["ItemId"] == seed and item["Quantity"] < 999:
                item["Quantity"] += 1
                return
        slot = player["Inventory"].index(None)
        name = "Kale Seeds" if seed == "477" else "Parsnip Seeds"
        player["Inventory"][slot] = dict(ItemId=seed, Name=name, Quantity=1, Quality=0)

    def shop_close(self):
        self.raw.update(PierreShop=False, MenuOpen=False, PlayerBusy=False, SeedPrices={})
        self.raw["CurrentMenuData"]["type"] = "No Menu"


class WorldTests(TestCase):
    def test_identity_date_position_and_menu_checks(self):
        for group, key, value in (
            (None, "Transit", True), (None, "LoadId", ""), (None, "SaveId", "596780005"),
            (None, "JourneyV6", False), (None, "PlayerBusy", True), (None, "Multiplayer", True),
            ("Player", "Name", "Agent V5"), ("Player", "Money", True), ("Player", "Location", "Beach"),
            ("Player", "Stamina", float("nan")), ("Player", "Position", {"X": 3, "Y": -1}),
            ("CurrentMenuData", "type", "DialogueBox"), (None, "MenuOpen", True),
            ("GameState", "DayOfMonth", 3), ("GameState", "Time", 860),
        ):
            raw = frame6()
            (raw[group] if group else raw)[key] = value
            with self.subTest(key=key), self.assertRaises(StopRun):
                inspect_world(raw)

    def test_bag_counts_seed_across_slots_and_respects_capacity(self):
        raw = frame6()
        raw["MaxItems"] = 7
        raw["Player"]["Inventory"][6] = dict(Name="Parsnip Seeds", ItemId="472", Quantity=999, Quality=0)
        world = inspect_world(raw)
        self.assertEqual(world.seeds, {"472": 1001, "477": 0})
        self.assertEqual(world.capacity("472"), 997)
        self.assertEqual(world.capacity("477"), 0)

    def test_route_contains_only_allowed_map_edges(self):
        path = ["Farm", "BusStop", "Town", "SeedShop"]
        self.assertEqual(route("Farm", "SeedShop"), path)
        self.assertEqual(route("SeedShop", "Farm"), path[::-1])
        self.assertEqual(route("Town", "Town"), ["Town"])
        with self.assertRaises(StopRun):
            route("Farm", "Mine")

    def test_requests_restrict_destination_seed_and_price(self):
        adapter = StarDojoAdapter()
        with patch.object(adapter, "_request", return_value=b"Message received") as request:
            for action in (lambda: adapter.travel("Farm", "Town"), lambda: adapter.travel("Town", "SeedShop%x"),
                           lambda: adapter.buy_seed("472%1", 20), lambda: adapter.buy_seed("472", True),
                           lambda: adapter.buy_seed("472", -1)):
                with self.assertRaises((AdapterError, ValueError)):
                    action()
            request.assert_not_called()
            adapter.travel("Farm", "BusStop")
            adapter.wait_open()
            adapter.shop_open()
            adapter.buy_seed("477", 70)
            adapter.shop_close()
            self.assertEqual(request.call_args_list, [call(text) for text in (
                "travel%Farm%BusStop", "wait_open", "shop_open", "buy_seed%477%70", "shop_close")])


class TravelTests(TestCase):
    def setUp(self):
        for name in ("agent.skills.navigation.time.sleep", "builtins.print"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = SimTravel()
        self.raw = self.sim.raw
        self.game = Mock(spec_set=StarDojoAdapter, wraps=self.sim)
        self.log = Mock(spec_set=Recorder)
        self.travel = Travel(self.game, self.log)

    def test_roundtrip_confirms_six_arrivals_and_each_unit(self):
        visits = []
        arrived = lambda raw: visits.append(raw["Player"]["Location"])
        self.travel.go("SeedShop", arrived)
        self.game.wait_open.assert_called_once()
        self.game.shop_open.assert_not_called()
        self.travel.open_shop()
        self.travel.open_shop()
        self.game.shop_open.assert_called_once()
        self.travel.buy_one("472", 20)
        self.travel.buy_one("477", 70)
        self.assertEqual(self.game.buy_seed.call_args_list, [call("472", 20), call("477", 70)])
        self.travel.close_shop()
        self.travel.close_shop()
        self.game.shop_close.assert_called_once()
        last = inspect_world(self.travel.go("Farm", arrived))
        self.assertEqual(visits, ["BusStop", "Town", "SeedShop", "Town", "BusStop", "Farm"])
        self.assertEqual(last.money, 410)
        self.assertEqual(last.seeds, {"472": 3, "477": 1})
        self.assertFalse(last.shop)

    def test_only_stable_arrival_is_checked_and_recorded(self):
        raw = self.sim.observe()
        mid = {key: raw[key] for key in ("SaveId", "LoadId", "JourneyV6")}
        after = self.sim.observe()
        after["Player"]["Location"] = "BusStop"
        self.game.observe.side_effect = [raw, raw, dict(mid, Transit=True), after]
        arrived = Mock()
        self.travel.go("BusStop", arrived)
        arrived.assert_called_once_with(after)
        self.game.travel.assert_called_once()
        self.assertEqual(self.log.snapshot.call_count, 2)

    def test_only_explicit_unreachable_is_retried(self):
        self.game.travel.side_effect = lambda *args: self.raw.update(NavigationError="unreachable")
        depart, arrive = Mock(), Mock()
        with self.assertRaisesRegex(StopRun, "三次"):
            self.travel.go("SeedShop", on_arrive=arrive, on_depart=depart)
        self.assertEqual(self.game.travel.call_count, 3)
        depart.assert_called_once_with("Farm", "BusStop")
        arrive.assert_not_called()

    def test_departure_is_saved_after_wait_and_before_each_travel_command(self):
        events = []

        def depart(origin, target):
            self.assertEqual(origin, self.raw["Player"]["Location"])
            if target == "SeedShop":
                self.game.wait_open.assert_called_once()
                self.assertGreaterEqual(self.raw["GameState"]["Time"], 900)
            events.append(("depart", origin, target))

        def move(origin, target):
            events.append(("travel", origin, target))
            self.sim.travel(origin, target)

        self.game.travel.side_effect = move
        self.travel.go("SeedShop", on_depart=depart,
                       on_arrive=lambda raw: events.append(("arrive", raw["Player"]["Location"])))
        expected = []
        for origin, target in (("Farm", "BusStop"), ("BusStop", "Town"), ("Town", "SeedShop")):
            expected.extend([("depart", origin, target), ("travel", origin, target), ("arrive", target)])
        self.assertEqual(events, expected)

    def test_failed_departure_checkpoint_never_starts_a_leg(self):
        depart = Mock(side_effect=StopRun("无法保存行程"))
        with self.assertRaisesRegex(StopRun, "保存"):
            self.travel.go("SeedShop", on_depart=depart)
        self.game.travel.assert_not_called()

    def test_ack_timeout_leaves_only_the_expected_departure(self):
        self.game.travel.side_effect = RequestTimeout()
        depart, arrive = Mock(), Mock()
        with self.assertRaises(RequestTimeout):
            self.travel.go("SeedShop", on_arrive=arrive, on_depart=depart)
        depart.assert_called_once_with("Farm", "BusStop")
        arrive.assert_not_called()
        self.game.travel.assert_called_once()

    def test_unexpected_map_resources_or_session_change_stops_route(self):
        for group, key, value in (("Player", "Money", 499), ("Player", "Location", "SeedShop"),
                                  ("GameState", "Time", 600), (None, "WaterLeft", 39),
                                  (None, "LoadId", "b" * 32), (None, "NavigationError", "unexpected")):
            sim = SimTravel()
            game = Mock(spec_set=StarDojoAdapter, wraps=sim)

            def change(origin, destination):
                sim.travel(origin, destination)
                (sim.raw[group] if group else sim.raw)[key] = value

            game.travel.side_effect = change
            with self.subTest(key=key), self.assertRaises(StopRun):
                Travel(game, self.log).go("SeedShop")
            game.travel.assert_called_once()
            game.shop_open.assert_not_called()

    def test_late_game_and_stalled_clock_do_not_start_or_skip_wait(self):
        self.raw["GameState"]["Time"] = 1700
        with self.assertRaises(StopRun):
            self.travel.go("SeedShop")
        self.game.travel.assert_not_called()
        self.raw["GameState"]["Time"] = 630
        self.raw["Player"]["Location"] = "Town"
        self.game.wait_open.side_effect = lambda: None
        with patch("agent.skills.navigation.time.monotonic", side_effect=[0, 1, 211]), self.assertRaisesRegex(StopRun, "超时"):
            Travel(self.game, self.log).go("SeedShop")
        self.game.travel.assert_not_called()

    def test_transaction_requires_price_inventory_and_funds(self):
        self.raw["Player"]["Location"] = "SeedShop"
        self.raw["GameState"]["Time"] = 900
        self.sim.shop_open()
        for price, money, size in ((71, 500, 36), (70, 69, 36), (70, 500, 6)):
            self.raw["MaxItems"] = size
            self.raw["Player"]["Money"] = money
            with self.assertRaises(StopRun):
                Travel(self.game, self.log).buy_one("477", price)
        self.game.buy_seed.assert_not_called()

    def test_incomplete_wrong_or_double_transaction_is_not_accepted(self):
        for mutation in ("payment", "seed", "other", "two", "timeout"):
            sim = SimTravel()
            sim.raw["Player"]["Location"] = "SeedShop"
            sim.raw["GameState"]["Time"] = 900
            sim.shop_open()
            game = Mock(spec_set=StarDojoAdapter, wraps=sim)

            def broken(seed, price):
                sim.buy_seed(seed, price)
                player = sim.raw["Player"]
                if mutation == "payment":
                    player["Money"] += 1
                elif mutation == "seed":
                    player["Inventory"][5]["Quantity"] -= 1
                elif mutation == "other":
                    player["Inventory"][2] = None
                elif mutation == "two":
                    sim.buy_seed(seed, price)
                else:
                    raise RequestTimeout()

            game.buy_seed.side_effect = broken
            with self.subTest(mutation=mutation), self.assertRaises((StopRun, RequestTimeout)):
                Travel(game, self.log).buy_one("472", 20)
            game.buy_seed.assert_called_once()
