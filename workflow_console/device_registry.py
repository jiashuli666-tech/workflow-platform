# -*- coding: utf-8 -*-
"""Registry for device agents connected to the workflow console."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from pathlib import Path

import config
import device_scan


DATA_DIR = Path(__file__).resolve().parent / "data"
DEVICES_FILE = DATA_DIR / "devices.json"
TOKEN_FILE = DATA_DIR / "device_agent_token.txt"
MAX_AGE_SECONDS = 15 * 60


def agent_token() -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if TOKEN_FILE.is_file():
        value = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(value, encoding="utf-8")
    return value


def require_token() -> bool:
    """设备接口是否需要令牌。

    默认**不需要** —— 开箱即用，把工作台发给别人时不用先要一个令牌
    才能下载客户端、注册设备。这是老板 2026-11-27 定的。

    想锁住就在 config.json 顶层加一行 "device_require_token": true，
    适合把服务暴露到局域网/公网、又不想让人随便往设备列表里塞条目时用。
    """
    try:
        return bool(config.CONFIG.get("device_require_token"))
    except Exception:
        return False


def check_token(value: str) -> bool:
    if not require_token():
        return True
    return bool(value) and secrets.compare_digest(value, agent_token())


def _load() -> dict:
    if not DEVICES_FILE.is_file():
        return {"version": 1, "devices": {}}
    try:
        data = json.loads(DEVICES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"version": 1, "devices": {}}
    except Exception:
        return {"version": 1, "devices": {}}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DEVICES_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def register(payload: dict, remote_ip: str = "") -> dict:
    device = payload.get("device") or {}
    hostname = str(device.get("hostname") or "").strip()
    username = str(device.get("username") or "").strip()
    local_ip = str(device.get("local_ip") or remote_ip or "").strip()
    if not hostname:
        return {"ok": False, "error": "缺少设备主机名"}
    identity = f"{hostname}|{username}|{local_ip}"
    device_id = str(payload.get("device_id") or hashlib.sha1(
        identity.encode("utf-8")
    ).hexdigest()[:16])
    data = _load()
    devices = data.setdefault("devices", {})
    devices[device_id] = {
        "device_id": device_id,
        "device": device,
        "software": payload.get("software") or [],
        "services": payload.get("services") or [],
        "agent_version": str(payload.get("agent_version") or "1.0"),
        "remote_ip": remote_ip,
        "last_seen": time.time(),
        "last_seen_text": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    now = time.time()
    devices = {
        key: value
        for key, value in devices.items()
        if now - float(value.get("last_seen") or 0) < 30 * 24 * 3600
    }
    data["devices"] = dict(
        sorted(
            devices.items(),
            key=lambda item: float(item[1].get("last_seen") or 0),
            reverse=True,
        )[:80]
    )
    _save(data)
    return {"ok": True, "device_id": device_id}


def _find_for_client(remote_ip: str) -> dict | None:
    now = time.time()
    candidates = []
    for item in (_load().get("devices") or {}).values():
        age = now - float(item.get("last_seen") or 0)
        if age > MAX_AGE_SECONDS:
            continue
        device = item.get("device") or {}
        if (
            str(device.get("local_ip") or "") == remote_ip
            or str(item.get("remote_ip") or "") == remote_ip
        ):
            candidates.append(item)
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: float(item.get("last_seen") or 0),
        reverse=True,
    )
    return candidates[0]


def list_devices() -> list[dict]:
    items = list((_load().get("devices") or {}).values())
    items.sort(
        key=lambda item: float(item.get("last_seen") or 0),
        reverse=True,
    )
    return items


def scan_for_client(remote_ip: str, force: bool = False) -> dict:
    server = device_scan.scan(force=force)
    local_ip = str((server.get("device") or {}).get("local_ip") or "")
    if remote_ip in {"127.0.0.1", "::1", "", local_ip}:
        server["source"] = "server"
        server["client_ip"] = remote_ip
        return server
    agent = _find_for_client(remote_ip)
    if agent:
        return {
            "ok": True,
            "source": "agent",
            "client_ip": remote_ip,
            "scanned_at": agent.get("last_seen_text", ""),
            "device": agent.get("device") or {},
            "software": agent.get("software") or [],
            "services": agent.get("services") or [],
            "agent": {
                "device_id": agent.get("device_id", ""),
                "last_seen": agent.get("last_seen_text", ""),
                "version": agent.get("agent_version", ""),
            },
        }
    server["source"] = "server"
    server["client_ip"] = remote_ip
    server["agent_missing"] = True
    return server


def agent_setup(base_url: str) -> dict:
    return {
        "ok": True,
        "server_url": base_url,
        "token": agent_token(),
        "script": "device_agent.py",
        "command": (
            f'python device_agent.py --server "{base_url}" '
            f'--token "{agent_token()}"'
        ),
    }
