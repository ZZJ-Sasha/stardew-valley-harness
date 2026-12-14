# 星露谷物语 · 百炼游戏 Agent

在 StarDojo 实验农场输入一句中文，让千问选择浇水目标。Python 负责移动、转向、使用水壶，并逐株检查游戏中的真实干湿变化。支持 1～5 株，原来的单株规则模式仍可单独使用。

## 在这台 Mac 上运行

1. 如果已经打开带有一个 Mod 的实验游戏，直接进入下一步。否则先退出普通游戏，在 Finder 双击 [start-game.command](start-game.command)，或在项目目录运行 `./start-game.command`。启动窗口要保持打开。
2. 在标题画面选 **LOAD → Agent Farming**。等画面亮起，角色出现在农舍门口后，保持菜单关闭。不要选自己的存档。
3. 在另一个终端执行下面的命令。前两条检查环境和状态，`plan` 让模型预览第一步，最后的 `agent` 才开始浇水。运行期间请勿手动移动或切换物品。

```bash
cd "$HOME/百度网盘同步空间/workspace/stardew-valley"
uv run python main.py doctor
uv run python main.py observe
uv run python main.py plan "浇上排最右边的三株作物"
uv run python main.py agent "浇上排最右边的三株作物"
```

终端会显示每轮候选、选择理由、站位、验证结果、进度和费用。复制第一行记录路径末尾的运行编号，执行 `uv run python main.py replay 运行编号` 可以离线回看输入、输出和每一步截图路径。

要重新演示，在游戏里直接返回标题再载入 **Agent Farming**。请勿过夜，游戏会在过夜时写入存档。日常命令不会自动选档、保存或结束其他进程。成功退出码为 0，拒绝或失败为 1，手动中断为 130。

| 命令 | 用途 |
| --- | --- |
| `doctor` | 检查 SMAPI、插件、样例文件并请求真实观察。标题页有响应时会提示载入。 |
| `observe` | 读取实验农场的位置、工具和干湿状态，记录一次观察。 |
| `water-one` | 原有规则模式，固定浇 A6，不调用模型。 |
| `plan "任务"` | 基于当前样例农场调用一次百炼，只预览第一步，不操作角色。 |
| `agent "任务"` | 每次调用模型选一株，实际执行并回读，完成指定数量后结束。 |
| `replay 运行编号` | 只读本地记录，支持 V1 与 V2，无需游戏和 API Key。 |

## 模型能看到什么

