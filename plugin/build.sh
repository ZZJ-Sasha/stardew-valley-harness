#!/bin/bash
# 仅重建，不覆盖游戏、已安装插件或存档。可传入已下载的官方 tar.gz。
set -eu
base="$(cd "$(dirname "$0")" && pwd)"
game="${STARDEW_GAME_DIR:-$HOME/Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS}"
revision=e251401cf1e84ba07cbfa08283a7aba52290e578
sha256=24ff37755e07905b5dc07db52bbc7e2f08f047fd2a7c5ffd5b7b1f1863807151
if [[ ! -f "$game/StardewModdingAPI.dll" || ! -f "$game/Stardew Valley.dll" ]]; then
    echo '请检查游戏与 SMAPI 安装目录。' >&2
    exit 1
fi
if ! command -v dotnet >/dev/null; then
    echo '重建插件需 .NET SDK 8，已部署的插件不需要 SDK。' >&2
    exit 1
fi
work="$(mktemp -d "${TMPDIR:-/tmp}/stardew-build.XXXXXXXX")"
archive="${1:-$work/source.tar.gz}"
if [[ $# -eq 0 ]]; then
    curl --fail --location --show-error --retry 2 \
        "https://codeload.github.com/StarDojo2025/stardojo/tar.gz/$revision" -o "$archive"
fi
if [[ "$(shasum -a 256 "$archive" | cut -d ' ' -f 1)" != "$sha256" ]]; then
    echo '源码压缩包校验失败，未解压。' >&2
    exit 1
fi
mkdir "$work/src" "$work/StardojoMod"
tar -xzf "$archive" -C "$work/src" --strip-components 1 \
    "stardojo-$revision/StardojoMod" "stardojo-$revision/LICENSE" \
    "stardojo-$revision/env/tasks/saves/save_farming/StarDojo_396780002"
cd "$work/src"
git apply --check "$base/water-one.patch"
git apply "$base/water-one.patch"
cp "$base/Production.cs" "$base/Journey.cs" StardojoMod/actions/
dotnet build StardojoMod/StardojoMod.csproj -c Release --disable-build-servers -p:UseSharedCompilation=false \
    -p:EnableModDeploy=false -p:EnableModZip=false -p:GamePath="$game"
out=StardojoMod/bin/Release/net6.0/net6.0
cp "$out"/{StardojoMod,CBOR,Numbers,URIUtility}.dll StardojoMod/manifest.json LICENSE "$work/StardojoMod/"
echo "重建完成，未部署。插件目录 $work/StardojoMod"
echo "官方样例目录 $work/src/env/tasks/saves/save_farming/StarDojo_396780002"
