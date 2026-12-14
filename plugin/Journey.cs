using Microsoft.Xna.Framework;
using Microsoft.Xna.Framework.Input;
using StardewModdingAPI;
using StardewValley;
using StardewValley.Menus;
using StardewValley.Pathfinding;

namespace ActionSpace.actions;

// 每条导航只允许跨一条相邻边。沿用原生自动寻路，边界由碰撞触发，店门和柜台需站定交互。
internal static class Journey
{
    internal const string Save = "AgentV6_696780006";
    internal static bool Active => Game1.uniqueIDForThisGame == 696780006 && Game1.player?.Name == "Agent V6";
    internal static bool OnRoute => Active && Game1.currentLocation?.Name is "Farm" or "BusStop" or "Town" or "SeedShop";
    internal static string Error { get; private set; } = "";
    private record Leg(string From, string To, Point Goal, Point? Action, Point Landing, long Deadline,
                       PathFindController? Controller);
    private static Leg? leg;
    private static ShopMenu? opened;
    private static bool interacted;
    private static int balance;
    internal static bool Busy => leg != null;
    internal static ShopMenu? Shop => Active && opened != null && Game1.activeClickableMenu == opened
        && opened.ShopId == Game1.shop_generalStore && Game1.currentLocation.Name == "SeedShop"
        && !Game1.dialogueUp && !Game1.eventUp ? opened : null;

    internal static void Reset()
    {
        leg = null;
        Error = "";
        opened = null;
    }

    private static bool Safe => Context.IsWorldReady && ExperimentFarm.IsAllowed() && OnRoute
        && Production.LoadId.Length != 0 && Game1.year == 1 && Game1.currentSeason == "spring"
        && Game1.dayOfMonth == 2 && Game1.timeOfDay is >= 600 and < 2400 && !Game1.isRaining
        && !Game1.eventUp && !Game1.dialogueUp && !Game1.player.UsingTool;

    internal static bool Command(string[] args, IMonitor monitor)
    {
        if (!Safe || Busy || Game1.isWarping || Game1.fadeToBlack)
            return false;
        try
        {
            if (args[0] == "buy_seed")
                return args.Length == 3 && Buy(args[1], args[2], monitor);
            if (args[0] == "shop_close" && args.Length == 1 && Shop is { heldItem: null } shop && shop.readyToClose())
            {
                shop.exitThisMenu();
                opened = null;
                return Game1.activeClickableMenu == null;
            }
            if (Game1.activeClickableMenu != null || Game1.paused || !Game1.player.canMove
                || Game1.player.controller != null)
                return false;
            var map = Game1.currentLocation;
            if (args[0] == "wait_open")
                return args.Length == 1 && map.Name == "Town" && Game1.timeOfDay <= 900;
            var counter = args.Length == 1 && args[0] == "shop_open" && map.Name == "SeedShop";
            if (!counter && (args[0] != "travel" || args.Length != 3 || args[1] != map.Name))
                return false;
            var target = counter ? "SeedShop" : args[2];
            if (target == "SeedShop" && Game1.timeOfDay is < 900 or >= 1700)
                return false;
            Reset();
            interacted = false;
            if (counter)
            {
                // (4,18) 是柜台本身，必须从南侧站位面朝上交互。
                monitor.Log($"V6 柜台 {map.doesTileHaveProperty(4, 18, "Action", "Buildings")}", LogLevel.Info);
                if (!Walk(new Point(4, 19), target, new Point(4, 18), Point.Zero, monitor))
                    Error = "unreachable";
                return true;
            }
            if (map.Name == "Town" && target == "SeedShop")
            {
                foreach (var pair in map.doors.Pairs)
                {
                    if (pair.Value != target)
                        continue;
                    var door = pair.Key;
                    string[] action = (map.doesTileHaveProperty(door.X, door.Y, "Action", "Buildings") ?? "").Split(' ');
                    if (action.Length < 4 || action[3] != target || !int.TryParse(action[1], out int x)
                        || !int.TryParse(action[2], out int y))
                        continue;
                    if (Walk(new Point(door.X, door.Y + 1), target, door, new Point(x, y), monitor))
                        return true;
                }
                return false;
            }
            if ((map.Name, target) is not (("Farm", "BusStop") or ("BusStop", "Farm") or
                ("BusStop", "Town") or ("Town", "BusStop") or ("SeedShop", "Town")))
                return false;

            var here = Game1.player.TilePoint;
            foreach (var w in map.warps.Where(w => w.TargetName == target)
                         .OrderBy(w => Math.Abs(w.X - here.X) + Math.Abs(w.Y - here.Y)))
            {
                if (Walk(new Point(w.X, w.Y), target, null, new Point(w.TargetX, w.TargetY), monitor))
                    return true;
            }
            Error = "unreachable";
            return true;
        }
        catch (Exception ex)
        {
            monitor.Log($"V6 交互失败 {ex.Message}", LogLevel.Error);
            return false;
        }
    }

