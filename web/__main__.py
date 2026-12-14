"""启动本机面板。重复双击只重新打开已经就绪的页面。"""

import argparse
import errno
import socket
import threading
import webbrowser
from http.client import HTTPConnection, HTTPException
from time import sleep

import uvicorn

from web.app import HOST, create_app
from web.pixel import PORT, LaunchError, open_pixel


def wait_for_panel():
    for _ in range(30):
        connection = HTTPConnection(HOST, timeout=1)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            return response.status == 200 and "<title>农场小助手</title>".encode() in response.read(8192)
        except (OSError, HTTPException):
            sleep(.1)
        finally:
            connection.close()
    return False


def open_panel(pixel=False):
    if not wait_for_panel():
        print(f"无法打开农场小助手，请检查本机 {PORT} 端口。", flush=True)
        return False
    if not pixel:
        webbrowser.open("http://" + HOST + "/")
        return True
    try:
        open_pixel()
    except (LaunchError, OSError) as exc:
        print(f"未能打开 Pixel 面板。{exc} 修复后请重新双击启动器。", flush=True)
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pixel", action="store_true", help="在本机 Pixel 9 Pro XL 模拟器的 Chrome 中打开面板")
    args = parser.parse_args()
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind(("127.0.0.1", PORT))
            server.listen()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            return 0 if open_panel(args.pixel) else 1
        config = uvicorn.Config(create_app(), host="127.0.0.1", port=PORT, access_log=False)
        threading.Thread(target=open_panel, args=(args.pixel,), daemon=True).start()
        uvicorn.Server(config).run(sockets=[server])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
