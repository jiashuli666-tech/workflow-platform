#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""启动打好的 exe，确认它真的能打开界面，然后关掉。

为什么需要这个：今晚出过一串「没人真正双击过」的事故——桌面图标指向已删除的目录、
启动脚本存成 UTF-8 一跑就崩、安装包是两天前的代码。语法检查、单元测试、接口冒烟
全都发现不了这些，因为它们只验证「代码对不对」，不验证「用户点了能不能用」。

这个脚本做的事就一件：像用户一样启动 exe，等它把页面渲染出来，确认窗口里真的有内容
（不是白屏、不是黑屏），然后关掉。

判断"有内容"的方法：用 PrintWindow 抓窗口像素（能抓到 WebView2 的内容），
统计颜色分布。纯黑/纯白单色占比超过 95% 就判定为没渲染。
注意不能用截屏（CopyFromScreen）——那会抓到叠在上面的其它窗口，今晚就因此误判过一次。

    py -3.12 tools/verify_exe.py                       # 验桌面壳
    py -3.12 tools/verify_exe.py --wait 25             # 慢机器多等一会
    py -3.12 tools/verify_exe.py --exe device_client_build/WorkFlowDeviceClient.exe

退出码：0 界面正常，1 打不开或没渲染。
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXE = ROOT / "workbench_desktop_build" / "WorkFlowWorkbench.exe"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes as c

            c.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def find_windows(title_part: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if title_part in buf.value:
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(proc(cb), 0)
    return found


class _BMI(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


def window_color_stats(hwnd: int) -> tuple[float, int, int] | None:
    """返回 (主色占比, 宽, 高)。抓不到返回 None。"""
    # 窗口最小化时 GetWindowRect 只剩任务栏那点尺寸（160x28 之类），
    # PrintWindow 也抓不到内容——2026-11-27 发版踩过：老板开着工作台，
    # 新起的实例被系统一起收进任务栏，验证就报「窗口存在但抓不到内容」。
    # 所以先还原再量，量完不用管（反正测完会关掉）。
    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.6)
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    try:
        # PW_RENDERFULLCONTENT = 2，能抓到 DirectComposition 里的 WebView2 内容
        user32.PrintWindow(hwnd, mdc, 2)
        bmi = _BMI()
        bmi.biSize = ctypes.sizeof(_BMI)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        raw = buf.raw
        counts: dict[bytes, int] = {}
        for i in range(0, len(raw), 4 * 97):  # 抽样，全量太慢
            px = raw[i:i + 4]
            counts[px] = counts.get(px, 0) + 1
        if not counts:
            return None
        top = max(counts.values())
        total = sum(counts.values())
        # 第四个值：采样到的颜色种类数。
        # 2026-11-28 加这个是因为「内容丰富度」在登录页场景下失真：
        # 未登录只画一个登录框，非背景色占比只有 5.4%，而判定线是 5%——
        # 只高 0.4 个百分点，等于白屏也快能溜过去了。
        # 白屏/纯色只有一两种颜色，真正画出来的页面（哪怕只有一个登录框）
        # 有边框、文字、按钮、阴影，颜色种类是几十。
        return (top / total, w, h, len(counts))
    finally:
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mdc)
        user32.ReleaseDC(hwnd, hdc)


def _kill_tree(proc: subprocess.Popen) -> None:
    """整棵进程树一起杀。

    PyInstaller 打的 onefile exe 是「引导进程 + 真正的应用进程」两层，
    proc.terminate() 只杀掉外层引导进程，里面的应用进程会留下来继续运行。
    后果不只是占内存：它还锁着 exe 文件，紧接着再打包会直接失败（实测踩到）。
    """
    if proc.poll() is None:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=15,
            )
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="启动 exe 验证界面能否正常显示")
    ap.add_argument("--exe", default=str(DEFAULT_EXE))
    # 标题必须足够具体：写 "WorkFlow" 会同时匹配到「WorkFlow 设备客户端」等其它窗口，
    # 结果可能验的是别人那个窗口，等于白验（实测踩到过）
    ap.add_argument("--title", default="WorkFlow 工作台", help="窗口标题关键字")
    ap.add_argument("--wait", type=float, default=20.0, help="最多等几秒让窗口渲染出来")
    ap.add_argument("--keep", action="store_true", help="验完不关窗口（自己看）")
    args = ap.parse_args()

    exe = Path(args.exe)
    if not exe.is_absolute():
        exe = ROOT / exe
    if not exe.exists():
        print(f"找不到 exe：{exe}")
        return 1

    print(f"启动 {exe.name} …")
    # 先记下验证前就已经开着的同名窗口。老板可能正开着工作台，
    # 不排除掉就会抓到他那一个，验证变成「验了个早就在跑的窗口」。
    before = {h for h, _ in find_windows(args.title)}
    proc = subprocess.Popen([str(exe)])
    hwnd = 0
    try:
        deadline = time.time() + args.wait
        while time.time() < deadline:
            if proc.poll() is not None:
                print(f"失败：进程启动后直接退出了（退出码 {proc.returncode}）")
                return 1
            fresh = [w for w in find_windows(args.title) if w[0] not in before]
            if fresh:
                hwnd, title = fresh[0]
                break
            time.sleep(0.5)

        if not hwnd:
            print(f"失败：等了 {args.wait:.0f} 秒没出现标题含「{args.title}」的新窗口")
            return 1

        print(f"窗口已出现：{title}")

        # 给它一点时间把页面画完，然后连续测几次，取最好的一次
        best = 0.0
        best_colors = 0
        size = (0, 0)
        for _ in range(6):
            time.sleep(2)
            stats = window_color_stats(hwnd)
            if stats:
                ratio, w, h, ncolors = stats
                size = (w, h)
                if 1.0 - ratio > best:
                    best = 1.0 - ratio
                    best_colors = ncolors
            if best >= 0.05 and best_colors >= 12:
                break

        if not size[0]:
            print("失败：窗口存在但抓不到内容")
            return 1

        print(
            f"窗口尺寸 {size[0]}x{size[1]}，内容丰富度 {best:.1%}，"
            f"颜色种类 {best_colors}"
        )
        if best < 0.05:
            print("失败：窗口基本是纯色，页面没渲染出来（白屏/黑屏）")
            return 1
        if best_colors < 8:
            # 只画了背景、没画内容：颜色种类会少得可怜。
            # 这一条专门补「内容丰富度刚好压线」的情况 —— 5.4% 过 5% 的线，
            # 但一个真页面（哪怕只有登录框）颜色种类远超 8。
            print(
                f"失败：窗口只有 {best_colors} 种颜色，页面内容几乎是空的"
                f"（只画了背景？）"
            )
            return 1

        print("通过：界面正常渲染")
        return 0
    finally:
        if not args.keep:
            _kill_tree(proc)
            print("已关闭测试窗口")


if __name__ == "__main__":
    raise SystemExit(main())
