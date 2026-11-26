from __future__ import annotations

import ctypes
import io
import os
import subprocess
import time
import winreg
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageFile


ImageFile.LOAD_TRUNCATED_IMAGES = True

CF_DIB = 8
GMEM_MOVEABLE = 0x0002
SW_RESTORE = 9
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

USER32 = ctypes.WinDLL("user32", use_last_error=True)
KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

USER32.OpenClipboard.argtypes = [wintypes.HWND]
USER32.OpenClipboard.restype = wintypes.BOOL
USER32.EmptyClipboard.restype = wintypes.BOOL
USER32.CloseClipboard.restype = wintypes.BOOL
USER32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
USER32.SetClipboardData.restype = wintypes.HANDLE
USER32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
USER32.RegisterClipboardFormatW.restype = wintypes.UINT
USER32.GetForegroundWindow.restype = wintypes.HWND
USER32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
USER32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
USER32.ShowWindow.restype = wintypes.BOOL
USER32.IsWindowVisible.argtypes = [wintypes.HWND]
USER32.IsWindowVisible.restype = wintypes.BOOL
USER32.SetForegroundWindow.argtypes = [wintypes.HWND]
USER32.SetForegroundWindow.restype = wintypes.BOOL
USER32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
USER32.GetWindowTextW.restype = ctypes.c_int
USER32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
USER32.SwitchToThisWindow.restype = None

KERNEL32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
KERNEL32.GlobalAlloc.restype = wintypes.HGLOBAL
KERNEL32.GlobalLock.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalLock.restype = ctypes.c_void_p
KERNEL32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalUnlock.restype = wintypes.BOOL
KERNEL32.GlobalFree.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalFree.restype = wintypes.HGLOBAL

WNDENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.LPARAM,
)
USER32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
USER32.EnumWindows.restype = wintypes.BOOL


def _known_wechat_paths() -> list[Path]:
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    program_files_x86 = Path(
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    )
    local_app_data = Path(
        os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    )
    return [
        program_files / "Tencent" / "Weixin" / "Weixin.exe",
        program_files / "Tencent" / "WeChat" / "WeChat.exe",
        program_files_x86 / "Tencent" / "Weixin" / "Weixin.exe",
        program_files_x86 / "Tencent" / "WeChat" / "WeChat.exe",
        local_app_data / "Tencent" / "Weixin" / "Weixin.exe",
        local_app_data / "Tencent" / "WeChat" / "WeChat.exe",
    ]


def _registry_wechat_paths() -> list[Path]:
    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    ]
    results: list[Path] = []
    for root, key_path in roots:
        try:
            with winreg.OpenKey(root, key_path) as key:
                count = winreg.QueryInfoKey(key)[0]
                for index in range(count):
                    try:
                        name = winreg.EnumKey(key, index)
                        with winreg.OpenKey(key, name) as item:
                            display_name = str(
                                winreg.QueryValueEx(item, "DisplayName")[0] or ""
                            )
                            if "微信" not in display_name and "wechat" not in display_name.lower():
                                continue
                            install_location = ""
                            display_icon = ""
                            try:
                                install_location = str(
                                    winreg.QueryValueEx(item, "InstallLocation")[0] or ""
                                )
                            except OSError:
                                pass
                            try:
                                display_icon = str(
                                    winreg.QueryValueEx(item, "DisplayIcon")[0] or ""
                                )
                            except OSError:
                                pass
                            for candidate in (display_icon, install_location):
                                cleaned = candidate.strip().strip('"').split(",")[0]
                                if not cleaned:
                                    continue
                                path = Path(cleaned)
                                if path.is_file() and path.suffix.lower() == ".exe":
                                    results.append(path)
                                elif path.is_dir():
                                    for exe_name in ("Weixin.exe", "WeChat.exe"):
                                        candidate_path = path / exe_name
                                        if candidate_path.is_file():
                                            results.append(candidate_path)
                    except OSError:
                        continue
        except OSError:
            continue
    return results


