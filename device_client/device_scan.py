# -*- coding: utf-8 -*-
"""Read-only local device and software detection for the account panel."""

from __future__ import annotations

import json
import os
import platform
import re
import socket
import subprocess
import time
from pathlib import Path

import actions
import config


CACHE_SECONDS = 30
_CACHE = {"at": 0.0, "data": None}


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.45):
            return True
    except OSError:
        return False


def _process_names() -> set[str]:
    if os.name != "nt":
        return set()
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="ignore",
            timeout=8,
        )
    except Exception:
        return set()
    names = set()
    for line in (result.stdout or "").splitlines():
        value = line.strip().split(",")[0].strip('"').strip()
        if value:
            names.add(value.lower())
    return names


def _registry_items() -> list[dict]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except Exception:
        return []
    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    ]
    items = []
    seen = set()
    for root, path in roots:
        for view in (winreg.KEY_READ | winreg.KEY_WOW64_64KEY, winreg.KEY_READ):
            try:
                key = winreg.OpenKey(root, path, 0, view)
            except OSError:
                continue
            try:
                count = winreg.QueryInfoKey(key)[0]
                for index in range(count):
                    try:
                        sub_name = winreg.EnumKey(key, index)
                        sub = winreg.OpenKey(key, sub_name)
                    except OSError:
                        continue
                    values = {}
                    for field in (
                        "DisplayName",
                        "DisplayVersion",
                        "InstallLocation",
                        "DisplayIcon",
                    ):
                        try:
                            values[field] = str(winreg.QueryValueEx(sub, field)[0])
                        except OSError:
                            values[field] = ""
                    try:
                        winreg.CloseKey(sub)
                    except Exception:
                        pass
                    name = values.get("DisplayName", "").strip()
                    if not name:
                        continue
                    signature = (name.lower(), values.get("DisplayVersion", ""))
                    if signature in seen:
                        continue
                    seen.add(signature)
                    items.append(values)
            finally:
                try:
                    winreg.CloseKey(key)
                except Exception:
                    pass
    return items


def _match_registry(items: list[dict], patterns: tuple[str, ...]) -> dict | None:
    for item in items:
        name = item.get("DisplayName", "")
        if any(re.search(pattern, name, re.I) for pattern in patterns):
            return item
    return None


def _clean_icon_path(value: str) -> str:
    text = str(value or "").strip().strip('"')
    text = re.sub(r",\d+$", "", text)
    return text


def _latest_app_exe(apps_dir: Path, exe_name: str) -> Path | None:
    if not apps_dir.is_dir():
        return None
    candidates = []
    for folder in apps_dir.iterdir():
        if not folder.is_dir():
            continue
        exe = folder / exe_name
        if exe.is_file():
            candidates.append((folder.name, exe))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _software(
    software_id: str,
    name: str,
    category: str,
    *,
    installed: bool,
    running: bool,
    version: str = "",
    exe: str = "",
    data_dir: str = "",
    detail: str = "",
    activation: dict | None = None,
    service: dict | None = None,
) -> dict:
    return {
        "id": software_id,
        "name": name,
        "category": category,
        "installed": bool(installed),
        "running": bool(running),
        "version": version or "",
        "exe": exe or "",
        "data_dir": data_dir or "",
        "detail": detail or "",
        "activation": activation or {},
        "service": service or {},
    }


def _hanshuang(items: list[dict], processes: set[str]) -> dict:
    entry = _match_registry(items, (r"寒霜AI", r"ai-vidu"))
    exe = Path(str(config.HANSHUANG_APP))
    if not exe.is_file() and entry:
        icon = Path(_clean_icon_path(entry.get("DisplayIcon", "")))
        if icon.is_file():
            exe = icon
    data_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "ai-vidu-electron" / "User Data"
    activation_file = data_dir / "Config" / "activation.json"
    masked_activation = (
        "已检测到激活 · 内容隐藏"
        if activation_file.is_file()
        else "未检测到激活文件"
    )
    activated_at = ""
    if activation_file.is_file():
        try:
            payload = json.loads(activation_file.read_text(encoding="utf-8"))
            code = re.sub(
                r"[^A-Za-z0-9]",
                "",
                str(payload.get("activationCode") or ""),
            )
            activated_at = str(payload.get("activatedAt") or "")
            if code:
                masked_activation = f"••••-••••-{code[-4:]}"
        except Exception:
            pass
    activation = {
        "present": activation_file.is_file(),
        "masked": masked_activation,
        "activated_at": activated_at,
        "updated_at": (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(activation_file.stat().st_mtime))
            if activation_file.is_file()
            else ""
        ),
    }
    running = any(
        "寒霜" in name or "ai-vidu" in name or "hanshuang" in name
        for name in processes
    )
    return _software(
        "hanshuang",
        "寒霜AI",
        "创作 / 视频",
        installed=exe.is_file() or bool(entry),
        running=running,
        version=(entry or {}).get("DisplayVersion", ""),
        exe=str(exe) if exe.is_file() else "",
        data_dir=str(data_dir) if data_dir.is_dir() else "",
        detail="视频生成、配音与交付",
        activation=activation,
    )


def _jianying(items: list[dict], processes: set[str]) -> dict:
    entry = _match_registry(items, (r"剪映专业版", r"Jianying"))
    apps_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "JianyingPro" / "Apps"
    exe = _latest_app_exe(apps_dir, "JianyingPro.exe")
    version = (entry or {}).get("DisplayVersion", "")
    if not version and exe:
        version = exe.parent.name
    running = any("jianying" in name for name in processes)
    drafts = Path(str(config.JIANYING_DRAFTS))
    return _software(
        "jianying",
        "剪映专业版",
        "创作 / 剪辑",
        installed=bool(exe) or bool(entry),
        running=running,
        version=version,
        exe=str(exe) if exe else "",
        data_dir=str(drafts) if drafts.is_dir() else "",
        detail="草稿、剪辑与配乐交付",
    )