    private static bool Walk(Point goal, string to, Point? action, Point landing, IMonitor monitor)
    {
        var player = Game1.player;
        var map = Game1.currentLocation;
        if (player.TilePoint != goal)
        {
            var path = new PathFindController(player, map, goal, -1, null, 10000);
            if (path.pathToEndPoint == null || path.pathToEndPoint.Count == 0)
                return false;
            player.controller = path;
        }
        leg = new Leg(map.Name, to, goal, action, landing, Environment.TickCount64 + 48000, player.controller);
        monitor.Log($"V6 {map.Name} {player.TilePoint} → {goal} → {to} {landing}", LogLevel.Info);
        return true;
    }

    private static void Stop(string reason, IMonitor monitor)
    {
        if (Active && !Game1.isWarping && leg?.Controller != null && Game1.player.controller == leg.Controller)
        {
            Game1.player.controller = null;
            Game1.player.Halt();
        }
        leg = null;
        Error = reason;
        if (reason.Length > 0)
            monitor.Log($"V6 导航停止 {reason} {Game1.currentLocation?.Name} {Game1.player?.TilePoint}", LogLevel.Warn);
    }

    internal static void Tick(IMonitor monitor)
    {
        if (leg is not { } step)
            return;
        try
        {
            if (Environment.TickCount64 >= step.Deadline)
            {
                Stop("timeout", monitor);
                return;
            }
            if (!Context.IsWorldReady || Game1.isWarping || Game1.fadeToBlack)
                return;
            if (!Safe)
            {
                Stop("interrupted", monitor);
                return;
            }
            var player = Game1.player;
            var map = Game1.currentLocation;
            if (map.Name != step.From)
            {
                if (!player.canMove)
                    return;
                var delta = player.TilePoint - step.Landing;
                Stop(map.Name == step.To && Math.Abs(delta.X) <= 3 && Math.Abs(delta.Y) <= 3
                    ? "" : "unexpected_arrival", monitor);
                return;
            }
            if (Game1.activeClickableMenu != null)
            {
                if (step.From == step.To && interacted && Game1.activeClickableMenu is ShopMenu shop
                    && opened == shop && shop.ShopId == Game1.shop_generalStore && shop.heldItem == null)
                {
                    if (shop.safetyTimer > 0)
                        return;
                    balance = player.Money;
                    Stop("", monitor);
                }
                else
                    Stop("unexpected_menu", monitor);
                return;
            }
            if ((player.controller != null && player.controller != step.Controller) || (interacted && step.From == step.To))
            {
                Stop("interrupted", monitor);
                return;
            }
            if (player.controller != null || interacted || !player.canMove)
                return;
            if (step.Action is not Point tile || player.TilePoint != step.Goal)
            {
                Stop("unreachable", monitor);
                return;
            }
            interacted = true;
            player.faceDirection(0);
            if (Game1.timeOfDay is < 900 or >= 1700
                || !map.checkAction(new xTile.Dimensions.Location(tile.X, tile.Y), Game1.viewport, player))
                Stop("interaction_failed", monitor);
            else if (step.From == step.To)
            {
                opened = Game1.activeClickableMenu as ShopMenu;
                monitor.Log($"V6 柜台菜单 {opened?.ShopId} 期望 {Game1.shop_generalStore}", LogLevel.Info);
            }
        }
        catch (Exception ex)
        {
            monitor.Log($"V6 导航异常 {ex.Message}", LogLevel.Error);
            Stop("navigation_error", monitor);
        }
    }

