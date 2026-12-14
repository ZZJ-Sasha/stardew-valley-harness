using Microsoft.Xna.Framework;
using StardewValley;
using StardewValley.TerrainFeatures;
using StardewValley.Tools;

namespace ActionSpace.actions;

// 仅供单人实验档。地表独立于 Crops 返回，不能把无作物的地块一律当成裸地。
internal static class Production
{
    internal const string Save = "AgentV5_596780005";
    internal static bool Active => Journey.Active || (Game1.uniqueIDForThisGame == 596780005 && Game1.player?.Name == "Agent V5");
    internal static string LoadId { get; set; } = "";

    internal static bool TryPerform(string[] parts)
    {
        var player = Game1.player;
        var map = Game1.currentLocation;
        if (!Active || LoadId.Length == 0 || !ExperimentFarm.IsAllowed() || map.Name != "Farm"
            || Game1.year != 1 || Game1.currentSeason != "spring" || Game1.dayOfMonth != 2
            || Game1.timeOfDay is < 600 or >= 2400 || map.GetWeather().Weather != "Sun"
            || parts.Length != (parts[0] == "till_soil" ? 3 : 4) || parts[1].Length != 2 || parts[2].Length != 2
            || !int.TryParse(parts[1], out var x) || !int.TryParse(parts[2], out var y)
            || !ExperimentFarm.InPlot(x, y) || player.FacingDirection is < 0 or > 3
            || player.TilePoint.ToVector2() + Utility.DirectionsTileVectors[player.FacingDirection] != new Vector2(x, y))
            return false;

        var t = Read(x, y);
        var tool = player.CurrentTool;
        if (parts[0] == "till_soil")
        {
            if (!t.tillable || tool is not Hoe || tool.UpgradeLevel != 0 || player.Stamina < 3)
                return false;
            // 通过原生工具动画结算体力。直接调用 DoFunction(power: 0) 会少扣体力。
            Game1.pressUseToolButton();
            return true;
        }
        if (parts[0] == "plant_seed")
        {
            if (!t.plantable || parts[3] is not ("472" or "477") || player.Stamina < 1
                || player.ActiveObject is not { } seeds || seeds.QualifiedItemId != "(O)" + parts[3]
                || seeds.Stack < 1 || !map.CanPlantSeedsHere(parts[3], x, y, false, out _))
                return false;
            // 游戏执行播种并消耗一颗种子。不得自行写入作物或扣减库存。
            return Utility.tryToPlaceItem(map, seeds, x * 64 + 32, y * 64 + 32);
        }
        if (parts[0] != "clear_tile" || t.obstacle_id != parts[3] || t.tilled || t.seed_id != null
            || tool == null || player.Stamina < (t.obstacle == "weeds" ? 1 : 3)
            || !map.Objects.TryGetValue(t.position, out var obj))
            return false;
        if (t.obstacle == "weeds" && tool.ItemId == "47" && tool.isScythe())
        {
            // 只把动作交给目标杂草处理，避免整片挥镰伤及相邻作物。
            if (obj.performToolAction(tool))
                map.removeObject(t.position, false);
            return true;
        }
        if (tool.UpgradeLevel != 0 || !(t.obstacle == "twig" && tool is Axe
                                      || t.obstacle == "stone" && tool is Pickaxe))
            return false;
        Game1.pressUseToolButton();
        return true;
    }

    internal static IEnumerable<object> Tiles()
    {
        for (int y = 18; y <= 19; y++)
            for (int x = 59; ExperimentFarm.InPlot(x, y); x++)
                yield return Read(x, y);
    }

    private record Tile(string id, Vector2 position, string? obstacle, string? obstacle_id,
                        bool tillable, bool tilled, bool watered, bool plantable, string? seed_id, bool occupied);

    private static Tile Read(int x, int y)
    {
        var map = Game1.currentLocation;
        var pos = new Vector2(x, y);
        map.terrainFeatures.TryGetValue(pos, out var terrain);
        map.Objects.TryGetValue(pos, out var obj);
        var dirt = terrain as HoeDirt;
        var seed = dirt?.crop?.netSeedIndex.Value;
        string? obstacle = obj switch
        {
            null when terrain == null || dirt != null => null,
            { ItemId: "674" or "675" or "784" } when terrain == null && obj.IsWeeds() => "weeds",
            { ItemId: "294" or "295" } when terrain == null && obj.IsTwig() => "twig",
            { ItemId: "343" or "450" } when terrain == null && obj.IsBreakableStone() => "stone",
            _ => "unknown"
        };
        bool occupied = obstacle != null || dirt?.crop != null;
        // 站在裸地上的角色会移动，不将其位置计为永久占用。
        bool tillable = !occupied && terrain == null && map.doesTileHaveProperty(x, y, "Diggable", "Back") != null
            && map.CanItemBePlacedHere(pos, itemIsPassable: true);
        bool plantable = !occupied && dirt != null && dirt.canPlantThisSeedHere("472")
            && dirt.canPlantThisSeedHere("477");
        return new Tile((y == 18 ? "A" : "B") + (x - 58), pos, obstacle, obj?.ItemId,
                        tillable, dirt != null, dirt?.isWatered() == true, plantable, seed, occupied);
    }
}
