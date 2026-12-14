# 星露谷物语 V3 · 自主浇水与连续任务

给 StarDojo 的 **Agent Farming** 实验农场下达中文任务。千问为整批作物规划一次，Python 按范围和预算安排路线，逐株移动、选水壶、转向、浇水并验证。支持原始样例中的 16 株作物。沿用 V2 插件，单株规则模式也保留。

## 在这台 Mac 上运行

1. 如果已经打开带有一个 Mod 的实验游戏，直接进入下一步。否则先退出普通游戏，在 Finder 双击 [start-game.command](start-game.command)，或在项目目录运行 `./start-game.command`。启动窗口要保持打开。
2. 在标题画面选 **LOAD → Agent Farming**。等画面亮起，角色出现在农舍门口后，保持菜单关闭。不要选自己的存档。
3. 在另一个终端运行下面的命令。前两条检查环境和状态，`plan` 预览整批路线，`agent` 执行任务。运行期间请勿手动移动或切换物品。

```bash
cd "$HOME/百度网盘同步空间/workspace/stardew-valley"
uv run python main.py doctor
uv run python main.py observe
uv run python main.py plan "浇上排最右边的三株作物"
uv run python main.py agent "浇上排最右边的三株作物"
uv run python main.py agent "再浇三株"
uv run python main.py agent "检查农场还有多少株没有浇水"
uv run python main.py agent "把剩下的全部浇完，尽量少走路"
```

终端会显示模型的策略建议、程序排定的路线、站位、验证结果、进度和费用。复制第一行记录路径末尾的运行编号，执行 `uv run python main.py replay 运行编号` 可以离线回看输入、输出和截图路径。

要重新演示，在游戏里直接返回标题再载入 **Agent Farming**。请勿过夜，游戏会在过夜时写入存档。日常命令不会自动选档、保存或结束其他进程。成功退出码为 0，拒绝或失败为 1，手动中断为 130。

| 命令 | 用途 |
| --- | --- |
| `doctor` | 检查 SMAPI、插件、样例文件并请求真实观察。标题页有响应时会提示载入。 |
| `observe` | 读取实验农场的位置、工具和干湿状态，记录一次观察。 |
| `water-one` | 原有规则模式，固定浇 A6，不调用模型。 |
| `plan "任务"` | 预览路线和预计消耗，不发送角色动作、不改任务记忆。目标已湿时只展示选项。 |
| `agent "任务"` | 执行批量浇水、续浇或只读盘点。只读盘点不调用百炼。 |
| `replay 运行编号` | 只读本地记录，支持 V1、V2、V3，无需游戏和 API Key。 |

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
| 浇上排中间三株 | A4、A5、A6 |
| 隔一株浇一株，从上排左边开始 | A1、A3、A5、A7、A9 |
| 浇 A3 和 B5 | 只处理点名的两格 |
| 浇上排四株 | 按模型选择的路线取四株干作物 |
| 检查有没有漏浇的 | 显示干湿数量、缺水编号和当前资源 |
| 检查农场，把漏浇的补上 | 给所有干株浇水 |
| 帮我浇水，但是至少保留 250 点体力 | 从 270 体力起最多浇 10 株 |
| 优先浇离我最近的作物，最多使用 5 份水 | 就近浇至多 5 株 |
| 从右往左浇水，水壶至少保留 10 份水 | 每排从右向左，实时复核水量 |
| 在不耗尽体力的情况下，尽可能多浇一些作物 | 至少留 1 点体力 |

### 重复、补漏和续浇

“浇上排最右三株”锁定 A9、A8、A7。只剩 A7 是干的就只补 A7。若三株全湿、其余全干，重复这条命令会给出四个选项。只有在交互终端输入有效选项才会开始下一批，回车、无效输入、非交互终端都会安全结束。

```text
1. 继续往左浇三株（A6、A5、A4）
2. 浇完上排剩余六株
3. 浇完全部剩余十三株
4. 结束任务
```

“再浇三株”按上一批的范围和方向，从干株中取下一批。“继续”还会沿用上一次数量。上排浇完会提示是否换排。未找到可靠的上下文时，请明确说“从上排右边再浇三株”。点名、中间和隔株任务无法推断下一批的范围，需要重新指定行和数量。

本版本仅在原样例第一年春季第 2 天的单人农场工作。支持列出的中文表达及常见变体，数字请带单位。规则不清或涉及采收、购买、跨地图时应先查看 `plan`。不会自动补水、睡觉或跨天。

### 从哪里看懂一次决策