模型使用 [百炼 Qwen3.7-Flash](https://help.aliyun.com/zh/model-studio/qwen3-7-flash)。`plan` 和 `agent` 仅读取根目录 `.env` 的 `ALIYUN_API_KEY`，使用北京地域 OpenAI 兼容接口。保持文件仅本人可读写。Git 忽略 `.env` 和运行记录，网盘同步设置独立于 Git，请自行控制同步目录的访问权限。

发给百炼的是中文任务、两排作物、坐标、工具状态、体力、水量和本轮进度。密钥只用于 API 鉴权。截图、存档内容文件及角色身份字段不进入提示词。不要把私人信息写进任务，任务文本会随请求一起保存在本地。

按初始样例的固定坐标编号，缺株或已湿时其他编号不变。

```text
列 X    59 60 61 62 63 64 65 66 67
上排 18  A1 A2 A3 A4 A5 A6 A7 A8 A9
下排 19  B1 B2 B3 B4 B5 B6 B7
```

| 指令 | 从原始样例开始的目标 |
| --- | --- |
| 浇上排最右边的三株作物 | A7、A8、A9 |
| 浇下排最左边的两株作物 | B1、B2 |
| 浇距离我最近的一株作物 | A6，距起点 (64, 15) 三格 |
| 浇上排四株 | 模型可以自行选择上排的四株干作物 |

请明确写数量和单位，例如“一株”“两棵”“3 株”。本版只做单一浇水任务。最近距离按任务开始时的格子曼哈顿距离计算，同距时优先 A 排再按编号升序。指定最左、最右、最近的范围含已湿目标时会停止，防止重复运行造成范围外移。仅指定数量时可以另选干株。

### 从哪里看懂一次决策

1. [world.py](agent/world.py) 将游戏状态转为稳定编号和地图摘要。[prompts.py](agent/prompts.py) 描述模型可执行的工作。
2. [planner.py](agent/planner.py) 生成严格 JSON Schema，核对数量、行、方向和候选 ID。[model.py](agent/model.py) 关闭深度思考和 SDK 自动重试，超时 15 秒。
3. [memory.py](agent/memory.py) 保存本轮承诺的范围、已完成编号和确认不可达的目标。[runner.py](agent/runner.py) 每次只执行一株，把真实结果交给下一轮。最多请求 10 次。模型拒绝、超时或状态变化时停止，已完成的部分会单独记录。
4. [harness.py](watering/harness.py) 重读决策所依据的游戏状态，调用已有单株技能。新版插件在游戏线程上校验存档、位置、工具、种子和干湿状态，禁止直接发送任意动作。
5. [replay.py](agent/replay.py) 按 `events.jsonl` 的顺序显示决策、动作及截图。只有 `task_end` 的 `success` 表示整个 V2 任务完成，单株成功不能代表整轮成功。

调用费用按[北京地域公开原价](https://help.aliyun.com/zh/model-studio/model-pricing)与接口返回的 Token 数估算。单次输入在 32K 以内时，每百万输入和输出 Token 分别为 0.2 元、0.8 元。未收到用量时显示未知，实际费用以账单为准。

## V2 验收与复现（2026-12-14）

在本机目录中可以直接回看完整三株任务，含模型每轮输入和选择理由。

```bash
uv run python main.py replay 20261214-095715-m753a3x8
```

本次 [实测记录](runs/20261214-095715-m753a3x8/events.jsonl) 中，模型依次选择 A9、A8、A7。游戏返回的水量为 40 → 39 → 38 → 37。三次模型调用共 2,727 个输入和 234 个输出 Token，任务用时 9.116 秒，估算 0.0007326 元。运行记录仅保存在本地工作区，不随 Git 提交。

| 验收批次 | 上排最右三株 | 下排最左两株 | 距离最近一株 | 说明 |
| --- | --- | --- | --- | --- |
| 首批 | 0/3 | 3/3 | 2/3 | [三株任务](runs/20261214-095231-4mv2zpjn/events.jsonl) 在最后一轮把总数写成 1，[一株任务](runs/20261214-095358-eh9lmdsm/events.jsonl) 有一次写成 0。程序拒绝执行不一致的决策。 |
| 固定总数后 | 2/3 | 3/3 | 3/3 | [一次正确选点](runs/20261214-095536-3dlb0nv1/events.jsonl) 的中文说明长 119 字，超出原有的 100 字检查。 |
| 最终版本 | [3/3](runs/20261214-095715-m753a3x8/events.jsonl) | [3/3](runs/20261214-095800-woznutas/events.jsonl) | [3/3](runs/20261214-095839-kqdx7to6/events.jsonl) | 每轮均从原始样例载入，游戏回读符合预定坐标集合。 |

当前版本从任务文字中确定数量，限定 JSON Schema 的 `quantity`，将剩余进度单独传入 `remaining`。理由独立校验，允许最多 512 字。执行时仍要求目标编号、动作、数量和所属轮次全部一致。

最终九轮共调用百炼 18 次，输入 16,440 个 Token，输出 1,431 个 Token，估算 0.0044328 元。九轮共保存 147 张游戏截图。三株、两株、单株任务平均用时分别约 9.08、7.15、3.06 秒，不含重新载入存档。这里只验证了当前样例和三条中文指令。四株、五株、断连、超时、错误存档和不可达等情况通过模拟测试验证。

日常测试可运行 `uv run python -m unittest discover -v`。若要重新做完整实机验收，请先打开实验游戏并留在标题页，再单独运行 `uv run python -m tests.live_acceptance`。该脚本**会产生百炼调用费用**，每项任务从同一份官方样例独立启动三次，回读核对实际变湿的坐标、水量、种子、截图和执行轨迹，每轮结束后退回标题，不保存本轮进度。不要在验收过程中手动操作角色。

## 单株技能和 V1 兼容

第一版使用 [官方 save_farming 样例](https://github.com/StarDojo2025/stardojo/tree/e251401cf1e84ba07cbfa08283a7aba52290e578/env/tasks/saves/save_farming)。目标固定为第一年春季第 2 天、农场 `(64, 18)` 的种子 ID `472`。这是单株实验。官方 `farming_lite` 第 8 号任务要求浇 5 株。

| 环节 | 代码入口 | 实际行为 |
| --- | --- | --- |
| 读取 | [adapter.py](watering/adapter.py) | 向 `127.0.0.1:10783` 发送 `observe_v2%3`，收齐 `<EOF>` 后解析 JSON。 |
| 决策 | [policy.py](watering/policy.py) | `decide(goal, observation, history)` 只返回一条动作。优先站在目标上方，明确不可达才换相邻格。 |
| 执行 | [harness.py](watering/harness.py) | 检查动作后按绝对坐标寻路。按背包实际下标选壶，已朝向目标则跳过转向。使用前再观察一次。 |
| 验证 | [evaluator.py](watering/evaluator.py) | 对比使用前后每一株存活作物。仅目标由干变湿、其他作物不变且动画结束才成功。 |
| 记录 | [recorder.py](watering/recorder.py) | 在 `runs/<时间-随机后缀>/` 中保存 `events.jsonl` 和 PNG。截图不可用时记录原因。 |

例如本机返回的角色位置是 `{"X":64,"Y":15}`，作物坐标是字符串 `"64, 18"`。程序先将二者统一为格坐标。角色朝下时，正常指令依次为 `move%64%17`、`choose_item%2`、`use`。浇水回执超时后只读状态，不补发第二次。移动超时或断连后请先查看当前画面，再决定是否从标题重开。

## V1 本机验收（2026-12-14）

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
- V2 部署前的插件副本在 `~/Library/Application Support/StardewHarness/backups/watering-v1.wOAM6rAv/`。V1 的 `use` 仍只操作 A6，V2 用带目标坐标和种子 ID 的 `water_crop`。插件按实际画面尺寸抓取当前帧，失败时不沿用旧图。
- Nexus 下载未成功，使用 [StarDojo e251401](https://github.com/StarDojo2025/stardojo/tree/e251401cf1e84ba07cbfa08283a7aba52290e578) 加[本地补丁](plugin/water-one.patch)编译。上游缺少 `testUtils.TestUtils`，实验构建禁用了依赖它的调试、购买和部分菜单功能，保留浇水所需接口，额外核验存档 ID、单人状态、菜单、忙碌状态和浇水目标。直接换用普通版插件会缺少必需字段。
- 重建需 .NET SDK 8 和已安装的 SMAPI。运行 `./plugin/build.sh`，或向它传入上游固定版本的源码 tar.gz。脚本检查哈希、应用补丁并在临时目录构建，不部署。关闭游戏后可将输出的 `StardojoMod` 整个目录放入上述实验插件目录。不要复制到默认 `Mods`。本机已完成部署，正常运行无需 SDK。

如果连接失败，检查 `~/.config/StardewValley/ErrorLogs/SMAPI-latest.txt` 中是否出现 `StardojoMod`。若提示端口冲突，先确认是否已有实验窗口。程序不会关闭占用端口的进程。
