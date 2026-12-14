#!/bin/bash
set -eu

game="$HOME/Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS"
mods="$HOME/Library/Application Support/StardewHarness/Mods"
if [[ ! -x "$game/StardewModdingAPI" || ! -f "$mods/StardojoMod/StardojoMod.dll" ]]; then
    echo '未找到 SMAPI 或实验插件，请查看 README。' >&2
    exit 1
fi
if /usr/bin/pgrep -x 'Stardew Valley|StardewModdingAPI' >/dev/null || /usr/sbin/lsof -nP -iTCP:10783 -sTCP:LISTEN >/dev/null; then
    echo '游戏已启动或 10783 正被使用。请先检查已打开的游戏。' >&2
    exit 1
fi
cd "$game"
echo '跨图采购选 Agent V6，农业生产选 Agent V5，综合管理选 Agent V4，浇水选 Agent Farming。进入农场后再运行命令。'
exec ./StardewModdingAPI --mods-path "$mods"