1. [world.py](agent/world.py) 把游戏状态转为稳定编号。[tasks.py](agent/tasks.py) 解析数量、行、资源下限和指定格子。查询走本地路径，重复任务由 [choices.py](agent/choices.py) 展示选择。
2. [strategy.py](agent/strategy.py) 将用户指令、约束和农场摘要发给百炼。明确指定的范围和预算会写入严格 JSON Schema，未指定路线时由千问选择。[model.py](agent/model.py) 关闭深度思考和自动重试，超时 15 秒。
3. [routes.py](agent/routes.py) 对锁定的作物排序，支持从左到右、从右到左、就近和蛇形。就近策略优先复用站位，再比较到候选站位的曼哈顿距离。实际可达性由游戏原生寻路判断，不保证全局最短路径。
4. [batch.py](agent/batch.py) 检查实际水量与体力，估算每株 1 份水、2 体力。[harness.py](watering/harness.py) 每株动手前重新检查游戏状态，逐株验证。四个站位都明确不可达时可重排剩余目标，一批最多调用模型 3 次。超时、未知结果或状态不一致时不重发，立即停止。
5. [TaskMemory](agent/memory.py) 只管本条命令。[SessionMemory](agent/session.py) 把成功任务写入 `runs/session.sqlite3`。新命令核对存档、地图、日期、全部作物的坐标、种子、存活和干湿状态。允许角色移动与时钟前进，进度回退会拒绝续浇。首次可从最新 V2 成功记录读取范围。查询、取消、失败和预览均不覆盖上一条成功记录。
6. [replay.py](agent/replay.py) 离线读取每次运行的 `events.jsonl`。整批结果看最后的 `task_end`，其中 `choice` 表示未选择下一批，`partial` 表示资源不足只执行了部分，`stopped` 表示已中止。任务记录无法恢复游戏存档。

调用费用按[北京地域公开原价](https://help.aliyun.com/zh/model-studio/model-pricing)与接口返回的 Token 数估算。单次输入在 32K 以内时，每百万输入和输出 Token 分别为 0.2 元、0.8 元。未收到用量时显示未知，实际费用以账单为准。

## V3 同局实测（2026-12-14）

每行是一条新的终端命令。只在开头读档一次，六条命令之间不重载，累计湿格按每步的游戏回读统计。

| 任务及本地记录 | 新浇目标 | 累计湿格 | 水量 / 体力 | 模型调用 |
| --- | --- | ---: | --- | ---: |
| [浇上排最右边三株](runs/20261214-110130-1p4wjmdh/events.jsonl) | A9、A8、A7 | 3 | 37 / 264 | 1 |
| [再浇三株](runs/20261214-110138-x9ou143u/events.jsonl) | A6、A5、A4 | 6 | 34 / 258 | 1 |
| [检查农场还有多少株没有浇水](runs/20261214-110144-4mohc32m/events.jsonl) | 无 | 6 | 34 / 258 | 0 |
| [把上排剩下的全部浇完](runs/20261214-110145-rxhfegcd/events.jsonl) | A3、A2、A1 | 9 | 31 / 252 | 1 |
| [把下排全部浇完](runs/20261214-110151-32x41lor/events.jsonl) | B1 至 B7 | 16 | 24 / 238 | 1 |
| [检查有没有漏浇](runs/20261214-110204-bp45wosv/events.jsonl) | 无 | 16 | 24 / 238 | 0 |

六步总计 4 次模型调用，命令内耗时合计 30.61 秒，估算 0.0009926 元。另一次[整批浇完 13 株](runs/20261214-110425-tv_h2d4e/events.jsonl)只调用了一次模型，用时 19.674 秒。[最终画面](runs/20261214-110425-tv_h2d4e/0092.png)与回放只保存在这台机器，Git 中没有游戏记录。

```bash
uv run python main.py replay 20261214-110425-tv_h2d4e
uv run python -m unittest discover -v
```

重复任务的交互菜单、旧日志续接、指定编号、部分补漏、隔株、中间、资源上限和回档失效做了实机验证。模型异常、不可达与丢失回执采用离线模拟。需要重新实测六步时，先让实验游戏停在标题画面，再手动执行 `uv run python -m tests.live_v3`。该命令会调用百炼、载入样例、操作角色，六步通过后返回标题。

## V2 历史验收（2026-12-14）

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

V2 从任务文字中确定数量，限定 JSON Schema 的 `quantity`，将剩余进度单独传入 `remaining`。V3 已改为整批规划，旧版逐株代码保留供对照和回归测试。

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
