#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""探测局域网里有哪些工作台在跑。

用法：

    py -3.12 tools/discover.py                    # 广播一次，1.5 秒内收集应答
    py -3.12 tools/discover.py --timeout 3        # 等久一点
    py -3.12 tools/discover.py --host 192.168.11.19   # 只问指定的机器

输出示例：

    找到 1 台工作台
      - 192.168.11.19:8898   DESKTOP-ABC  main@ae4ec65

这是客户端「自动识别主机」的最小实现：拿到 host/port 就能拼出
http://host:port/ 去连。设备客户端和桌面壳都可以直接用这套逻辑。
"""
from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "workflow_console"))
from discovery import DEFAULT_PORT, MAGIC  # noqa: E402


def local_ip() -> str:
    """本机在局域网里的地址。连一个外部地址但不真的发包。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


def broadcast_targets() -> list[str]:
    """广播地址：全局广播 + 本网段广播。

    有些网络设备会丢掉 255.255.255.255，补一个 <网段>.255 更可靠；
    两个都发，去重由 echo 回来的结果自己做。
    """
    targets = ["255.255.255.255"]
    ip = local_ip()
    if ip.count(".") == 3:
        targets.append(".".join(ip.split(".")[:3]) + ".255")
    return targets


def probe(targets: list[str], port: int, timeout: float) -> list[dict]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", 0))
    sock.settimeout(0.3)

    for target in targets:
        try:
            sock.sendto(MAGIC, (target, port))
        except OSError as exc:
            print(f"  发往 {target} 失败：{exc}", file=sys.stderr)

    found: dict[str, dict] = {}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            data, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            item = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if item.get("app") != "workflow":
            continue
        # 同一台机器可能从两个广播地址各回一次，按 host:port 去重
        key = f"{item.get('host')}:{item.get('port')}"
        item["_reply_from"] = addr[0]
        found[key] = item
    sock.close()
    return list(found.values())


def main(argv: list[str]) -> int:
    port = DEFAULT_PORT
    timeout = 1.5
    only_host = ""

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--host" and i + 1 < len(argv):
            only_host = argv[i + 1]
            i += 2
            continue
        if arg == "--timeout" and i + 1 < len(argv):
            timeout = float(argv[i + 1])
            i += 2
            continue
        if arg.isdigit():
            port = int(arg)
        i += 1

    targets = [only_host] if only_host else broadcast_targets()
    print(f"探测 UDP {port}，目标：{', '.join(targets)}")
    items = probe(targets, port, timeout)

    if not items:
        print("没找到工作台。检查：服务是否在跑、两台机器是否在同一网段、防火墙是否拦了 UDP")
        return 1

    print(f"找到 {len(items)} 台工作台")
    for item in items:
        print(
            f"  - http://{item.get('host')}:{item.get('port')}/"
            f"  {item.get('name', '?')}  {item.get('version', '')}"
        )
    print("\n拿到 host:port 就能拼出地址去连，客户端不需要再手填 IP。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
