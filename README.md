# 星露谷物语自动浇水

在本机的 StarDojo 样例农场，让角色从门口走到作物旁、选水壶并只浇一株。决策使用 Python 规则，无需模型 Key、桌面录屏授权或模拟键鼠。

## 在这台 Mac 上运行

1. 如果已经打开带有一个 Mod 的实验游戏，直接进入下一步。否则先退出普通游戏，在 Finder 双击 [start-game.command](start-game.command)，或在项目目录运行 `./start-game.command`。启动窗口要保持打开。
2. 在标题画面选 **LOAD → Agent Farming**。等画面亮起，角色出现在农舍门口后，保持菜单关闭。不要选自己的存档。
3. 另开终端运行下面的命令。前两条用于检查，可以直接执行最后一条浇水。执行期间请勿手动移动或切换物品。

```bash
cd "$HOME/百度网盘同步空间/workspace/stardew-valley"
uv run python main.py doctor
uv run python main.py observe
uv run python main.py water-one
```

成功时会显示 `[验证] (64, 18) isWatered false → true`。在同一局重复运行会停止。要重看演示，在游戏内直接返回标题，再载入 **Agent Farming**。不要睡觉过夜，过夜会写入存档。程序不会自动选档、保存、杀进程或进入下一天。

| 命令 | 用途 |
| --- | --- |
| `doctor` | 检查 SMAPI、插件、样例文件并请求真实观察。标题页有响应时会提示载入。 |
| `observe` | 读取实验农场的位置、工具和干湿状态，记录一次观察。 |
| `water-one` | 每次只运行一个任务。成功退出码 0，安全停止或失败 1，手动中断 130。 |

## 从游戏状态到动作

第一版使用 [官方 save_farming 样例](https://github.com/StarDojo2025/stardojo/tree/e251401cf1e84ba07cbfa08283a7aba52290e578/env/tasks/saves/save_farming)。目标固定为第一年春季第 2 天、农场 `(64, 18)` 的种子 ID `472`。这是单株实验。官方 `farming_lite` 第 8 号任务要求浇 5 株。

| 环节 | 代码入口 | 实际行为 |
| --- | --- | --- |
| 读取 | [adapter.py](watering/adapter.py) | 向 `127.0.0.1:10783` 发送 `observe_v2%3`，收齐 `<EOF>` 后解析 JSON。 |
| 决策 | [policy.py](watering/policy.py) | `decide(goal, observation, history)` 只返回一条动作。优先站在目标上方，明确不可达才换相邻格。 |
| 执行 | [harness.py](watering/harness.py) | 检查动作后按绝对坐标寻路。按背包实际下标选壶，已朝向目标则跳过转向。使用前再观察一次。 |
| 验证 | [evaluator.py](watering/evaluator.py) | 对比使用前后每一株存活作物。仅目标由干变湿、其他作物不变且动画结束才成功。 |
| 记录 | [recorder.py](watering/recorder.py) | 在 `runs/<时间-随机后缀>/` 中保存 `events.jsonl` 和 PNG。截图不可用时记录原因。 |

例如本机返回的角色位置是 `{"X":64,"Y":15}`，作物坐标是字符串 `"64, 18"`。程序先将二者统一为格坐标。角色朝下时，正常指令依次为 `move%64%17`、`choose_item%2`、`use`。浇水回执超时后只读状态，不补发第二次。移动超时或断连后请先查看当前画面，再决定是否从标题重开。

## 2026-12-14 本机验收

Steam 版 1.6.15，SMAPI 4.5.2，Apple Silicon，Python 3.10.22。以下记录来自真实游戏，重开时通过插件从标题按指定目录名载入原始样例。三个常规命令始终只连接已打开的游戏。

| 独立实测 | 初始站位 | 结果 | 本地证据 |
| --- | --- | --- | --- |
| 1 | (64, 15) | 16 株干 → 15 株干 | [轨迹](runs/20261214-090516-ugsuzqvg/events.jsonl) · [起点](runs/20261214-090516-ugsuzqvg/0001.png) · [浇水](runs/20261214-090516-ugsuzqvg/0005.png) · [结束](runs/20261214-090516-ugsuzqvg/0007.png) |
| 2 | (64, 15) | 仅目标变湿 | [轨迹](runs/20261214-090545-atfr27ah/events.jsonl) |
| 3 | (64, 15) | 仅目标变湿 | [轨迹](runs/20261214-090608-gld2ftgo/events.jsonl) |
| 重复执行 | (64, 17) | 已浇过水，零动作 | [轨迹](runs/20261214-090610-zv2m1m_v/events.jsonl) |
| 转向专项 | (64, 17) 朝右 | 自行转向下方并浇水 | [轨迹](runs/20261214-090702-1crsayim/events.jsonl) |

前三轮每轮只有一次 `use`，体力从 270 降到 268。个人存档与备份、实验档与原样例均已逐文件核对。此前调试时的移动超时和过渡画面拒绝记录仍保留在 `runs/`。运行记录默认不进入 Git。

运行 `uv run python -m unittest discover -v` 可在不启动游戏的情况下测试协议、异常状态、动作顺序和截图。缺少水壶、个人存档、断连等场景使用模拟观察，避免实际触碰个人进度。

## 安装位置与重建

- SMAPI 通过 [官方 4.5.2 安装器](https://github.com/Pathoschild/SMAPI/releases/tag/4.5.2) 安装。Steam 日常启动仍走 SMAPI 默认目录，只加载它自带的 Console Commands 和 Save Backup。原版启动脚本在游戏目录的 `StardewValley-original`。
- [实验启动器](start-game.command) 用 `--mods-path` 单独加载 `~/Library/Application Support/StardewHarness/Mods/StardojoMod/`。本地接口仅监听回环地址。读档过渡、移动及使用工具期间临时允许后台推进，结束后恢复失焦暂停设置。
- 样例位于 `~/.config/StardewValley/Saves/StarDojo_396780002/`。首次安装时存档、启动偏好和原版启动脚本备份在 `~/Library/Application Support/StardewHarness/backups/pre-smapi-20261214.rlAFd2BV/`。
- Nexus 下载未成功，使用 [StarDojo e251401](https://github.com/StarDojo2025/stardojo/tree/e251401cf1e84ba07cbfa08283a7aba52290e578) 加[本地补丁](plugin/water-one.patch)编译。上游缺少 `testUtils.TestUtils`，实验构建禁用了依赖它的调试、购买和部分菜单功能，保留单株任务所需接口，额外核验存档 ID、单人状态、菜单、忙碌状态和浇水目标。直接换用普通版插件会缺少必需字段。
- 重建需 .NET SDK 8 和已安装的 SMAPI。运行 `./plugin/build.sh`，或向它传入上游固定版本的源码 tar.gz。脚本检查哈希、应用补丁并在临时目录构建，不部署。关闭游戏后可将输出的 `StardojoMod` 整个目录放入上述实验插件目录。不要复制到默认 `Mods`。本机已完成部署，正常运行无需 SDK。

如果连接失败，检查 `~/.config/StardewValley/ErrorLogs/SMAPI-latest.txt` 中是否出现 `StardojoMod`。若提示端口冲突，先确认是否已有实验窗口。程序不会关闭占用端口的进程。
