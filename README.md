# 星露谷物语 · 农场 Agent

[快速开始](#快速开始) · [运行条件](#运行条件) · [使用示例](#使用示例) · [架构与代码阅读](Docs/项目架构与代码阅读指南.md) · [安装与排错](Docs/环境安装与运行指南.md)

## 项目简介

本项目基于 [StarDojo](https://github.com/StarDojo2025/stardojo) 的游戏交互插件，在《星露谷物语》中实现了一套面向**长程任务（Long-horizon Tasks）和复杂任务（Complex Tasks）的 Agent Harness**。

系统结合大语言模型的决策能力与程序化的任务调度机制，实现了环境感知、任务规划、技能调用、状态管理、执行验证和中断恢复等能力，使 AI 能够在真实游戏环境中连续完成具有多阶段依赖关系的任务。

当前版本 **V6** 已支持通过自然语言指令执行跨地图导航、自主采购、整地、种植、浇水和收获等操作。

### 长程任务示例

> 帮我种五格防风草。

在 Agent V6 初始农场，玩家通过网页提交这条指令后，Agent 分四个阶段完成任务。

1. **核算库存与预算。** 背包已有 2 颗防风草种子，还需补买 3 颗。每颗 20 金，网页会请玩家确认是否花费 60 枚游戏金币。
2. **选地与规划。** 玩家确认补买后，千问从可用地块中选出五格。程序校验地块和资源，出发前保存每格所需的操作。
3. **跨地图采购。** 角色经过公交站和小镇，前往皮埃尔杂货店。每买一颗，程序都核对金币扣减和种子入包情况。买齐后余额从 500 金降至 440 金。
4. **返场种植与验证。** 角色返回农场，复查原定五格，按需清理、锄地、播种和浇水。程序逐格核对新苗品种、种子消耗和土壤湿度，汇总完成数量。

## Agent Harness 核心机制

模型参与选地和作业排序。Harness 负责校验计划、调度技能并从游戏中回读结果。只有核实动作成功后，系统才把对应步骤标记为已完成。

```mermaid
flowchart LR
    A["观察现场"] --> B["理解任务"]
    B --> C["核算与规划"]
    C --> D["执行技能"]
    D --> E["回读验证"]
    E --> F["记录进度"]
    F -->|还有步骤| A
    F -->|目标达成| G["完成"]
```

| 核心机制 | 实现方式 |
| --- | --- |
| 环境感知（Observation） | 通过定制插件读取角色位置、地图、地块、作物、背包和资源状态。 |
| 任务解析（Task Parsing） | 从中文指令中提取任务类型、作物、数量、范围和预算限制。 |
| 任务规划（Planning） | 程序筛选可行目标并核算资源，按需调用模型选地或排序，再校验返回的计划。 |
| 任务调度（Orchestration） | 执行器按步骤依赖安排采购、返场和农业生产，进入下一阶段前复核现场。 |
| 技能执行（Skills） | 将导航、采购、清理、锄地、播种、浇水和收获封装为可组合的操作。 |
| 执行验证（Verification） | 对比动作前后的游戏状态，核对目标地块、物品数量和资源变化。 |
| 任务记忆（Memory） | 将选定地块、采购进度和已完成步骤保存在本机 SQLite 数据库中。 |
| 中断恢复（Recovery） | 若已核实买到 1 颗，同局继续时只需确认剩余 2 颗的费用（40 金）。成交结果不明时停止，避免重复购买。 |

## 项目演进

点击版本查看当时的代码，点击阶段名称阅读实现过程和验收记录。日常运行请使用主分支的最新代码。

| Git Tag | 阶段 | 重点 |
| --- | --- | --- |
| [V1](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V1) | [单株浇水与规则执行](Docs/V1-单株浇水与规则执行.md) | 让一次动作可以被验证 |
| [V2](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V2) | [大模型决策与多目标浇水](Docs/V2-大模型决策与多目标浇水.md) | 让模型选择目标，程序检查范围 |
| [V3](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V3) | [批量规划与连续任务](Docs/V3-批量规划与连续任务.md) | 路线、任务记忆与补漏 |
| [V4](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V4) | [作物收获与综合管理](Docs/V4-作物收获与综合管理.md) | 组合采收和浇水技能 |
| [V5](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V5) | [自主选地与种植](Docs/V5-自主选地与种植.md) | 按土地状态安排多步生产 |
| [V6](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/V6) | [跨地图导航与自主采购](Docs/V6-跨地图导航与自主采购.md) | 跨图保持目标、预算与中断恢复 |
| [Web-V1](https://github.com/ZZJ-Sasha/stardew-valley-harness/tree/Web-V1) | [农场小助手](Docs/农场小助手.md) | 网页操作、进度反馈与人工确认 |

## 支持功能

| 功能 | 指令示例 | 行为 |
| --- | --- | --- |
| 农场盘点 | 检查一下农场 | 读取地块、作物、种子、工具和资源，无需模型 |
| 导航与采购 | 去皮埃尔杂货店、买三颗防风草种子、回农场 | V6 支持分别下达这三条指令，提前到达会等到 09:00 开门 |
| 预算与种植 | 种五格防风草，最多花40金 | 初始档可补买两颗，连同库存完成四格 |
| 整地与播种 | 在上排种三格羽衣甘蓝 | 按需清理杂物、锄地、播种和浇水 |
| 范围浇水 | 浇上排最右边的三株作物 | 按位置和数量选目标，核对干湿和用水量 |
| 收获与养护 | 成熟的收获，缺水的浇水 | 手摘防风草，用镰刀收羽衣甘蓝，给缺水幼苗浇水 |
| 续作与追加 | 继续、再种两格防风草 | 区分同一局未完成的步骤与新目标 |
| 预览与回放 | `plan`、`replay` | 查看计划，或离线回看本机运行记录 |

## 系统架构

命令行和网页共用任务分发、执行器和游戏锁。网页在提交购物任务前先试算，玩家确认后，执行器重新读取游戏状态，核对本次允许花费的金额。虚线表示网页通过回调接收执行进度。

```mermaid
flowchart TD
    C["命令行 · main.py"] --> D["agent.dispatch · 任务分发"]
    W["网页 · FastAPI 10784"] --> D
    W --> F["任务试算与预算"]
    D --> R["Runner · 组织执行"]
    R --> F
    R --> P["生成并校验计划"]
    P <-->|按需调用| L["百炼 · 千问"]
    R --> M["任务记忆 · SQLite"]
    R --> S["技能执行与核验"]
    R --> T["运行日志与回放"]
    W -.->|注册进度回调| T
    S <--> G["game · Python 客户端"]
    G <-->|本机 TCP 10783| B["定制 StardojoMod"]
    B <--> V["SMAPI · 星露谷物语"]
```

### 技术栈与项目结构

Python 代码按技术职责分包。网页由 FastAPI 和 Uvicorn 提供，前端使用原生 HTML、CSS 和 JavaScript，无需安装 Node.js。

| 入口与目录 | 职责 |
| --- | --- |
| [main.py](main.py) · [web/](web/) | 命令行与网页交互、任务确认和停止 |
| [agent/](agent/) | [任务分发](agent/dispatch.py)、[指令解析](agent/tasks/)、[资源试算](agent/preflight/)、[规划](agent/planning/)、[模型调用](agent/llm/)、[执行器](agent/runners/)、[技能](agent/skills/)和[记忆](agent/memory/) |
| [game/](game/) | 连接插件，解析农场、地图、库存和商店状态 |
| [plugin/](plugin/) | C# 插件补丁、农田与行程扩展、构建和存档准备脚本 |
| [runtime/](runtime/) | 游戏锁、事件日志、截图、回放与本机路径 |
| [tests/](tests/) | 模拟农场测试、浏览器测试和实机验收脚本 |

## 运行条件

以下步骤适用于 **macOS 的 Steam 默认安装目录**。已验证的组合是 Apple Silicon、游戏 1.6.15、SMAPI 4.5.2 和 Python 3.10.22。Windows、Linux 和自定义游戏目录尚未完成适配验证。

| 准备项 | 什么时候需要 |
| --- | --- |
| [Steam 版《星露谷物语》](https://store.steampowered.com/app/413150/Stardew_Valley/?l=schinese) | 自行购买并安装游戏本体。先启动一次，正常退出并备份存档 |
| [SMAPI 4.5.2 安装器](https://github.com/Pathoschild/SMAPI/releases/tag/4.5.2) | 按 [macOS 安装说明](https://stardewvalleywiki.com/Modding:Installing_SMAPI_on_Mac) 装到游戏目录，构建插件前完成 |
| [Git](https://git-scm.com/downloads/mac) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/) | 获取代码和安装依赖，uv 可自动准备 Python **3.10.x** |
| [.NET SDK 8](https://dotnet.microsoft.com/download/dotnet/8.0) | 新克隆需要编译插件。安装完整 SDK，插件部署后日常启动无需 SDK |
| Pixel 面板（可选） | 只在使用模拟器时需要 Android Emulator、ADB 和装有 Chrome 的 `Pixel_9_Pro_XL_API_35`。Mac 浏览器可直接使用 |
| 网络与本机端口 | 首次安装需访问 GitHub、PyPI 和 NuGet。游戏插件使用 `127.0.0.1:10783`，网页使用 `127.0.0.1:10784` |
| [阿里云百炼](https://help.aliyun.com/zh/model-studio/get-api-key) | 执行模型规划任务时需北京地域密钥和 `qwen3.7-flash` 权限。可以先不配置，完成下面的连接与试算检查 |

## 快速开始

以下步骤只安装体验 V6 所需的两个存档。已经安装过的用户可直接跳到[启动游戏](#4-启动游戏)。

### 1. 克隆并安装 Python 依赖

```bash
git clone https://github.com/ZZJ-Sasha/stardew-valley-harness.git
cd stardew-valley-harness
uv sync --frozen
uv run --frozen python main.py --help
```

看到 `doctor`、`observe`、`plan`、`agent` 等命令，说明 Python 入口可用。暂时没有安装游戏，也可以用 `uv run --frozen python -m unittest -v tests.test_preflight` 在模拟农场验证预算计算。

### 2. 编译并安装定制插件和原始样例

退出游戏，在仓库根目录编译插件并创建两个安装目录。

```bash
./plugin/build.sh
mkdir -p "$HOME/Library/Application Support/StardewHarness/Mods" "$HOME/.config/StardewValley/Saves"
```

构建脚本下载并校验指定版本的 StarDojo，应用补丁后编译。看到「重建完成，未部署」时，**还需要复制两个完整文件夹**。在 Finder 按 `Command + Shift + G`，粘贴输出中的路径打开文件夹。按 `Command + ↑` 回到上一级，复制整个文件夹到对应的父目录。

| 构建输出末尾的文件夹 | 复制到 |
| --- | --- |
| `StardojoMod` | `~/Library/Application Support/StardewHarness/Mods/` |
| `StarDojo_396780002` | `~/.config/StardewValley/Saves/` |

请保留文件夹名称，避免多套一层目录。遇到同名文件夹时先停下核对，勿覆盖。实验插件使用独立目录，普通版插件缺少本项目需要的接口。[终端复制命令与目录检查](Docs/环境安装与运行指南.md#安装插件和原始样例)

### 3. 生成 Agent V6 存档

```bash
uv run --frozen python plugin/prepare_sample.py --version 6 --output-root "$HOME/.config/StardewValley/Saves"
```

看到 `已生成独立样例` 和 `AgentV6_696780006` 即可。原始样例在游戏里叫 **Agent Farming**，生成 V6 和运行环境检查都需要它，请保留原样。V4、V5 可选。

### 4. 启动游戏

```bash
./start-game.command
```

保留这个终端。在游戏标题页选择 **LOAD → Agent V6**，等角色站在农舍门口，关闭菜单和对话框。请勿选择个人存档。

### 5. 检查连接并打开网页

在**另一个终端**进入刚才克隆的 `stardew-valley-harness` 目录。先检查游戏和农场，再启动网页。

```bash
uv run --frozen python main.py doctor
uv run --frozen python main.py agent "检查一下农场"
./start-panel.command
```

- `doctor` 应显示 `[连接] 127.0.0.1:10783 已返回观察` 和 `[就绪] Agent V6 · Farm`。初始余额 **500 G**，防风草种子 **2 颗**。只看到连接提示时，先确认已经读档。
- 想在 Pixel 上操作，可以把最后一行换成 `./start-pixel.command`。它会启动或复用本机模拟器，并在 Chrome 打开同一面板。游戏仍在 Mac 上运行。详见 [Pixel 设置与排错](Docs/Pixel控制面板.md)。
- 浏览器会打开[农场小助手](http://127.0.0.1:10784/)。在初始农场输入「帮我种五格防风草」，应看到补买 **3 颗 × 20 金**，预计花费 **60 金**，购买后余额 **440 金**。
- 点「取消」即可完成首次检查。到这里无需模型密钥，角色没有移动，也没有消费游戏金币。

### 6. 配置千问并完成第一次种植

在仓库根目录新建或编辑 `.env`，填入自己的[百炼北京地域 API Key](https://help.aliyun.com/zh/model-studio/get-api-key)。

```dotenv
ALIYUN_API_KEY=替换成你的百炼密钥
```

程序只从项目根目录的 `.env` 读密钥。请勿把密钥填入网页、提交到 Git 或分享给他人。

回到面板再次输入「帮我种五格防风草」。选择「补买并种植 5 格 · 60 金」后，角色会出门买种、返场并种完五格。清晨出发会等到 09:00 开门，通常需要约两分钟。只想用库存可选「只用已有种子，种 2 格」。

**游戏金币和模型费用分开计算。** 网页试算不调用模型，确认种植后会调用百炼，模型服务可能产生实际费用。任务执行期间不要手动控制角色。需要停止时点「停止任务」，关闭网页不会停止任务。

## 使用示例

日常使用可以双击 [start-game.command](start-game.command)，读档后双击 [Mac 网页启动器](start-panel.command) 或 [Pixel 启动器](start-pixel.command)。点击「帮我打理农场」会收获成熟作物、给缺水幼苗浇水。种植新作物需要另外下达指令。

也可以在游戏读档后使用命令行。先预览计划，这一步可能调用模型，不会操作角色。

```bash
uv run --frozen python main.py plan "帮我种五格防风草"
```

**下面的命令会实际操作角色。** V6 命令行会按缺口自动补买，不弹出网页确认。示例把支出上限设为 60 游戏金币，只用库存时请把「最多花60金」替换为「不买种子」。

```bash
uv run --frozen python main.py agent "帮我种五格防风草，最多花60金"
```

预览与执行各自规划，选地可能不同，也可能分别计费。完成后可以用 `uv run --frozen python main.py replay 运行编号` 回看本机记录。

## 当前限制

- 仅支持指定单人实验档，第一年春季第 2 天、晴天。只有 Agent V6 支持跨地图采购。
- 目前支持防风草和羽衣甘蓝、皮埃尔杂货店、实验田内的指定操作。暂不支持个人存档、其他商店、出售、自动补水或跨天。
- 要重新演示，请返回标题再读档。**不要过夜**，游戏会在过夜时保存。重新读档会开启新会话。

## 详细文档

- [环境安装与运行指南](Docs/环境安装与运行指南.md) · 从零安装、其他实验档、命令、费用与常见问题
- [项目架构与代码阅读指南](Docs/项目架构与代码阅读指南.md) · 顺着「打理农场」和「种五格防风草」追踪一次完整调用
- [农场小助手](Docs/农场小助手.md) · 网页操作、购买确认、停止与恢复

各版本的技术说明见[项目演进](#项目演进)。历史验收记录中的 `runs/` 路径属于当时的本地环境，仓库不包含这些日志、截图和存档。

## 开源项目与致谢

- [StarDojo](https://github.com/StarDojo2025/stardojo/tree/e251401cf1e84ba07cbfa08283a7aba52290e578) 提供了游戏插件源码和官方农场样例。本项目基于固定版本 `e251401` 应用[补丁](plugin/water-one.patch)，增加[农田生产](plugin/Production.cs)与[跨地图行程](plugin/Journey.cs)。上游代码沿用 [StarDojo 的 MIT 许可证](plugin/StarDojo-LICENSE)。
- [SMAPI](https://github.com/Pathoschild/SMAPI) 在游戏内加载插件，提供游戏状态与事件接口。
- [Voyager](https://github.com/MineDojo/Voyager) 是早期讨论技能复用、任务规划和执行反馈时的参考阅读。项目运行无需安装 Voyager 或 StarDojo 的完整评测框架。

本仓库自行实现了 Python 游戏客户端、Agent 调度与规划、执行验证、任务记忆和网页控制面板。