    internal static Dictionary<string, int> Prices()
    {
        var result = new Dictionary<string, int>();
        if (Shop is not { currency: 0, heldItem: null } shop)
            return result;
        foreach (var item in shop.forSale.OfType<StardewValley.Object>())
            if (item.ItemId is "472" or "477" && shop.itemPriceAndStock.TryGetValue(item, out var quote)
                && quote.Price > 0 && quote.Stock > 0 && string.IsNullOrEmpty(quote.TradeItem))
                result.Add(item.ItemId, quote.Price);
        return result;
    }

    // 使用真实菜单的一次左键购买，再放进目标堆叠或空槽。结果不明时严禁再次点击。
    private static bool Buy(string seed, string expected, IMonitor monitor)
    {
        bool Refuse(string reason)
        {
            monitor.Log($"V6 停止购买：{reason}", LogLevel.Warn);
            return false;
        }
        // 菜单按上一帧 Shift 键状态决定是否批量购买；前后两帧都要排除加购键。
        static bool Bulk(KeyboardState state) => state.IsKeyDown(Keys.LeftShift) || state.IsKeyDown(Keys.RightShift)
            || state.IsKeyDown(Keys.LeftControl) || state.IsKeyDown(Keys.RightControl);
        if (Bulk(Game1.oldKBState) || Bulk(Game1.GetKeyboardState()))
            return Refuse("批量购买按键未释放");
        if (Shop is not { heldItem: null } shop || shop.safetyTimer > 0 || Game1.timeOfDay is < 900 or >= 1700
            || !Prices().TryGetValue(seed, out var price) || price.ToString() != expected
            || Game1.player.Money != balance || balance < price)
            return Refuse("菜单、营业时间、价格或余额发生变化");
        int row = shop.forSale.FindIndex(s => s is StardewValley.Object o && o.ItemId == seed);
        var bag = Game1.player.Items;
        var slots = Enumerable.Range(0, ExperimentFarm.Slots);
        int slot = slots.FirstOrDefault(i => bag[i]?.QualifiedItemId == "(O)" + seed
            && bag[i].Quality == 0 && bag[i].Stack < bag[i].maximumStackSize(), -1);
        if (slot < 0)
            slot = slots.FirstOrDefault(i => bag[i] == null, -1);
        if (slot < 0 || slot >= shop.inventory.inventory.Count || row < 0)
            return Refuse($"商品行 {row} 或背包槽 {slot} 不可用");
        var target = shop.inventory.inventory[slot].bounds.Center;
        if (shop.inventory.getInventoryPositionOfClick(target.X, target.Y) != slot)
            return Refuse($"背包格与点击位置不一致 {slot} {target}");
        for (int n = 0; n < shop.forSale.Count && (row < shop.currentItemIndex
             || row >= shop.currentItemIndex + shop.forSaleButtons.Count); n++)
            shop.receiveScrollWheelAction(row < shop.currentItemIndex ? 1 : -1);
        int visible = row - shop.currentItemIndex;
        if (visible < 0 || visible >= shop.forSaleButtons.Count)
            return Refuse($"商品行 {row} 不可见");
        var button = shop.forSaleButtons[visible].bounds.Center;
        int money = Game1.player.Money, count = bag[slot]?.Stack ?? 0;
        shop.receiveLeftClick(button.X, button.Y);
        if (Game1.player.Money != money - price)
            return Refuse($"点击 {row} 行 {button} 后扣款与报价不符");
        if (shop.heldItem is Item item && item.QualifiedItemId == "(O)" + seed && item.Stack == 1)
            shop.receiveLeftClick(target.X, target.Y);
        if (shop.heldItem != null || bag[slot]?.QualifiedItemId != "(O)" + seed || bag[slot].Stack != count + 1)
            return Refuse($"付款后物品未正确入包 {slot}");
        balance = Game1.player.Money;
        return true;
    }
}
