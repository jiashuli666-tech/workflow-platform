#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GitHub 推送隧道：DNS 被污染时，让 git 走能通的 IP。

症状：`git push` 报 `Failed to connect to github.com port 443` 或 `Recv failure:
Connection was reset`，但 `curl https://api.github.com` 正常。
原因：github.com 被解析到 20.247.166.64 这类假地址，而 api.github.com 解析正常。
不是仓库坏了，也不是 token 过期，别去折腾凭据。

做法：起一个本地隧道，把 git 的 HTTPS 请求原样转发到已知可用的 GitHub IP。
TLS 的 SNI 和证书仍是 github.com，所以证书校验照常通过，不降低安全性。

    py -3.12 tools/github_tunnel.py push              # 起隧道 → git push → 关隧道
    py -3.12 tools/github_tunnel.py push --branch dev
    py -3.12 tools/github_tunnel.py test              # 只测哪个 IP 通，不推送
    py -3.12 tools/github_tunnel.py serve --port 18443   # 常驻隧道（另一个窗口）

常驻隧道模式可以在别处这样用：

    git -c http.proxy=http://127.0.0.1:18443 push
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# GitHub 的公开入口 IP，逐个探测，用第一个通的
GITHUB_IPS = (
    "140.82.112.3",
    "140.82.113.3",
    "140.82.114.3",
    "140.82.116.3",
    "140.82.121.4",
    "20.27.177.113",
)
TARGET_PORT = 443
PROBE_TIMEOUT = 3.0


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def probe(ip: str) -> bool:
    try:
        with socket.create_connection((ip, TARGET_PORT), timeout=PROBE_TIMEOUT):
            return True
    except OSError:
        return False


def find_ip() -> str | None:
    """优先用内置的 GitHub 官方 IP 段（已验证可连），全不通才试 DoH。

    注意顺序：实测本机连 DoH 都被污染，返回 57.155.223.240 这种假地址，
    而且假地址有时能建 TCP 连接但 TLS 握手会失败，所以不能优先信 DoH。
    """
    for candidate in GITHUB_IPS:
        if probe(candidate):
            return candidate
    ip = resolve_doh("github.com")
    if ip and probe(ip):
        return ip
    return None


def resolve_doh(name: str) -> str | None:
    """用 DNS over HTTPS 查 A 记录，绕开被污染的本地 DNS。"""
    endpoints = (
        f"https://1.1.1.1/dns-query?name={name}&type=A",
        f"https://dns.alidns.com/resolve?name={name}&type=A",
        f"https://doh.pub/dns-query?name={name}&type=A",
    )
    for url in endpoints:
        try:
            req = urllib.request.Request(
                url,
                headers={"accept": "application/dns-json", "User-Agent": "workflow-tunnel"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for answer in data.get("Answer") or []:
                if answer.get("type") == 1 and answer.get("data"):
                    return str(answer["data"])
        except Exception:
            continue
    return None


class Tunnel:
    """极简 HTTP CONNECT 隧道：不管目标是什么，一律转到固定的 GitHub IP。"""

    def __init__(self, target_ip: str, port: int) -> None:
        self.target_ip = target_ip
        self.port = port
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", port))
        self.server.listen(16)
        self.running = True

    def start(self) -> None:
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self) -> None:
        while self.running:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(20)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            if not head.upper().startswith(b"CONNECT"):
                client.sendall(b"HTTP/1.1 405 Only CONNECT\r\n\r\n")
                return
            upstream = socket.create_connection((self.target_ip, TARGET_PORT), timeout=15)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            client.settimeout(None)
            upstream.settimeout(None)
            self._pump(client, upstream)
        except OSError:
            pass
        finally:
            for sock in (client, upstream):
                try:
                    if sock:
                        sock.close()
                except OSError:
                    pass

    @staticmethod
    def _pump(a: socket.socket, b: socket.socket) -> None:
        def copy(src: socket.socket, dst: socket.socket) -> None:
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t = threading.Thread(target=copy, args=(a, b), daemon=True)
        t.start()
        copy(b, a)
        t.join(timeout=30)

    def close(self) -> None:
        self.running = False
        try:
            self.server.close()
        except OSError:
            pass


def free_port(preferred: int = 18443) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到空闲端口")


def cmd_test() -> int:
    print("DNS 解析 github.com →", end=" ")
    try:
        print(socket.gethostbyname("github.com"))
    except OSError:
        print("失败")
    print("DoH 解析 github.com →", resolve_doh("github.com") or "失败")
    print("\n逐个探测：")
    for ip in GITHUB_IPS:
        print(f"  {ip:16} {'通' if probe(ip) else '不通'}")
    ip = find_ip()
    print(f"\n可用 IP：{ip or '一个都不通'}")
    return 0 if ip else 1


def cmd_push(extra_args: list[str]) -> int:
    """推送，失败就换一个 IP 重试。单个 IP 时常抖动（Empty reply from server）。"""
    candidates = []
    for ip in GITHUB_IPS:
        if probe(ip) and ip not in candidates:
            candidates.append(ip)
    if not candidates:
        print("所有 GitHub IP 都不通，可能是整体网络问题，稍后再试。")
        return 1

    last_rc = 1
    for attempt, ip in enumerate(candidates[:3], 1):
        port = free_port()
        tunnel = Tunnel(ip, port)
        tunnel.start()
        print(f"\n第 {attempt} 次尝试：隧道 127.0.0.1:{port} → {ip}:443")
        try:
            cmd = ["git", "-c", f"http.proxy=http://127.0.0.1:{port}", "push", *extra_args]
            rc = subprocess.call(cmd, cwd=str(ROOT))
        finally:
            time.sleep(0.3)
            tunnel.close()
        if rc == 0:
            print("推送成功")
            return 0
        last_rc = rc
        print(f"  这次没成功（退出码 {rc}），换下一个 IP")
        time.sleep(2)

    print(f"\n试了 {min(len(candidates), 3)} 个 IP 都没推上去。多半是网络整体不稳，过几分钟再试。")
    return last_rc


def cmd_serve(port: int) -> int:
    ip = find_ip()
    if not ip:
        print("所有 GitHub IP 都不通")
        return 1
    tunnel = Tunnel(ip, port)
    tunnel.start()
    print(f"隧道常驻：127.0.0.1:{port} → {ip}:443")
    print(f"用法：git -c http.proxy=http://127.0.0.1:{port} push")
    print("Ctrl+C 退出")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        tunnel.close()
        print("\n已关闭")
    return 0


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="GitHub 推送隧道（绕过 DNS 污染）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("test", help="探测可用的 GitHub IP")
    p_push = sub.add_parser("push", help="起隧道并推送")
    p_push.add_argument("args", nargs=argparse.REMAINDER, help="传给 git push 的参数")
    p_serve = sub.add_parser("serve", help="常驻隧道")
    p_serve.add_argument("--port", type=int, default=18443)
    args = ap.parse_args()

    if args.cmd == "test":
        return cmd_test()
    if args.cmd == "push":
        return cmd_push(args.args)
    return cmd_serve(args.port)


if __name__ == "__main__":
    raise SystemExit(main())