def _magpie(items: list[dict], processes: set[str]) -> dict:
    entry = _match_registry(items, (r"^Magpie$", r"magpie"))
    install = Path(str((entry or {}).get("InstallLocation") or ""))
    exe = install / "magpie-windows-amd64.exe"
    if not exe.is_file():
        icon = Path(_clean_icon_path((entry or {}).get("DisplayIcon", "")))
        if icon.is_file():
            exe = icon
    models = []
    try:
        models = json.loads(Path(str(config.MODELS_FILE)).read_text(encoding="utf-8"))
        if isinstance(models, dict):
            models = models.get("models") or models.get("items") or []
    except Exception:
        models = []
    online = _port_open(3425)
    running = online or any("magpie" in name for name in processes)
    return _software(
        "magpie",
        "Magpie",
        "模型 / 路由",
        installed=exe.is_file() or bool(entry),
        running=running,
        version=(entry or {}).get("DisplayVersion", ""),
        exe=str(exe) if exe.is_file() else "",
        data_dir=str(Path(str(config.MODELS_FILE)).parent),
        detail=f"{len(models)} 个模型 · 3425 端口{'在线' if online else '离线'}",
        service={"port": 3425, "online": online, "url": config.MAGPIE_URL},
    )


def _zizi(processes: set[str]) -> dict:
    known = Path(r"D:\我的文件\zizidh")
    exe = None
    version = ""
    if known.is_dir():
        candidates = sorted(known.rglob("字字动画.exe"), key=lambda p: str(p), reverse=True)
        if candidates:
            exe = candidates[0]
            match = re.search(r"(\d+[._]\d+[._]\d+)", str(exe))
            version = match.group(1).replace("_", ".") if match else ""
    data_dir = Path(os.environ.get("APPDATA", "")) / "zizidonghua"
    online = _port_open(8766)
    running = online or any("字字动画" in name or "zizi" in name for name in processes)
    return _software(
        "zizi",
        "字字动画",
        "创作 / 生图",
        installed=bool(exe),
        running=running,
        version=version,
        exe=str(exe) if exe else "",
        data_dir=str(data_dir) if data_dir.is_dir() else "",
        detail=f"8766 端口{'在线' if online else '离线'} · 生图与候选资产",
        service={"port": 8766, "online": online, "url": "http://127.0.0.1:8766"},
    )


def _simple_app(
    items: list[dict],
    patterns: tuple[str, ...],
    known_exe: str,
    software_id: str,
    name: str,
    category: str,
    processes: set[str],
) -> dict:
    entry = _match_registry(items, patterns)
    exe = Path(known_exe)
    if not exe.is_file() and entry:
        candidate = Path(_clean_icon_path(entry.get("DisplayIcon", "")))
        if candidate.is_file():
            exe = candidate
    running = any(exe.stem.lower() in proc for proc in processes) if exe else False
    return _software(
        software_id,
        name,
        category,
        installed=exe.is_file() or bool(entry),
        running=running,
        version=(entry or {}).get("DisplayVersion", ""),
        exe=str(exe) if exe.is_file() else "",
        detail="已检测到本地安装",
    )


def _detect() -> dict:
    items = _registry_items()
    processes = _process_names()
    software = [
        _hanshuang(items, processes),
        _jianying(items, processes),
        _magpie(items, processes),
        _zizi(processes),
        _simple_app(
            items,
            (r"WorkBuddy",),
            r"D:\workbuddy\WorkBuddy.exe",
            "workbuddy",
            "WorkBuddy",
            "协作 / Agent",
            processes,
        ),
        _simple_app(
            items,
            (r"DeepSeek Harness",),
            r"D:\我的文件\DeepSeek Harness\DeepSeek Harness.exe",
            "deepseek_harness",
            "DeepSeek Harness",
            "模型 / 工具",
            processes,
        ),
    ]
    software.append(
        _software(
            "python",
            "Python",
            "运行环境",
            installed=True,
            running=False,
            version=platform.python_version(),
            exe=os.sys.executable,
            detail="工作台后台运行环境",
        )
    )
    software = [item for item in software if item["installed"] or item["running"]]
    device = {
        "hostname": socket.gethostname(),
        "username": os.environ.get("USERNAME", ""),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu_count": os.cpu_count() or 0,
        "python": platform.python_version(),
        "local_ip": _local_ip(),
    }
    services = [
        item["service"]
        for item in software
        if item.get("service") and item["service"].get("port")
    ]
    return {
        "ok": True,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "device": device,
        "software": software,
        "services": services,
    }


def _local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


def scan(force: bool = False) -> dict:
    now = time.time()
    if (
        not force
        and _CACHE.get("data")
        and now - float(_CACHE.get("at") or 0) < CACHE_SECONDS
    ):
        return _CACHE["data"]
    data = _detect()
    _CACHE["at"] = now
    _CACHE["data"] = data
    return data


def open_directory(key: str) -> dict:
    mapping = {
        "hanshuang_data": Path(os.environ.get("LOCALAPPDATA", ""))
        / "ai-vidu-electron"
        / "User Data",
        "jianying_drafts": Path(str(config.JIANYING_DRAFTS)),
        "zizi_data": Path(os.environ.get("APPDATA", "")) / "zizidonghua",
        "magpie_models": Path(str(config.MODELS_FILE)).parent,
    }
    target = mapping.get(str(key or ""))
    if not target or not target.is_dir():
        return {"ok": False, "error": "目录不存在"}
    return actions.open_path(target)