def find_wechat_executable() -> Path | None:
    for path in [*_known_wechat_paths(), *_registry_wechat_paths()]:
        if path.is_file():
            return path.resolve()
    return None


def _find_wechat_window() -> int | None:
    candidates: list[tuple[int, str]] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        buffer = ctypes.create_unicode_buffer(512)
        USER32.GetWindowTextW(hwnd, buffer, len(buffer))
        title = buffer.value.strip()
        if title:
            candidates.append((int(hwnd), title))
        return True

    callback_ref = WNDENUMPROC(callback)
    USER32.EnumWindows(callback_ref, 0)
    for hwnd, title in candidates:
        if title in {"微信", "WeChat", "Weixin"}:
            return hwnd
    for hwnd, title in candidates:
        if "微信" in title or "wechat" in title.lower():
            return hwnd
    return None


def _foreground_wechat() -> bool:
    hwnd = _find_wechat_window()
    if not hwnd:
        return False
    USER32.ShowWindow(hwnd, SW_RESTORE)
    USER32.SetForegroundWindow(hwnd)
    USER32.SwitchToThisWindow(hwnd, True)
    return int(USER32.GetForegroundWindow() or 0) == hwnd


def open_wechat() -> dict:
    if _foreground_wechat():
        return {"ok": True, "opened": True}

    executable = find_wechat_executable()
    if not executable:
        return {"ok": False, "error": "未检测到微信客户端"}

    try:
        subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except Exception as exc:
        return {"ok": False, "error": f"唤起微信失败：{exc}"}

    for _ in range(20):
        time.sleep(0.2)
        if _foreground_wechat():
            break
    return {"ok": True, "opened": True}


def _write_clipboard_bytes(clipboard_format: int, data: bytes) -> None:
    handle = KERNEL32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError("无法分配剪贴板内存")
    pointer = KERNEL32.GlobalLock(handle)
    if not pointer:
        KERNEL32.GlobalFree(handle)
        raise OSError("无法锁定剪贴板内存")
    try:
        ctypes.memmove(pointer, data, len(data))
    finally:
        KERNEL32.GlobalUnlock(handle)
    if not USER32.SetClipboardData(clipboard_format, handle):
        KERNEL32.GlobalFree(handle)
        raise OSError("写入剪贴板格式失败")


def copy_image_to_clipboard(image_path: Path) -> None:
    image = Image.open(image_path)
    image.load()
    if image.mode in {"RGBA", "LA"}:
        background = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")

    dib_buffer = io.BytesIO()
    image.save(dib_buffer, "BMP")
    dib_data = dib_buffer.getvalue()[14:]

    png_buffer = io.BytesIO()
    image.save(png_buffer, "PNG", optimize=True)
    png_format = USER32.RegisterClipboardFormatW("PNG")

    opened = False
    for _ in range(12):
        if USER32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        raise OSError("系统剪贴板正忙，请稍后重试")

    try:
        USER32.EmptyClipboard()
        _write_clipboard_bytes(CF_DIB, dib_data)
        if png_format:
            try:
                _write_clipboard_bytes(png_format, png_buffer.getvalue())
            except OSError:
                pass
    finally:
        USER32.CloseClipboard()


def copy_image_for_wechat(image_path: Path) -> dict:
    if not image_path.is_file():
        return {"ok": False, "error": "图片文件不存在"}
    if image_path.suffix.lower() not in IMAGE_SUFFIXES:
        return {"ok": False, "error": "只支持图片文件"}
    try:
        copy_image_to_clipboard(image_path)
    except Exception as exc:
        return {"ok": False, "error": f"复制图片失败：{exc}"}

    return {
        "ok": True,
        "clipboard": True,
        "hint": "图片已复制到剪贴板，打开微信聊天后按 Ctrl+V 发送。",
    }
