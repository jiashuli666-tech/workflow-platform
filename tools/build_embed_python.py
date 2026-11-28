#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成安装器用的嵌入式 Python 包（payload/python-embed.zip）。

为什么需要这一步：安装器默认「自动下载嵌入式 Python」，装完用它启动 server.py。
但官方 embed 包是**裸解释器**，不含 Pillow。而 server.py 顶层 `import video_qc`、
video_qc 顶层 `from PIL import Image` —— 缺 Pillow 时整个工作台起不来，
表现是「装完双击没反应」。2026-11-28 在真机安装时踩到。

做法：拿官方 embed zip 当底座，把本机已装的 Pillow 拷进 Lib/site-packages，
并把该目录写进 python312._pth（embed 版默认不读 site-packages，不写就找不到）。

不打包 numpy：实测 server.py / video_qc / wechat_share 启动链路不需要它，
带上会白增 50MB。

用法：
    py -3.12 tools/build_embed_python.py            # 生成
    py -3.12 tools/build_embed_python.py --check    # 只检查现有包是否含 Pillow
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "workbench_desktop" / "payload" / "python-embed.zip"
# 底座候选，按顺序取第一个「能当 zip 打开」的。
# 注意 workbench_desktop_build 下那个 python-3.12.10-embed-amd64.zip 是**残缺文件**
# （1333248 字节、没有 EOCD 尾记录，下载中断留下的），不能当底座——2026-11-28 踩到。
BASE_CANDIDATES = (
    TARGET,  # 现有包本身可当底座：它已经是完整解压过的 embed + 之前拷进去的东西
    ROOT / "workbench_desktop_build" / "python-3.12.10-embed-amd64.zip",
)
PTH_NAME = "python312._pth"
SITE_PACKAGES = "Lib/site-packages"
# 嵌入版 Python 一旦存在 ._pth 文件就进入**隔离模式**：sys.path 只由这个文件决定，
# 脚本所在目录不会被自动加进去，`python.exe server.py` 里 `import actions` 直接失败。
# 安装后的布局是 <安装目录>/python/python.exe + <安装目录>/workflow_console + <安装目录>/shared，
# 而 ._pth 里的相对路径是相对 **._pth 文件所在目录**（也就是 python/）解析的，
# 所以要写 ../workflow_console、../shared。2026-11-28 实测确认。
RUNTIME_PATHS = ("../workflow_console", "../shared")
# 启动链路必需的第三方包（server.py → video_qc/wechat_share → PIL）
REQUIRED_PACKAGES = ("PIL",)


def _copy_pillow(dest_site: Path) -> list[str]:
    """把本机 Pillow 拷进目标 site-packages，返回拷了哪些目录。"""
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise SystemExit(
            "本机没有 Pillow，无法构建嵌入式包。先跑：py -3.12 -m pip install pillow"
        )
    pil_dir = Path(PIL.__file__).parent
    source_site = pil_dir.parent
    dest_site.mkdir(parents=True, exist_ok=True)
    copied = []
    shutil.copytree(pil_dir, dest_site / "PIL", dirs_exist_ok=True)
    copied.append("PIL")
    # 元数据目录不是运行必需，但留着方便排查版本
    for pattern in ("pillow-*.dist-info", "Pillow-*.dist-info"):
        for p in source_site.glob(pattern):
            shutil.copytree(p, dest_site / p.name, dirs_exist_ok=True)
            copied.append(p.name)
    return copied


def _pick_base() -> Path:
    """挑一个真正可用的 zip 底座（能打开且含 python.exe）。"""
    tried = []
    for candidate in BASE_CANDIDATES:
        if not candidate.is_file():
            tried.append(f"{candidate.name}: 不存在")
            continue
        try:
            with zipfile.ZipFile(candidate) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile:
            tried.append(f"{candidate.name}: 不是完整 zip（可能下载中断）")
            continue
        if not {"python.exe", "pythonw.exe"} & names:
            tried.append(f"{candidate.name}: 缺 python.exe")
            continue
        return candidate
    raise SystemExit("找不到可用的 embed 底座：\n  " + "\n  ".join(tried))


def build() -> int:
    base_zip = _pick_base()
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(base_zip) as zf:
            zf.extractall(work)
        pth = work / PTH_NAME
        text = pth.read_text(encoding="utf-8") if pth.is_file() else "python312.zip\n.\n"
        # 逐行补齐：site-packages 和两个运行目录。缺任何一个都起不来。
        lines = [ln.strip() for ln in text.splitlines()]
        wanted = [SITE_PACKAGES, *RUNTIME_PATHS]
        missing = [w for w in wanted if w not in lines]
        if missing:
            # 插在 python312.zip 之后，保持「标准库 → 第三方 → 项目目录」的顺序
            insert_at = 1 if lines and lines[0].startswith("python312") else 0
            for offset, entry in enumerate(missing):
                lines.insert(insert_at + offset, entry)
            pth.write_text("\n".join(lines) + "\n", encoding="utf-8")
        copied = _copy_pillow(work / SITE_PACKAGES)
        if TARGET.exists():
            TARGET.unlink()
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in work.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(work).as_posix())
    size_mb = TARGET.stat().st_size / 1024 / 1024
    print(f"已生成 {TARGET.relative_to(ROOT)}（{size_mb:.1f} MB）")
    print(f"  底座：{base_zip.name}")
    print(f"  打入：{', '.join(copied)}")
    print(f"  {PTH_NAME} 含 {SITE_PACKAGES}")
    return 0


def check() -> int:
    """验证现有包能不能启动工作台——缺 Pillow 就直接判红。"""
    if not TARGET.is_file():
        print(f"[脏] 缺少 {TARGET.relative_to(ROOT)}")
        return 1
    with zipfile.ZipFile(TARGET) as zf:
        names = zf.namelist()
        pth = ""
        if PTH_NAME in names:
            pth = zf.read(PTH_NAME).decode("utf-8", "replace")
    problems = []
    for pkg in REQUIRED_PACKAGES:
        if not any(n.startswith(f"{SITE_PACKAGES}/{pkg}/") for n in names):
            problems.append(f"缺 {pkg}（server.py 顶层 import 依赖它，缺了整个工作台起不来）")
    pth_lines = [ln.strip() for ln in pth.splitlines()]
    if SITE_PACKAGES not in pth_lines:
        problems.append(f"{PTH_NAME} 里没有 {SITE_PACKAGES}，装进去也 import 不到")
    for entry in RUNTIME_PATHS:
        if entry not in pth_lines:
            problems.append(
                f"{PTH_NAME} 里没有 {entry}（嵌入版是隔离模式，不加就 import 不到项目模块）"
            )
    if not any(n in ("python.exe", "pythonw.exe") for n in names):
        problems.append("缺 python.exe / pythonw.exe")
    if problems:
        for item in problems:
            print(f"[脏] {item}")
        print("跑 py -3.12 tools/build_embed_python.py 重新生成")
        return 1
    size_mb = TARGET.stat().st_size / 1024 / 1024
    print(f"[OK] 嵌入式 Python 包可用（{size_mb:.1f} MB，含 {', '.join(REQUIRED_PACKAGES)}）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查，不生成")
    args = ap.parse_args()
    return check() if args.check else build()


if __name__ == "__main__":
    sys.exit(main())
