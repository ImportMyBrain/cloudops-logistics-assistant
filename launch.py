"""本机启动入口，重复双击时复用已有服务。"""

import sys
import threading
import time
import webbrowser
from urllib.request import build_opener, ProxyHandler

URL = "http://127.0.0.1:8765/"


def ready():
    try:
        with build_opener(ProxyHandler({})).open(URL, timeout=0.5) as r:
            return b"CloudOps" in r.read(1024)
    except OSError:
        return False


def open_browser():
    for _ in range(60):
        if ready():
            webbrowser.open(URL)
            return
        time.sleep(0.25)
    print("浏览器未自动打开，请手动访问", URL)


if __name__ == "__main__":
    show = "--no-browser" not in sys.argv
    if ready():
        if show:
            webbrowser.open(URL)
        print("CloudOps 已在运行", URL)
    else:
        import uvicorn
        from app import app

        if show:
            threading.Thread(target=open_browser, daemon=True).start()
        print("CloudOps 运行期间请保留本窗口，按 Ctrl+C 退出。", URL)
        uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False)
