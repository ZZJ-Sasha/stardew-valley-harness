"""启动本机面板。重复双击只重新打开已经就绪的页面。"""

import socket
import threading
import webbrowser
from http.client import HTTPConnection
from time import sleep

import uvicorn

from web.app import HOST, create_app


def open_panel():
    for _ in range(30):
        connection = HTTPConnection(HOST, timeout=1)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            if response.status == 200 and "农场小助手".encode() in response.read(8192):
                webbrowser.open("http://" + HOST + "/")
                return
            break
        except OSError:
            sleep(.1)
        finally:
            connection.close()
    print("无法打开农场小助手，请检查本机 10784 端口。")


def main():
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind(("127.0.0.1", 10784))
        except OSError:
            open_panel()
            return
        thread = threading.Thread(target=open_panel)
        thread.start()
        config = uvicorn.Config(create_app(), host="127.0.0.1", port=10784, access_log=False)
        uvicorn.Server(config).run(sockets=[server])


if __name__ == "__main__":
    main()
