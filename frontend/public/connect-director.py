"""Pair your own Chaishu Workbench over SSH. Requires Python 3 and OpenSSH."""

import json
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, urlsplit


class Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        values = dict(parse_qsl(target.query))
        if target.path != "/auth/callback" or values.get("state") != self.server.state:
            self.send_error(404)
            return
        self.server.result = values
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("已收到回调。请回到终端查看授权结果。".encode())


def main():
    host = sys.argv[1] if len(sys.argv) == 2 else input("VPS SSH 地址 (user@host): ").strip()
    if not re.fullmatch(r"[\w.][\w.@-]*", host):
        sys.exit("请输入有效的 SSH 地址")
    ssh = shutil.which("ssh")
    if ssh is None:
        sys.exit("未找到 OpenSSH 客户端")
    remote = "cd /root/ArcReel && .venv/bin/python -m server.services.director_grant"
    with (
        HTTPServer(("127.0.0.1", 0), Callback) as listener,
        subprocess.Popen([ssh, "-T", host, remote], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc,
    ):
        try:
            print(listener.server_port, file=proc.stdin, flush=True)
            url = proc.stdout.readline().strip()
            if not url.startswith("https://auth.openai.com/api/accounts/authorize?"):
                sys.exit("无法启动 VPS 授权，请确认 SSH 登录用户能访问工作台目录。")
            listener.state = dict(parse_qsl(urlsplit(url).query))["state"]
            listener.result = None
            if not webbrowser.open(url):
                print("请在本机浏览器打开", url)
            end = time.monotonic() + 600
            while listener.result is None and time.monotonic() < end:
                listener.timeout = max(0.1, end - time.monotonic())
                listener.handle_request()
            if listener.result is None:
                sys.exit("授权已超时")
            print(json.dumps(listener.result), file=proc.stdin, flush=True)
            if proc.wait(timeout=60):
                sys.exit("工作台未获得授权")
            print("授权成功。返回拆书工作台，刷新导演助手。")
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    main()
