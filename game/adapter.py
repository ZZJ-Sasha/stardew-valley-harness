"""StarDojo 本机 TCP 客户端。每个动作只发送一次，动作结果由调用者回读。"""

import json
import socket
import time

from game.constants import OBSTACLES, PRODUCE


class AdapterError(Exception):
    """无法与插件通信，或响应不符合协议。"""


class RequestTimeout(AdapterError):
    """请求超时。插件仍可能已经执行了该动作。"""


_EOF = b"<EOF>"
_MAX_FRAME = 64 * 1024 * 1024  # 包括 Base64 RGBA 截图和结束标记

# 对外只暴露相邻地图名，不能把未经核验的坐标或任意插件指令发给游戏。
TRAVEL_EXITS = {
    "Farm": ("BusStop",),
    "BusStop": ("Farm", "Town"),
    "Town": ("BusStop", "SeedShop"),
    "SeedShop": ("Town",),
}


def _check_int(name: str, value: int, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} 必须是 {minimum} 到 {maximum} 之间的整数")


def _check_tile(x: int, y: int) -> None:
    _check_int("地块 Y", y, 18, 19)
    _check_int("地块 X", x, 59, 67 if y == 18 else 65)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


class StarDojoAdapter:
    def __init__(self, port: int = 10783):
        _check_int("端口", port, 1, 65535)
        self.port = port

    def _request(self, command: str, timeout: float = 5.0) -> bytearray:
        deadline = time.monotonic() + timeout
        operation = command.partition("%")[0]
        frame = bytearray()
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as conn:
                conn.settimeout(_remaining(deadline))
                conn.sendall(command.encode("ascii"))
                while len(frame) < _MAX_FRAME:
                    conn.settimeout(_remaining(deadline))
                    chunk = conn.recv(min(65536, _MAX_FRAME - len(frame)))
                    if not chunk:
                        raise AdapterError(f"{operation} 连接提前关闭，未收到完整 <EOF>")
                    frame.extend(chunk)
                    if frame.endswith(_EOF):
                        del frame[-len(_EOF):]
                        if frame == b"blocked":
                            raise AdapterError(f"插件拒绝 {operation}，请检查读档、菜单、站位、目标和工具。")
                        return frame
                raise AdapterError(f"{operation} 响应超过大小限制")
        except TimeoutError as exc:
            raise RequestTimeout(f"{operation} 请求超时，执行结果待核实") from exc
        except OSError as exc:
            raise AdapterError(f"与 127.0.0.1:{self.port} 通信失败 ({operation})：{exc}") from exc

    def observe(self) -> dict:
        raw = self._request("observe_v2%3", timeout=15.0)
        try:
            observation = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise AdapterError("observe_v2 未返回有效 JSON") from exc
        if not isinstance(observation, dict):
            raise AdapterError("observe_v2 未返回 JSON 对象")
        return observation

    def move(self, x: int, y: int) -> bool:
        """按绝对格坐标寻路。True 仍需对照实际位置确认。"""
        _check_int("X 坐标", x, 0, 2**31 - 1)
        _check_int("Y 坐标", y, 0, 2**31 - 1)
        result = self._request(f"move%{x}%{y}", timeout=30.0).lower()
        if result not in (b"true", b"false"):
            raise AdapterError("move 未返回布尔值")
        return result == b"true"

    def _ack(self, command: str) -> None:
        if self._request(command) != b"Message received":
            raise AdapterError(f"{command.partition('%')[0]} 回执异常")

    def choose_item(self, index: int) -> None:
        _check_int("背包下标", index, 0, 35)
        self._ack(f"choose_item%{index}")

    def turn(self, direction: int) -> None:
        _check_int("朝向", direction, 0, 3)
        self._ack(f"turn%{direction}")

    def use(self) -> None:
        self._ack("use")

    def travel(self, origin: str, destination: str) -> None:
        if not isinstance(origin, str) or destination not in TRAVEL_EXITS.get(origin, ()):
            raise AdapterError("只能在实验路线的相邻地图间移动。")
        self._ack(f"travel%{origin}%{destination}")

    def wait_open(self) -> None:
        self._ack("wait_open")

    def shop_open(self) -> None:
        self._ack("shop_open")

    def buy_seed(self, seed: str, price: int) -> None:
        if not isinstance(seed, str) or seed not in PRODUCE:
            raise AdapterError("商店只允许购买实验种子。")
        _check_int("批准单价", price, 1, 2**31 - 1)
        self._ack(f"buy_seed%{seed}%{price}")

    def shop_close(self) -> None:
        self._ack("shop_close")

    def clear_tile(self, x: int, y: int, obstacle_id: str) -> None:
        _check_tile(x, y)
        if not isinstance(obstacle_id, str) or not any(obstacle_id in ids for ids in OBSTACLES.values()):
            raise AdapterError("目标障碍物不属于实验样例。")
        self._ack(f"clear_tile%{x}%{y}%{obstacle_id}")

    def till_soil(self, x: int, y: int) -> None:
        _check_tile(x, y)
        self._ack(f"till_soil%{x}%{y}")

    def plant_seed(self, x: int, y: int, seed: str) -> None:
        _check_tile(x, y)
        if not isinstance(seed, str) or seed not in PRODUCE:
            raise AdapterError("不支持该种子。")
        self._ack(f"plant_seed%{x}%{y}%{seed}")

    def water_crop(self, x: int, y: int, seed: str, *, v5: bool = False) -> None:
        self._crop_command("water_crop", x, y, seed, v5)

    def harvest_crop(self, x: int, y: int, seed: str, *, v5: bool = False) -> None:
        self._crop_command("harvest_crop", x, y, seed, v5)

    def harvest_with_scythe(self, x: int, y: int, seed: str, *, v5: bool = False) -> None:
        self._crop_command("harvest_with_scythe", x, y, seed, v5)

    def _crop_command(self, name: str, x: int, y: int, seed: str, v5: bool) -> None:
        # 命令名由本地技能选择，地块、种子、采收方式在发包前先校验一次。
        allowed = {"water_crop": ("472", "477"), "harvest_crop": ("472",),
                   "harvest_with_scythe": ("477",)}
        _check_tile(x, y)
        original = "477" if (x, y) == (59, 18) else "472"
        if seed not in allowed.get(name, ()) or (v5 is not True and seed != original):
            raise AdapterError("目标作物与原始实验田不一致。")
        self._ack(f"{name}%{x}%{y}%{seed}")
