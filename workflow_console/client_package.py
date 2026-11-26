# -*- coding: utf-8 -*-
"""Build the versioned Windows device client and its update manifest."""

from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


CLIENT_DIR = Path(__file__).resolve().parent.parent / "device_client"
BUILD_DIR = Path(__file__).resolve().parent.parent / "device_client_build"
EXE_PATH = BUILD_DIR / "WorkFlowDeviceClient.exe"
CODE_FILES = (
    "client_main.py",
    "client_app.py",
    "launcher.py",
    "device_agent.py",
    "device_scan.py",
    "actions.py",
    "config.py",
    "config.json",
    "version.json",
    "README.txt",
    "启动设备代理.bat",
)


def _version_info() -> dict:
    data = json.loads((CLIENT_DIR / "version.json").read_text(encoding="utf-8"))
    version = str(data.get("version") or "1.0.0")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("客户端版本号格式应为 x.y.z")
    return data


def _code_zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name in CODE_FILES:
            path = CLIENT_DIR / name
            if not path.is_file():
                raise FileNotFoundError(f"客户端文件缺失：{name}")
            archive.write(path, name)
    return buffer.getvalue()


def manifest() -> dict:
    info = _version_info()
    code = _code_zip_bytes()
    result = {
        "ok": True,
        "latest_version": info["version"],
        "released_at": info.get("released_at", ""),
        "notes": info.get("notes", ""),
        "code_sha256": hashlib.sha256(code).hexdigest(),
        "code_size": len(code),
        "code_download_url": f"/api/device/client_update?version={info['version']}",
    }
    if EXE_PATH.is_file():
        exe = EXE_PATH.read_bytes()
        result.update(
            {
                "kind": "exe",
                "sha256": hashlib.sha256(exe).hexdigest(),
                "size": len(exe),
                "download_url": f"/api/device/client_exe?version={info['version']}",
            }
        )
    else:
        result.update(
            {
                "kind": "code",
                "sha256": result["code_sha256"],
                "size": result["code_size"],
                "download_url": result["code_download_url"],
            }
        )
    return result


def code_zip() -> bytes:
    return _code_zip_bytes()


def exe_bytes() -> bytes:
    if not EXE_PATH.is_file():
        raise FileNotFoundError("WorkFlowDeviceClient.exe 尚未编译")
    return EXE_PATH.read_bytes()


def package(server_url: str, token: str, device_name: str = "") -> tuple[bytes, str]:
    info = _version_info()
    version = info["version"]
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        if EXE_PATH.is_file():
            archive.write(EXE_PATH, "WorkFlowDeviceClient.exe")
            archive.writestr(
                "使用说明.txt",
                (
                    "WorkFlow 设备客户端\n"
                    "1. 双击 WorkFlowDeviceClient.exe 即可运行\n"
                    "2. 服务器地址和设备令牌已写入 client_config.json\n"
                    "3. 客户端会自动上报并自动更新，不需要手动覆盖 EXE\n"
                    "4. 首次运行如果系统提示网络访问，请允许\n"
                ),
            )
        else:
            for name in CODE_FILES:
                archive.write(CLIENT_DIR / name, name)
        config = {
            "server": server_url.rstrip("/"),
            "token": token,
            "device_name": device_name,
            "interval": 120,
            "version": version,
        }
        archive.writestr(
            "client_config.json",
            json.dumps(config, ensure_ascii=False, indent=2),
        )
        if not EXE_PATH.is_file():
            archive.writestr(
                "current.json",
                json.dumps(
                    {"version": version, "path": "client_main.py"},
                    ensure_ascii=False,
                    indent=2,
                ),
            )
    filename = f"workflow-device-client-{version}.zip"
    return buffer.getvalue(), filename
