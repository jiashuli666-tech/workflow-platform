#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""桌面快捷方式校验 / 修复。

为什么做成脚本
--------------
这三个图标在用户桌面上，不在 git 里，靠手工维护。今晚「工作流总控台」
丢过两次，每次都要等人发现、再手工重建，而且说不清是被谁覆盖的。

  check  一条命令看出哪个丢了、指到了哪里、目标还在不在
  fix    一条命令补回来（目标文件不存在就跳过，不会造出空图标）

用法：

    py -3.12 tools/desktop_shortcuts.py check
    py -3.12 tools/desktop_shortcuts.py fix

目录搬迁、改过 exe 路径之后，跑一次 fix 就能对齐。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
BUILD = REPO_ROOT / "workbench_desktop_build"
ICON = REPO_ROOT / "workbench_desktop" / "icon.ico"

# (显示名, 目标, 说明)
#
# 「工作流总控台」2026-11-27 由老板要求移除：桌面上已经有「WorkFlow 工作台」
# （独立窗口）和「工作流云端控制台」，本机 8898 不再单独放浏览器入口。
# 要恢复就把它加回列表再跑一次 fix，脚本会重建。
SHORTCUTS = [
    ("WorkFlow 工作台", BUILD / "WorkFlowWorkbench.exe", "WorkFlow 工作台"),
    ("工作流云端控制台", CONSOLE / "启动云端控制台.bat", "云端协同控制台 · 8897"),
]


def desktop_dir() -> Path:
    """桌面真实路径。

    读 `Shell Folders`，不是 `User Shell Folders`。

    这台机器上两个键写法不同，但指向同一个真实目录：
        User Shell Folders\\Desktop = D:\\我的文件\\用户数据\\Desktop
        Shell Folders\\Desktop      = C:\\Users\\j\\Desktop（指向上面那目录的符号链接）

    两个都可达，读哪个都能写对。之所以选 `Shell Folders`：资源管理器用的是它，
    报出来的路径和用户在地址栏看到的一致，出问题时好对照。两个都不是 OneDrive
    占位——这台机器没启用桌面同步。
    """
    try:
        import winreg

        # 先读实际生效的那个键
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
        path = Path(os.path.expandvars(raw))
        if path.is_dir():
            return path
    except Exception:
        pass

    # 回退到用户设置值（有些机器上它才是对的）
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
        path = Path(os.path.expandvars(raw))
        if path.is_dir():
            return path
    except Exception:
        pass

    return Path.home() / "Desktop"


def check(shell, desk: Path) -> int:
    bad = 0
    for name, target, _ in SHORTCUTS:
        path = desk / f"{name}.lnk"
        if not path.exists():
            print(f"  [缺失] {name}.lnk")
            bad += 1
            continue
        try:
            actual = str(shell.CreateShortcut(str(path)).TargetPath or "")
        except Exception as exc:
            print(f"  [读不出] {name}.lnk — {type(exc).__name__}")
            bad += 1
            continue
        if not actual or not os.path.exists(actual):
            print(f"  [失效] {name}.lnk -> {actual or '(空)'}")
            bad += 1
            continue
        try:
            same = Path(actual).resolve() == target.resolve()
        except Exception:
            same = False
        if not same:
            print(f"  [指错] {name}.lnk -> {actual}")
            print(f"         期望 {target}")
            bad += 1
            continue
        print(f"  [OK  ] {name}.lnk -> {actual}")
    return bad


def fix(shell, desk: Path) -> None:
    for name, target, desc in SHORTCUTS:
        if not target.exists():
            print(f"  [跳过] {name}: 目标不存在 {target}")
            continue
        path = desk / f"{name}.lnk"
        link = shell.CreateShortcut(str(path))
        link.TargetPath = str(target)
        link.WorkingDirectory = str(target.parent)
        link.IconLocation = f"{ICON},0"
        link.Description = desc
        link.Save()
        print(f"  [写入] {name}.lnk -> {target}")


def main() -> int:
    if sys.platform != "win32":
        print("只支持 Windows")
        return 0
    import win32com.client

    shell = win32com.client.Dispatch("WScript.Shell")
    desk = desktop_dir()
    action = (sys.argv[1] if len(sys.argv) > 1 else "check").strip().lower()

    print(f"桌面目录：{desk}")
    if action == "fix":
        print("重建：")
        fix(shell, desk)
        print("复查：")
    elif action != "check":
        print(f"未知动作 {action!r}，可选 check / fix")
        return 2

    bad = check(shell, desk)
    if bad:
        print(f"\n{bad} 个快捷方式有问题，跑 fix 修：py -3.12 tools/desktop_shortcuts.py fix")
        return 1
    print("\n全部正常。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
