"""通过 ADB 把本机面板接到指定的 Android 模拟器。"""

import fcntl
import os
import shutil
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from runtime.paths import RUNS
from web.app import HOST

AVD = "Pixel_9_Pro_XL_API_35"
PORT = int(HOST.rsplit(":", 1)[1])
CHROME = "com.android.chrome"


class LaunchError(RuntimeError):
    """启动失败时在终端显示可操作的原因。"""


def tool(name: str, folder: str) -> str:
    installed = shutil.which(name)
    if installed:
        return installed
    for root in (os.getenv("ANDROID_HOME"), os.getenv("ANDROID_SDK_ROOT"),
                 Path.home() / "Library/Android/sdk"):
        if root:
            path = Path(root) / folder / name
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    raise LaunchError(f"找不到 {name}，请在 Android Studio 的 SDK Manager 中安装 {folder}。")


def run(*args: str, timeout=10) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise LaunchError(f"{Path(args[0]).name} 等待超时。") from None
    output = result.stdout.strip()
    if result.returncode or output.startswith(("KO:", "Error:")) or "Error:" in result.stderr:
        raise LaunchError(result.stderr.strip() or output or "Android 工具执行失败。")
    return output


def find_pixel(adb: str) -> str | None:
    for line in run(adb, "devices").splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[0].startswith("emulator-") or parts[1] != "device":
            continue
        serial = parts[0]
        try:
            name = run(adb, "-s", serial, "emu", "avd", "name", timeout=4)
        except LaunchError:
            continue  # 另一个模拟器可能正在关闭。
        if name.splitlines()[:1] == [AVD]:
            return serial
    return None


def ready_pixel(adb: str) -> str:
    serial = find_pixel(adb)
    process = None
    if not serial:
        emulator = tool("emulator", "emulator")
        if AVD not in run(emulator, "-list-avds").splitlines():
            raise LaunchError(f"请先在 Android Studio 的 Device Manager 创建 {AVD}。")
        print("正在启动 Pixel 9 Pro XL，请等待安卓系统就绪…", flush=True)
        process = subprocess.Popen([emulator, "-avd", AVD], start_new_session=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        serial = serial or find_pixel(adb)
        if serial:
            try:
                if run(adb, "-s", serial, "shell", "getprop", "sys.boot_completed") == "1":
                    return serial
            except LaunchError:
                serial = None
        if not serial and process and process.poll() is not None:
            raise LaunchError("模拟器启动失败。请在 Device Manager 检查 Pixel 是否可正常启动。")
        time.sleep(1)
    raise LaunchError("等待 Pixel 开机超时，请检查模拟器后重试。")


def forward_target(device, remote):
    for line in run(*device, "reverse", "--list").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[-2] == remote:
            return fields[-1]
    return None


def connect(adb: str, serial: str, port: int):
    device = (adb, "-s", serial)
    remote, local = f"tcp:{PORT}", f"tcp:{port}"
    if "package:" not in run(*device, "shell", "pm", "path", CHROME):
        raise LaunchError("请在 Pixel 模拟器里安装或启用 Chrome。")
    existing = forward_target(device, remote)
    if existing and existing != local:
        raise LaunchError(f"Pixel（{serial}）的 {remote} 已转发到 {existing}，请先检查原转发。")
    if not existing:
        run(*device, "reverse", "--no-rebind", remote, local)
    try:
        run(*device, "shell", "input", "keyevent", "KEYCODE_WAKEUP")
        output = run(*device, "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                     "-d", "http://" + HOST + "/", "-p", CHROME,
                     "--es", "com.android.browser.application_id", "local.farm.panel", timeout=30)
        if "Error:" in output or "Status: ok" not in output.splitlines():
            raise LaunchError("Chrome 启动失败，请检查 Pixel 屏幕。")
    except (LaunchError, OSError):
        if not existing:
            with suppress(LaunchError, OSError):
                if forward_target(device, remote) == local:
                    run(*device, "reverse", "--remove", remote)
        raise
    print(f"已在 Pixel（{serial}）请求打开农场小助手。首次使用请按提示完成 Chrome 设置。", flush=True)


def open_pixel(port: int = PORT):
    # 重复双击时只允许一次冷启动，不占用控制游戏的锁。
    RUNS.mkdir(exist_ok=True)
    with (RUNS / ".pixel-launch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Pixel 正在启动中，请稍候。")
            return
        adb = tool("adb", "platform-tools")
        connect(adb, ready_pixel(adb), port)
