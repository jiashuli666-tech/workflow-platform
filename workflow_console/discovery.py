#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""局域网自动发现：让同网的客户端不用手填 IP 就能找到这台工作台。

为什么需要它
------------
设备客户端原来要人工输入「http://192.168.11.19:8898」。团队里每台新机器
都得问一次 IP，而且老板换了网段（192.168.1.x → 192.168.11.x）全部失效。
这个模块让服务端自己应答探测，客户端广播一次就知道该连哪里。

协议（故意做到极简，用 nc 都能手测）
------------------------------------
    客户端 → 广播  :  b"WORKFLOW_DISCOVER_V1"
    服务端 → 单播回:  {"app":"workflow","name":"...","host":"192.168.11.19",
                       "port":8898,"version":"main@abc1234"}

UDP 用 8898（和 HTTP 同号，不同协议不冲突），客户端不用记第二个端口号。

安全
----
- 只回固定字段，不回任何业务数据（项目、账号、路径一概没有）
- 只回私有网段来源，公网地址来问不回
- 可以用 config.json 里的 "discovery": {"enabled": false} 整体关掉
"""
from __future__ import annotations

import ipaddress
import json
import platform
import socket
import threading

MAGIC = b"WORKFLOW_DISCOVER_V1"
DEFAULT_PORT = 8898


def is_private(addr: str) -> bool:
    """来源是不是内网地址。公网来问不回，避免在公网上暴露内网拓扑。"""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


class DiscoveryResponder(threading.Thread):
    """后台线程：收到探测包就回一条「我在这里」。"""

    def __init__(
        self,
        http_port: int,
        lan_ip: str,
        name: str = "",
        host: str = "0.0.0.0",
        version: str = "",
        on_log=None,
    ) -> None:
        super().__init__(daemon=True, name="workflow-discovery")
        self.http_port = int(http_port)
        self.lan_ip = lan_ip
        self.name = name or platform.node() or "workflow"
        self.bind_host = host
        self.version = version
        self._on_log = on_log
        self._stop = threading.Event()
        self._sock: socket.socket | None = None

    def payload(self, reply_ip: str) -> dict:
        # 回给谁就连谁：如果请求来自本机，给 127.0.0.1，别给局域网 IP，
        # 否则本机客户端会绕一圈从 LAN 地址连回来（部分防火墙会拦）。
        host = "127.0.0.1" if reply_ip in {"127.0.0.1", "::1"} else (self.lan_ip or reply_ip)
        return {
            "app": "workflow",
            "name": self.name,
            "host": host,
            "port": self.http_port,
            "version": self.version,
            "proto": 1,
        }

    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.bind_host, self.http_port))
        except OSError as exc:
            # 端口被占、权限不足都不该拖垮服务，发现功能降级就好
            if self._on_log:
                self._on_log(f"discovery 未启动（UDP {self.http_port}）：{exc}")
            sock.close()
            return

        self._sock = sock
        sock.settimeout(1.0)
        if self._on_log:
            self._on_log(f"discovery 已启动 UDP {self.bind_host}:{self.http_port}")

        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.strip() != MAGIC:
                continue
            if not is_private(addr[0]):
                continue
            try:
                sock.sendto(
                    json.dumps(self.payload(addr[0]), ensure_ascii=False).encode("utf-8"),
                    addr,
                )
            except OSError:
                continue

        sock.close()

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
