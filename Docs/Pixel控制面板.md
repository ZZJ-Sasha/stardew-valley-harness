# 用 Pixel 控制农场

在 Mac 上开游戏，把 Pixel 9 Pro XL 模拟器放在游戏窗口旁边。在 Pixel 里点任务，在 Mac 上看角色行动。手机端只需 Chrome，游戏、模型和运行记录都在 Mac 上。

## 日常使用

1. 双击 [start-game.command](../start-game.command)，选择 **Agent V6** 实验档。在农场站定，关闭游戏菜单。
2. 双击 [start-pixel.command](../start-pixel.command)。首次开机可能需要几分钟。若 Chrome 显示欢迎页，完成设置后再打开面板即可。无需登录账号。
3. 在 Pixel 上确认左上角是「农场小助手」，右上角是「已连接」。点「帮我打理农场」会开始收获和浇水。点「种植」可先看数量和预算。更多操作见[农场小助手](农场小助手.md)。

保留启动面板服务的终端窗口。游戏保持窗口模式，执行任务期间请勿操作角色或打开菜单。网页购买都要玩家确认，部分任务会调用已配置的模型。

- 手机切到后台、关闭标签页或退出模拟器，Mac 上已经提交的任务仍可能继续。需要停下时请点「停止任务」，等待当前动作核实。
- 模拟器重启或 ADB 连接丢失时，重新双击 Pixel 启动器。它会复用正常运行的面板服务和指定机型。断线恢复后会读取最新进度，未确认的报价要重新核对。
- 想在 Mac 浏览器操作，可以随时双击 [start-panel.command](../start-panel.command)。两个入口共用一套任务，同一时间只安排一个任务。
- 结束使用时，先确认任务结束，再在服务终端按 Control+C。退出游戏前注意实验档的游戏时间，避免过夜保存。

## 环境与排查

面板沿用[项目运行环境](环境安装与运行指南.md)。Android Studio 的 SDK Manager 需安装 Android Emulator 和 Platform-Tools。在 Device Manager 中准备名为 `Pixel_9_Pro_XL_API_35` 的模拟器，选择带 Chrome 的 Google Play 镜像。启动器按 PATH、ANDROID_HOME、ANDROID_SDK_ROOT 和 Mac 默认 SDK 目录查找工具。

在项目根目录运行以下命令等同于双击 Pixel 启动器。

```bash
uv run --frozen python -m web --pixel
```

| 遇到的情况 | 处理办法 |
| --- | --- |
| Pixel 未启动或启动超时 | 在 Device Manager 检查机型名称、能否正常开机。启动后重新双击。 |
| Chrome 已打开但显示错误 | 检查面板终端是否还在运行。地址须为 `http://127.0.0.1:10784/`，保留完整 IP 和端口。 |
| Chrome 能打开面板但显示待连接 | 检查 Mac 上的实验插件、实验存档和菜单状态。 |
| 找不到中文键盘 | 可以直接点各项任务或点「试试」填入中文示例。手动输入中文需要在模拟器输入法里启用中文。 |
| 提示已有其他端口转发 | 先核对下面的设备名和转发目标。启动器会保留已有的其他映射。 |

## 开发时使用模拟农场

在独立工作树中只启动模拟服务。它使用临时目录、模拟 V6 农场和模拟模型，重启后恢复初始状态。不同工作树的游戏锁各自独立，真实游戏只由主工作区控制。

在第一个终端启动服务，看到本机 10785 就绪后保持运行。

```bash
uv run --frozen python -m tests.pixel_farm
```

在第二个终端的同一目录运行以下命令，打开 Pixel。确认标题为「模拟农场」后再操作。种 5 格防风草需要补买 3 颗，等待开门时可测试刷新、停止和继续。默认模拟等待约 20 秒，可以用 `--wait-seconds 30` 调整。

```bash
uv run --frozen python -c 'from web.pixel import open_pixel; open_pixel(10785)'
```

Pixel 的浏览器始终使用 10784。模拟时 ADB 将它转到 Mac 的 10785，日常使用则转到 Mac 的 10784。模拟页的请求单独走 `/mock/api/`，避免转发切换时旧页面误调度。两个服务都只监听本机，均不转发游戏插件的 10783。只在自己信任的模拟器中使用。

**切换环境前**，先结束本次任务，关闭旧面板标签页。核实目标模拟器及其转发，以下序列号需要按实际输出替换。

```bash
adb devices -l
adb -s emulator-5554 emu avd name
adb -s emulator-5554 reverse --list
```

确认机型正确，且 `tcp:10784` 的目标确实是本次要结束的服务后，只移除该映射。

```bash
adb -s emulator-5554 reverse --remove tcp:10784
```

关闭模拟服务后，在主工作区双击 Pixel 启动器即可连接真实面板。开发验收不需要复制主工作区的密钥、数据库或存档。
