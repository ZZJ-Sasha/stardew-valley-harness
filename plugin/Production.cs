using Microsoft.Xna.Framework;
using StardewValley;
using StardewValley.TerrainFeatures;
using StardewValley.Tools;

namespace ActionSpace.actions;

// 仅供单人实验档。地表独立于 Crops 返回，不能把无作物的地块一律当成裸地。
internal static class Production
{
    internal const string Save = "AgentV5_596780005";
    internal static bool Active => Game1.uniqueIDForThisGame == 596780005 && Game1.player?.Name == "Agent V5";
    internal static string LoadId { get; set; } = "";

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
