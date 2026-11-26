# -*- coding: utf-8 -*-
"""Auto-updating local device client for the workflow console."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import device_agent


CLIENT_VERSION = "1.0.3"
FROZEN = bool(getattr(sys, "frozen", False))


def read_json(path: Path, default: dict | None = None) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default or {}


def version_tuple(value: str) -> tuple[int, ...]:
    parts = []
    for part in str(value or "0").split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple((parts + [0, 0, 0])[:3])


def fetch_json(url: str, token: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={"X-Device-Token": token, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_bytes(url: str, token: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"X-Device-Token": token},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def current_version() -> str:
    if FROZEN:
        return CLIENT_VERSION
    return str(read_json(Path(__file__).parent / "version.json").get("version") or "0.0.0")


def check_update(
    install_root: Path,
    config_path: Path,
    config: dict,
    local_version: str,
) -> None:
    server = str(config.get("server") or "").rstrip("/")
    token = str(config.get("token") or "")
    if not server:
        return
    # 令牌可以为空：服务端默认不要求令牌，本地也允许留空。
    # 以前这里写的是 `not token` 就直接 return——结果令牌留空的机器永远收不到更新，
    # 修好的 bug 传不下去。真要求令牌时服务端会返回 403，由调用方捕获后跳过这一轮。
    manifest = fetch_json(server + "/api/device/client_manifest", token)
    latest = str(manifest.get("latest_version") or "")
    if not latest or version_tuple(latest) <= version_tuple(local_version):
        return
    update_url = str(
        manifest.get("download_url")
        if FROZEN
        else (manifest.get("code_download_url") or manifest.get("download_url"))
        or ""
    )
    if not update_url:
        return
    if update_url.startswith("/"):
        update_url = server + update_url
    body = fetch_bytes(update_url, token)
    expected = str(
        manifest.get("sha256")
        if FROZEN
        else (manifest.get("code_sha256") or manifest.get("sha256"))
        or ""
    )
    actual = hashlib.sha256(body).hexdigest()
    if expected and actual != expected:
        raise ValueError("客户端更新包校验失败")
    versions_dir = install_root / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    current_path = install_root / "current.json"
    if FROZEN:
        target_dir = versions_dir / latest
        target_dir.mkdir(parents=True, exist_ok=True)
        target_exe = target_dir / "WorkFlowDeviceClient.exe"
        target_exe.write_bytes(body)
        current_path.write_text(
            json.dumps(
                {
                    "version": latest,
                    "path": f"versions/{latest}/WorkFlowDeviceClient.exe",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        subprocess.Popen([str(target_exe), "--config", str(config_path)])
        return True
    target = versions_dir / latest
    if not target.is_dir():
        temp_dir = Path(tempfile.mkdtemp(prefix=f".{latest}-", dir=versions_dir))
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            archive.extractall(temp_dir)
        os.replace(temp_dir, target)
    current_path.write_text(
        json.dumps(
            {
                "version": latest,
                "path": f"versions/{latest}/client_main.py",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    new_main = install_root / "versions" / latest / "client_main.py"
    if not new_main.is_file():
        raise FileNotFoundError("客户端更新后缺少 client_main.py")
    os.execv(
        sys.executable,
        [
            sys.executable,
            str(new_main),
            "--config",
            str(config_path),
        ],
    )
    return True


def active_main(install_root: Path, executable: Path | None = None) -> Path | None:
    current = read_json(install_root / "current.json", {})
    active = install_root / str(current.get("path") or "")
    if not active.is_file():
        return None
    current_exe = (executable or Path(sys.executable)).resolve()
    if active.resolve() == current_exe:
        return None
    return active


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    install_root = (
        Path(sys.executable).resolve().parent
        if FROZEN
        else Path(__file__).resolve().parent
    )
    config_path = (
        Path(args.config).resolve()
        if args.config
        else install_root / "client_config.json"
    )
    config = read_json(config_path, {})
    if not config and FROZEN:
        print("首次运行 WorkFlow 设备客户端")
        server = input("服务器地址（例如 http://192.168.11.19:8898）：").strip()
        token = input("设备令牌：").strip()
        if server and token:
            config = {
                "server": server.rstrip("/"),
                "token": token,
                "interval": 120,
            }
            config_path.write_text(
                json.dumps(config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    if not config:
        print(f"缺少客户端配置：{config_path}")
        return
    install_root = config_path.parent
    if FROZEN:
        current = read_json(install_root / "current.json", {})
        active = install_root / str(current.get("path") or "")
        if (
            active.is_file()
            and active.resolve() != Path(sys.executable).resolve()
        ):
            subprocess.Popen([str(active), "--config", str(config_path)])
            return
    server = str(config.get("server") or "").rstrip("/")
    token = str(config.get("token") or "")
    interval = max(30, int(config.get("interval") or 120))
    while True:
        try:
            device_agent.report(server, token)
        except Exception as exc:
            print(f"[{time.strftime('%H:%M:%S')}] 上报失败：{exc}")
        try:
            updated = check_update(
                install_root, config_path, config, current_version()
            )
        except Exception as exc:
            print(f"[{time.strftime('%H:%M:%S')}] 检查更新失败：{exc}")
            updated = False
        if updated:
            return
        if args.once:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
