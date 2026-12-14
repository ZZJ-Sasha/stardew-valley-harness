"""从源码目录定位运行文件，和启动时的工作目录无关。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
GAME = Path.home() / "Library/Application Support/Steam/steamapps/common/Stardew Valley/Contents/MacOS"
MOD = Path.home() / "Library/Application Support/StardewHarness/Mods/StardojoMod"
SAVE = Path.home() / ".config/StardewValley/Saves/StarDojo_396780002"
MIXED_SAVE = SAVE.parent / "AgentV4_496780004"
PRODUCTION_SAVE = SAVE.parent / "AgentV5_596780005"
JOURNEY_SAVE = SAVE.parent / "AgentV6_696780006"
ENV_FILE = ROOT / ".env"
