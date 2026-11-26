# -*- coding: utf-8 -*-
"""WorkFlow Workbench desktop shell (Edge WebView2)."""

from __future__ import annotations

import json
import os
import shutil
import threading
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import keyboard
import webview


APP_TITLE = "WorkFlow 工作台"
DEFAULT_SERVER_DIR = Path(
    r"D:\我的文件\AI模型工作区\workflow\workflow_platform\workflow_console"
)
DEFAULT_PORT = 8898
DEFAULT_HOTKEY = "ctrl+alt+w"
APPDATA = Path(os.environ.get("APPDATA", str(Path.home())))
SHELL_DIR = APPDATA / "WorkFlowWorkbench"
SHELL_CONFIG = SHELL_DIR / "shell.json"
CLIENT_VERSION = "1.0.0"
MANIFEST_URL = ""


def message_box(text: str, title: str = APP_TITLE) -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
            return
        except Exception:
            pass
    print(f"{title}: {text}")


def load_config() -> dict:
    SHELL_DIR.mkdir(parents=True, exist_ok=True)
    config = {
        "server_dir": str(DEFAULT_SERVER_DIR),
        "pythonw": "",
        "port": DEFAULT_PORT,
        "hotkey": DEFAULT_HOTKEY,
    }
    try:
        saved = json.loads(SHELL_CONFIG.read_text(encoding="utf-8"))
        config.update({key: value for key, value in saved.items() if value})
    except Exception:
        pass
    if not config.get("pythonw"):
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Programs"
            / "Python"
            / "Python312"
            / "pythonw.exe",
            Path(shutil.which("pythonw.exe") or ""),
            Path(shutil.which("python.exe") or ""),
        ]
        config["pythonw"] = next(
            (str(path) for path in candidates if path and path.is_file()),
            "",
        )
    try:
        SHELL_CONFIG.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    return config


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.6):
            return True
    except OSError:
        return False


def health_ok(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/health", timeout=1.5
        ) as response:
            return response.status == 200
    except Exception:
        return False


def show_window(window: webview.Window | None = None) -> None:
    if window is None:
        return
    try:
        window.show()
        window.restore()
        window.focus()
    except Exception:
        pass


def start_hotkey(window: webview.Window | None, hotkey: str) -> None:
    def handler() -> None:
        show_window(window)

    try:
        keyboard.add_hotkey(hotkey, handler, suppress=False)
    except Exception as exc:
        message_box(f"全局快捷键设置失败：\n{hotkey}\n{exc}", APP_TITLE)


def start_server(config: dict) -> subprocess.Popen | None:
    port = int(config.get("port") or DEFAULT_PORT)
    server_dir = Path(str(config.get("server_dir") or ""))
    if port_open(port):
        if not health_ok(port):
            raise RuntimeError(f"{port} 端口被其他程序占用")
        return None
    if not server_dir.is_dir():
        raise FileNotFoundError(f"找不到工作台目录：{server_dir}")
    pythonw = Path(str(config.get("pythonw") or ""))
    if not pythonw.is_file():
        raise FileNotFoundError("找不到 pythonw.exe")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        [
            str(pythonw),
            str(server_dir / "server.py"),
            "--no-browser",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(server_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    for _ in range(90):
        if health_ok(port):
            return process
        if process.poll() is not None:
            raise RuntimeError("工作台后台启动失败，请检查 workflow_console 日志")
        time.sleep(0.5)
    process.terminate()
    raise TimeoutError("工作台启动超时")


def fetch_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def download_file(url: str, target: Path) -> None:
    with urllib.request.urlopen(url, timeout=180) as response:
        target.write_bytes(response.read())


def version_tuple(value: str) -> tuple[int, ...]:
    parts = []
    for part in str(value or "0").split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple((parts + [0, 0, 0])[:3])


def check_workbench_update(config: dict) -> tuple[bool, str]:
    manifest_url = str(config.get("manifest_url") or MANIFEST_URL).strip()
    if not manifest_url:
        return False, "未配置更新清单地址"
    try:
        manifest = fetch_json(manifest_url)
    except Exception as exc:
        return False, f"读取更新清单失败：{exc}"
    latest = str(manifest.get("latest_version") or "")
    if not latest:
        return False, "更新清单缺少版本号"
    if version_tuple(latest) <= version_tuple(CLIENT_VERSION):
        return False, "当前已是最新版本"
    update_url = str(manifest.get("shell_url") or "")
    expected = str(manifest.get("shell_sha256") or "")
    if not update_url:
        return False, "更新清单缺少下载地址"
    if update_url.startswith("/"):
        base = manifest_url.rsplit("/", 1)[0]
        update_url = f"{base}{update_url}"
    shell_path = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else SHELL_DIR / "WorkFlowWorkbench.exe"
    update_path = shell_path.parent / f"WorkFlowWorkbench.{latest}.update.exe"
    try:
        download_file(update_url, update_path)
        actual = __import__("hashlib").sha256(update_path.read_bytes()).hexdigest()
        if expected and actual != expected:
            update_path.unlink(missing_ok=True)
            return False, "新版本校验失败，已取消更新"
        backup_path = shell_path.parent / f"WorkFlowWorkbench.{CLIENT_VERSION}.backup.exe"
        backup_path.write_bytes(shell_path.read_bytes())
        os.replace(update_path, shell_path)
        return True, f"已更新到 {latest}"
    except Exception as exc:
        update_path.unlink(missing_ok=True)
        return False, f"下载新版本失败：{exc}"


def self_update(config: dict) -> None:
    time.sleep(6)
    try:
        ok, message = check_workbench_update(config)
        if ok:
            message_box(
                f"工作台桌面版已更新。\n{message}\n请重新打开 WorkFlowWorkbench.exe。",
                APP_TITLE,
            )
    except Exception as exc:
        message_box(f"自动更新失败：\n{exc}", APP_TITLE)


def main() -> None:
    config = load_config()
    port = int(config.get("port") or DEFAULT_PORT)
    hotkey = str(config.get("hotkey") or DEFAULT_HOTKEY)
    window = None
    process = None
    try:
        process = start_server(config)
        window = webview.create_window(
            APP_TITLE,
            f"http://127.0.0.1:{port}/",
            width=1440,
            height=900,
            min_size=(1100, 700),
            background_color="#0c0c0e",
        )
        start_hotkey(window, hotkey)
        threading.Thread(
            target=self_update,
            args=(config,),
            daemon=True,
        ).start()
        webview.start(
            gui="edgechromium",
            private_mode=False,
            storage_path=str(SHELL_DIR / "webview"),
        )
    except Exception as exc:
        message_box(f"工作台启动失败：\n{exc}")
    finally:
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
