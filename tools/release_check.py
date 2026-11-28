#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WorkFlow 工作台发布工具。

三个子命令：

    python tools/release_check.py check     # 只体检，不改任何文件
    python tools/release_check.py sync      # 源码 -> 安装器 payload（清垃圾、补缺失）
    python tools/release_check.py build     # 打包 EXE + 安装器 + 刷新更新清单

背景：payload 里的 workflow_console 是手工拷贝的旧快照，
曾出现「缺 wechat_share.py / world_style.py 导致装完起不来」的事故。
以后一律用本脚本同步，不要再手工复制。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import os
import py_compile
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "workflow_console"
PAYLOAD = ROOT / "workbench_desktop" / "payload" / "workflow_console"
PAYLOAD_DIR = ROOT / "workbench_desktop" / "payload"
BUILD = ROOT / "workbench_desktop_build"
DEVICE_BUILD = ROOT / "device_client_build"

# 不进安装包的东西
JUNK_PATTERNS = ("_ui_backup_", "__pycache__")
JUNK_FILES = ("$null",)
JUNK_SUFFIXES = (".pyc", ".bak", ".tmp", ".log")
# 只保留在源码、不进安装包的大件
IGNORE_DIRS = {"__pycache__", "_ui_backup_20261121_161431"}
IGNORE_GLOBS = ("_*.png", "_*.jpg", "_probe_login.html")
IGNORE_GLOBS = (*IGNORE_GLOBS, "_tmp_*")
# data/ 是运行期状态（账号、设备、任务），不能从开发机覆盖到安装目录
RUNTIME_DIR = "data"
RUNTIME_KEEP = {"models.json"}
# 这些文件在不同目标上本来就不一样，同步时保留目标版本
TARGET_SPECIFIC = {"config.json"}
# 运行期数据：源码里是开发机/生产机的真实内容，安装包里必须是空库。
# 2026-11-27 点点要求「别人装上是空的、没有我的剧」——projects.json 属于账号数据之外的
# 生产内容，之前没被 sync 拦住，打出来的包里能直接看到 7 个真实项目和 D 盘路径。
# 这里统一按「空数组」写入安装源，且不参与源码/payload 漂移比对。
RUNTIME_DATA_FILES = {"projects.json"}

LOCAL_MODULES_HINT = "顶层 import 里找不到对应 .py 文件"


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        # 仓库外的路径（比如测试用临时目录）直接给绝对路径，不要让体检本身崩掉
        return str(p)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ignored(name: str, is_dir: bool = False) -> bool:
    if is_dir and name in IGNORE_DIRS:
        return True
    if name in JUNK_FILES:
        return True
    if any(part in name for part in JUNK_PATTERNS):
        return True
    if ".bak" in name:
        return True
    if name.lower().endswith(JUNK_SUFFIXES):
        return True
    for g in IGNORE_GLOBS:
        if Path(name).match(g):
            return True
    return False


def skip_rel(r: Path) -> bool:
    """相对 workflow_console 的路径是否不参与同步。"""
    if any(part in IGNORE_DIRS for part in r.parts[:-1]):
        return True
    if ignored(r.name):
        return True
    if r.parts and r.parts[0] == RUNTIME_DIR and r.name not in RUNTIME_KEEP:
        return True
    return False


def local_module_problems(directory: Path) -> list[str]:
    """源码里 import 了自己人，但文件不存在 —— 安装后必崩的那类错误。"""
    problems = []
    py_files = [p for p in directory.glob("*.py")]
    have = {p.stem for p in py_files}
    # 目录形式的包（含 __init__.py）也算「自己人」，
    # 否则新加一个 executors/ 这样的包会被误报成「导入了不存在的模块」。
    have |= {p.name for p in directory.iterdir() if p.is_dir() and (p / "__init__.py").is_file()}
    for p in py_files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            problems.append(f"{p.name}: 语法错误 第 {exc.lineno} 行 {exc.msg}")
            continue
        for node in tree.body:  # 只看顶层 import
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if name in sys.stdlib_module_names or name in have:
                    continue
                if (directory / f"{name}.py").exists():
                    continue
                if name in THIRD_PARTY:
                    continue
                problems.append(f"{p.name}: 导入了不存在的模块 {name}")
    return problems


THIRD_PARTY = {"PIL", "numpy", "webview", "keyboard", "faster_whisper", "requests"}


def compile_all(directory: Path) -> list[str]:
    bad = []
    for p in directory.rglob("*.py"):
        if ignored(p.name) or "__pycache__" in p.parts:
            continue
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as exc:
            bad.append(f"{rel(p)}: {exc.msg.strip().splitlines()[-1]}")
    return bad


def cmd_check(allow_dirty: bool = False) -> int:
    print(f"源码目录 {rel(SRC)}")
    print(f"安装包目录 {rel(PAYLOAD)}\n")

    fail = 0
    print("[1] 语法检查")
    bad = compile_all(SRC)
    print("    OK" if not bad else "\n".join("    " + b for b in bad))
    fail += len(bad)

    print("\n[2] 缺失模块检查（源码）")
    probs = local_module_problems(SRC)
    print("    OK" if not probs else "\n".join("    " + b for b in probs))
    fail += len(probs)

    print("\n[3] 缺失模块检查（安装包 payload）")
    if not PAYLOAD.is_dir():
        print("    payload 不存在")
        fail += 1
    else:
        probs = local_module_problems(PAYLOAD)
        print("    OK" if not probs else "\n".join("    " + b for b in probs))
        fail += len(probs)

    print("\n[4] 源码 / payload 漂移")
    if PAYLOAD.is_dir():
        drift = []
        for p in SRC.rglob("*"):
            if p.is_dir() or "__pycache__" in p.parts:
                continue
            r = p.relative_to(SRC)
            if skip_rel(r):
                continue
            q = PAYLOAD / r
            if r.name in TARGET_SPECIFIC or r.name in RUNTIME_DATA_FILES:
                continue
            if not q.exists():
                drift.append(f"payload 缺文件: {r}")
            elif sha(p) != sha(q):
                drift.append(f"内容不一致: {r}")
        print("    OK" if not drift else "\n".join("    " + d for d in drift[:40]))
        if len(drift) > 40:
            print(f"    ... 还有 {len(drift) - 40} 条")
        fail += len(drift)

    print("\n[5] payload 垃圾文件")
    junk = []
    junk_bytes = 0
    if PAYLOAD.is_dir():
        for p in PAYLOAD.rglob("*"):
            if p.is_file() and ignored(p.name):
                junk.append(f"{p.relative_to(PAYLOAD)} ({p.stat().st_size // 1024} KB)")
                junk_bytes += p.stat().st_size
    print("    OK" if not junk else "\n".join("    " + j for j in junk))
    if junk:
        print(f"    合计 {len(junk)} 个，占 {junk_bytes / 1024 / 1024:.1f} MB")

    print("\n[6] 依赖声明")
    req = ROOT / "requirements.txt"
    print("    OK" if req.exists() else "    缺 requirements.txt（第三方依赖：PIL numpy webview keyboard faster_whisper）")

    print("\n[7] 版本管理")
    print("    OK" if (ROOT / ".git").exists() else "    不是 git 仓库，改动无法回滚")

    print("\n[8] 构建物新鲜度（安装包里的 exe 是不是最新代码）")
    stale = check_artifacts()
    if not stale:
        print("    OK")
    else:
        for line in stale:
            print(f"    {line}")

    print("\n[9] 批处理文件（必须 GBK + CRLF，且不许裸 python）")
    bad_bat = check_bat_encoding()
    if not bad_bat:
        print("    OK")
    else:
        for line in bad_bat:
            print(f"    {line}")
        fail += len(bad_bat)

    print("\n[10] 设备客户端更新链（代码改了但版本号没升，别人的客户端就收不到）")
    chain = check_client_update_chain()
    if not chain:
        print("    OK")
    else:
        for line in chain:
            print(f"    {line}")
        fail += len(chain)

    print("\n[11] 源码工作区是否干净（有未提交改动，打进包的就是半成品）")
    dirty = [] if allow_dirty else check_uncommitted_source()
    if allow_dirty:
        print("    已跳过（--allow-dirty）——包里的内容不对应任何一次提交，事后查不出来")
    elif not dirty:
        print("    OK")
    else:
        for line in dirty:
            print(f"    {line}")
        fail += len(dirty)

    print("\n[12] 安装器安装源（不许指回 workbench_package 那种旧快照）")
    installer = check_installer_source()
    if not installer:
        print("    OK")
    else:
        for line in installer:
            print(f"    {line}")
        fail += len(installer)

    print("\n[13] 源码换行符（整篇 CRLF 会让 diff 变成整文件重写）")
    crlf = check_py_line_endings()
    if not crlf:
        print("    OK")
    else:
        for line in crlf:
            print(f"    {line}")
        fail += len(crlf)

    print("\n[14] 桌面快捷方式（只提醒，不阻塞发版）")
    desk = check_desktop_shortcuts()
    if not desk:
        print("    OK")
    else:
        for line in desk:
            print(f"    {line}")

    print("\n[15] 安装包里的真凭据（账号 / 会话令牌 / 设备令牌，一个都不能有）")
    secrets_found = check_payload_secrets()
    if not secrets_found:
        print("    OK")
    else:
        for line in secrets_found:
            print(f"    {line}")
        fail += len(secrets_found)

    print("\n[16] 提示词包（提资产 / 分镜的 6 份，manifest 与文件必须一致）")
    drift_block, drift_notes = check_prompt_package()
    if not drift_block:
        print("    OK")
    else:
        for line in drift_block:
            print(f"    {line}")
        fail += len(drift_block)
    for line in drift_notes:
        print(f"    {line}")

    print("\n[17] 嵌入式 Python 包（安装器用它启动工作台，缺 Pillow 会起不来）")
    embed_ok, embed_lines = check_embed_python()
    if embed_ok:
        print("    OK")
    else:
        for line in embed_lines:
            print(f"    {line}")
        fail += 1

    print(f"\n=== 共 {fail} 个阻塞项 ===")
    return 1 if fail else 0


def check_embed_python() -> tuple[bool, list[str]]:
    """安装器自带的嵌入式 Python 能不能启动工作台。

    为什么要有这条
    --------------
    安装器默认选「自动下载嵌入式 Python」，装完用它跑 server.py。
    官方 embed 包是裸解释器、没有 Pillow，而 server.py 顶层 `import video_qc`、
    video_qc 顶层 `from PIL import Image` —— 装完双击没反应，日志里是
    `ModuleNotFoundError: No module named 'PIL'`。2026-11-28 真机安装踩到。

    另一个更早的坑：安装器里写的 EMBEDDED_PYTHON_URL 从来没定义过，
    所以那个「自动下载」分支对任何人都是必失败。现在改成用包内自带的 zip。

    这条检查只看 zip 里有没有 Pillow 和 python312._pth 里的搜索路径，
    不实际启动（体检要快）；启动验证在 tools/build_embed_python.py 里做。
    """
    import zipfile as _zipfile

    target = ROOT / "workbench_desktop" / "payload" / "python-embed.zip"
    if not target.is_file():
        return False, [
            f"缺少 {rel(target)}（安装器无法启动工作台）",
            "跑 py -3.12 tools/build_embed_python.py 生成",
        ]
    try:
        with _zipfile.ZipFile(target) as zf:
            names = zf.namelist()
            pth = ""
            if "python312._pth" in names:
                pth = zf.read("python312._pth").decode("utf-8", "replace")
    except Exception as exc:
        return False, [f"{rel(target)} 不是完整 zip：{exc}"]

    problems: list[str] = []
    if not any(n.startswith("Lib/site-packages/PIL/") for n in names):
        problems.append(
            "包内没有 Pillow（server.py → video_qc → PIL，缺了整个工作台起不来）"
        )
    if "Lib/site-packages" not in pth:
        problems.append("python312._pth 里没有 Lib/site-packages，装进去也 import 不到")
    if not {"python.exe", "pythonw.exe"} & set(names):
        problems.append("缺少 python.exe / pythonw.exe")
    if problems:
        problems.append("跑 py -3.12 tools/build_embed_python.py 重新生成")
    return (not problems), problems


# 中文 Windows 的 cmd 按 GBK(cp936) 解析批处理。UTF-8 的中文注释会被当成乱码命令执行，
# 脚本在干正事之前就崩了，现象就是「双击图标没反应」——已经踩过一次。
# 这里把它变成阻塞项：谁再存成 UTF-8，发版直接卡住。
#
# 另一个同源坑：bat 里写裸 `python` / `pythonw`。PATH 上的那个常常是 WindowsApps 空壳，
# 命中后不报错、静默失败，用户看到的同样是「双击没反应」。必须写 Python312 的具体路径。
BAT_DIRS = ("workflow_console", "device_client", "workbench_desktop", "shared")
BAT_SKIP = {"__pycache__", "payload", "archives", "build", "dist"}
BARE_PY = re.compile(r"(?i)(?<![\w\\/.\-])pythonw?(?![\w.])")
BAT_COMMENT = re.compile(r"(?i)^(rem(\s|$)|::)")
BAT_ECHO = re.compile(r"(?i)^@?echo(\s|$)")


def _bare_python_hits(text: str) -> list[tuple[int, str]]:
    """找出 bat 里直接调用 python/pythonw 的行（排除 %变量% 引用、注释、echo）。"""
    hits: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or BAT_COMMENT.match(stripped) or BAT_ECHO.match(stripped):
            continue
        cleaned = re.sub(r"%[^%]+%", "", stripped)  # %PYTHONW% 这类变量不算裸调用
        if BARE_PY.search(cleaned):
            hits.append((lineno, stripped))
    return hits


def check_bat_encoding() -> list[str]:
    problems: list[str] = []
    for folder in BAT_DIRS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.suffix.lower() not in {".bat", ".cmd"} or not path.is_file():
                continue
            if any(part in BAT_SKIP for part in path.parts):
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            rel = path.relative_to(ROOT)
            text = None
            for enc in ("utf-8-sig", "gbk", "latin-1"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue

            is_ascii = True
            try:
                raw.decode("ascii")
            except UnicodeDecodeError:
                is_ascii = False

            if raw.startswith(b"\xef\xbb\xbf"):
                problems.append(f"{rel}: 带 UTF-8 BOM，cmd 会把 BOM 当命令，必崩")
            elif not is_ascii:
                try:
                    utf8_text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    utf8_text = None
                # 合法 UTF-8 且有中文 → cmd 按 GBK 解析会崩
                if utf8_text and any("\u4e00" <= ch <= "\u9fff" for ch in utf8_text):
                    problems.append(f"{rel}: UTF-8 中文，cmd 按 GBK 解析会崩（存成 GBK/cp936）")

            if b"\r\n" not in raw:
                problems.append(f"{rel}: 只有 LF 换行，cmd 的 if(...) 块会解析错（改 CRLF）")

            if text:
                for lineno, line in _bare_python_hits(text):
                    problems.append(
                        f"{rel}:{lineno}: 裸 python/pythonw（PATH 上可能是 WindowsApps 空壳，"
                        f"会静默失败），改用 Python312 具体路径：{line}"
                    )
    return problems


# exe -> 它真正打包进去的源码目录。只有这些目录变了，才需要重打这个 exe。
# 桌面壳和安装器都会把整个 workflow_console 打进 payload，所以两者都要算。
# 设备客户端是独立小工具，跟工作台前端、流水线毫无关系——以前不区分，
# 前端改一行它也报"落后"，纯属噪音。
ARTIFACTS = (
    ("workbench_desktop_build", "WorkFlowWorkbench.exe", ("workbench_desktop", "workflow_console")),
    ("workbench_desktop_build", "WorkFlowWorkbenchSetup.exe", ("workbench_desktop", "workflow_console")),
    ("device_client_build", "WorkFlowDeviceClient.exe", ("device_client",)),
)


def _newest_mtime(root: Path) -> tuple[float, Path | None]:
    """目录里最新的源码文件时间。跳过构建产物和缓存。"""
    best: tuple[float, Path | None] = (0.0, None)
    # 运行时状态（shell.json、devices.json 这类程序自己会改写的文件）不能算源码改动，
    # 否则每开一次桌面壳，所有 exe 都会被判成"落后"
    skip = {
        "__pycache__", "payload", "build", "dist", "tests", "archives", "logs", "tools",
        "_C盘数据", "data", "exports", "device_client_build", "workbench_package",
        "workbench_package_clean", "device_agent_bundle", "_pathfix_backup",
        "workbench_desktop_build",
    }
    skip_names = {"shell.json", "devices.json", "style_presets.json", "storyboard_learning.json",
                  "accounts.json", "flow_jobs.json", "sessions.json"}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in skip for part in path.parts):
            continue
        if path.name in skip_names:
            continue
        if path.suffix.lower() not in {".py", ".js", ".html", ".css", ".json"}:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime > best[0]:
            best = (mtime, path)
    return best


def check_client_update_chain() -> list[str]:
    """设备客户端代码改了、版本号没升，别人的客户端就永远收不到更新。

    客户端判断更新的条件是 `latest_version > 本地版本`。所以只要版本号不变，
    代码改了也白改——服务端明明返回了新代码，客户端看版本号一样就跳过。
    今晚真实撞到：device_agent.py / client_app.py 改了好几轮，version.json 还停在 1.0.2。

    判断依据是构建时写下的 version_stamp.json：记着「上次打包时用的是哪个版本号、
    代码指纹是多少」。现在代码指纹变了、版本号却没变，就是断了更新链。
    """
    try:
        import sys as _sys

        _sys.path.insert(0, str(ROOT / "workflow_console"))
        import client_package  # noqa: E402
    except Exception as exc:
        return [f"读不到客户端打包模块，跳过这项检查：{exc}"]

    stamp_path = ROOT / "device_client_build" / "version_stamp.json"
    if not stamp_path.is_file():
        return []  # 还没打过包，没有基准可比

    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
        current_version = str(client_package._version_info().get("version") or "")
        current_sha = hashlib.sha256(client_package.code_zip()).hexdigest()
    except Exception as exc:
        return [f"更新链检查出错：{exc}"]

    old_version = str(stamp.get("version") or "")
    old_sha = str(stamp.get("code_sha256") or "")
    if current_sha == old_sha:
        return []  # 代码没变，没事
    if current_version != old_version:
        return []  # 代码变了、版本号也升了，正常
    # 自动算下一个版本号，别写死（写死会给出「还是 1.0.3，请升到 1.0.3」这种废话）
    parts = current_version.split(".")
    try:
        nxt = ".".join(parts[:2] + [str(int(parts[2]) + 1)]) if len(parts) == 3 else "1.0.1"
    except (ValueError, IndexError):
        nxt = "1.0.1"
    return [
        f"device_client 代码改过，但 version.json 还是 {current_version}，"
        f"别人的客户端不会更新（把版本号改成 {nxt}）"
    ]


def check_uncommitted_source() -> list[str]:
    """源码目录里有未提交改动：打出来的包里就是「半成品」。

    payload 是从工作区直接复制的，根本不看 git。所以只要有人正在改文件，
    打包就会把那一刻的中间状态装进安装包——而且体检、单元测试、冒烟全绿，
    因为它们看的是同一份工作区，谁都不知道包里是什么。

    这个坑真实踩过：九个人共用一个目录，打包时另一个人正在改 accounts.py。

    只查会被打进 payload 的目录。tools/ 和文档改了不影响包，不拦。
    """
    if not (ROOT / ".git").exists():
        return []
    dirs = ["workflow_console", "workbench_desktop", "device_client", "shared"]
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain", "--", *dirs],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
    except Exception:
        return []
    out = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
    if not out:
        return []
    lines = [f"{ln[:2].strip() or '??'} {ln[3:]}（未提交）" for ln in out[:20]]
    if len(out) > 20:
        lines.append(f"... 还有 {len(out) - 20} 个")
    lines.append(
        "先提交（git commit -m \"...\" -- 文件）再打包；确实要用当前状态出包，"
        "确认后加 --allow-dirty"
    )
    return lines


def check_installer_source() -> list[str]:
    """安装器的安装源必须是 sync 出来的 payload，不能是任何旧快照目录。

    2026-11-27 查出来的：`setup_dialog.py` 源码态把 PAYLOAD_DIR 指向
    `ROOT.parent / "workbench_package"`——那是几周前的旧快照，里面还是
    带安全漏洞的老代码。源码态直接跑安装器，装出来的就是有洞的版本；
    打包成 exe 走 frozen 分支反而是对的，所以这个坑一直没暴露。

    这里不靠字符串搜索（注释里也会提到目录名），而是直接 AST 解析那一行赋值，
    确认它指向 ROOT / "payload"。
    """
    path = ROOT / "workbench_desktop" / "setup_dialog.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError as exc:
        return [f"setup_dialog.py 语法错误，解析不了安装源：{exc}"]

    def is_root_payload(node) -> bool:
        # ROOT / "payload"
        return (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Div)
            and isinstance(node.left, ast.Name)
            and node.left.id == "ROOT"
            and isinstance(node.right, ast.Constant)
            and str(node.right.value).lower() == "payload"
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "PAYLOAD_DIR" in names:
                if is_root_payload(node.value):
                    return []
                shown = ast.unparse(node.value) if hasattr(ast, "unparse") else "?"
                return [
                    f"setup_dialog.py: PAYLOAD_DIR = {shown}，"
                    f"安装源必须写成 ROOT / \"payload\"（旧快照目录里的代码是过期的）"
                ]
    return ["setup_dialog.py: 找不到 PAYLOAD_DIR 赋值，安装源无法确认"]


def check_py_line_endings() -> list[str]:
    """Python 源码被整篇改成 CRLF：git 会把 diff 变成整文件重写。

    2026-11-27 一晚踩了两次：一次 srt_check.py（326 行变更实际只改 4 行），
    一次 test_proxy_loopback.py（322 行）。根因是 Python 文本模式写文件时
    `\\n` 会被自动转成 `\\r\\n`——这不是谁粗心，是默认行为，靠约定防不住。

    只报「回归」：仓库里本来就有 7 个文件整篇 CRLF，那是历史遗留，不逼大家
    现在去重写（重写本身又是一次整文件变更）。所以判据是——HEAD 里是 LF，
    工作区变成整篇 CRLF，才算这次改动引入的问题。
    """
    if not (ROOT / ".git").exists():
        return []
    dirs = ["workflow_console", "workbench_desktop", "device_client", "shared", "tools", "tests"]
    problems: list[str] = []
    for folder in dirs:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts or "payload" in path.parts:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            crlf = raw.count(b"\r\n")
            lf_only = raw.count(b"\n") - crlf
            if not crlf or lf_only:
                continue  # 不是整篇 CRLF
            rel_path = path.relative_to(ROOT).as_posix()
            try:
                old = subprocess.run(
                    ["git", "show", f"HEAD:{rel_path}"],
                    cwd=str(ROOT), capture_output=True, timeout=20,
                ).stdout
            except Exception:
                continue
            if not old:
                continue  # 新文件，没有基准
            old_crlf = old.count(b"\r\n")
            old_lf_only = old.count(b"\n") - old_crlf
            if old_lf_only and not old_crlf:
                problems.append(
                    f"{rel_path}: 原来只有 LF，现在整篇变成 CRLF"
                    f"（{crlf} 行全变，diff 没法 review）——用 newline='\\n' 写文件"
                )
    return problems


def check_desktop_shortcuts() -> list[str]:
    """桌面快捷方式丢了/指错了。只报警，不阻塞发版。

    这三个图标在桌面上、不在 git 里，今晚「工作流总控台」丢过两次，
    每次都要等人发现再手工重建。图标坏了不影响安装包内容，所以不算阻塞项；
    但它直接影响用户「点一下能不能打开」，值得每次都看一眼。

    真正的检查逻辑在 tools/desktop_shortcuts.py，这里只是调用它。
    """
    if sys.platform != "win32":
        return []
    try:
        import contextlib
        import io

        sys.path.insert(0, str(ROOT / "tools"))
        import desktop_shortcuts as ds

        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bad = ds.check(shell, ds.desktop_dir())
        if not bad:
            return []
        lines = [ln.strip() for ln in buf.getvalue().splitlines() if ln.strip()]
        return lines + ["修：py -3.12 tools/desktop_shortcuts.py fix"]
    except Exception:
        # 没装 pywin32、或者读不到桌面，跳过这项，别把体检搞挂
        return []


def check_prompt_package() -> tuple[list[str], list[str]]:
    """提资产 / 分镜的 6 份提示词：manifest 与包内文件必须一致。

    为什么要有这条
    --------------
    这 6 份提示词原来是「只存在开发机外部目录」，安装包里一份都没有，
    同事装上点「提资产」直接 FileNotFoundError。现在改成仓库内
    `workflow_console/prompts/` 随包发布，manifest.json 记着来源、字节数、
    sha256 前 16 位。

    两个要防的：
    1. 换了文件忘了改 manifest（或者反过来）→ 阻塞，包里的东西和记录对不上
    2. 只在开发机外部副本上改、没同步进仓库 → 只提醒不阻塞。
       这条最容易发生，也最阴：老板这台变聪明了，同事那台还是旧的。
    """
    prompts_dir = SRC / "prompts"
    manifest = prompts_dir / "manifest.json"
    if not manifest.is_file():
        return ["workflow_console/prompts/manifest.json 不存在：提示词包没随仓库走"], []

    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"manifest.json 读不出来：{exc}"], []

    items = data.get("prompts") or []
    if not items:
        return ["manifest.json 里没有 prompts 条目"], []

    blocking: list[str] = []
    notes: list[str] = []
    for item in items:
        key = str(item.get("key") or "?")
        rel_path = str(item.get("file") or "")
        bundled = prompts_dir / rel_path
        if not rel_path or not bundled.is_file():
            blocking.append(f"{key}: 包内文件缺失 prompts/{rel_path}")
            continue
        raw = bundled.read_bytes()
        want_size = item.get("bytes")
        want_sha = str(item.get("sha256") or "")
        got_sha = hashlib.sha256(raw).hexdigest()[:16]
        if want_size is not None and int(want_size) != len(raw):
            blocking.append(
                f"{key}: 字节数对不上（manifest {want_size} / 实际 {len(raw)}）"
                "——换文件后要更新 manifest.json"
            )
        elif want_sha and want_sha != got_sha:
            blocking.append(
                f"{key}: sha256 对不上（manifest {want_sha} / 实际 {got_sha}）"
                "——换文件后要更新 manifest.json"
            )
        # 开发机外部副本是否更新过（只提醒）
        src_root = data.get("source_root")
        if src_root and rel_path:
            external = Path(src_root) / rel_path
            try:
                if external.is_file() and external.read_bytes() != raw:
                    notes.append(
                        f"提醒：外部副本与包内不一致（{key}）——"
                        "如果刚改的是 manju_workspace 那份，记得同步进 prompts/ 并更新 manifest"
                    )
            except OSError:
                pass
    return blocking, notes


def check_payload_secrets() -> list[str]:
    """安装包里绝对不能有真凭据。

    2026-11-27 查出来：payload/workflow_console/data/ 里躺着一整个
    accounts.json（真实账号 + 明文手机号）、sessions.json（14 条未过期的
    登录令牌，全部在线上有效）、device_agent_token.txt（设备令牌）。
    它们跟着 `--add-data payload` 被打进安装包——谁拿到安装包，谁就能
    直接拿会话令牌登进工作台。

    根本原因是 sync 的孤儿清理对 data/ 一路放行，旧文件永远不删。
    这里再加一道阻塞项，就算哪天清理逻辑又写错，也出不了包。
    """
    if not PAYLOAD.is_dir():
        return []
    forbidden = {
        "accounts.json", "accounts.json.bak", "sessions.json",
        "device_agent_token.txt", "devices.json", "flow_jobs.json",
    }
    problems: list[str] = []
    for p in PAYLOAD.rglob("*"):
        if not p.is_file():
            continue
        if p.name not in forbidden:
            continue
        rel = p.relative_to(PAYLOAD)
        problems.append(
            f"{rel}: 安装包里带着运行时凭据（{p.stat().st_size} 字节），必须删掉再打包"
        )
    return problems


def _age_text(seconds: float) -> str:
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} 小时"
    return f"{seconds / 86400:.1f} 天"


def check_artifacts() -> list[str]:
    """逐个 exe 对比它的构建时间和它自己那部分源码的最新改动时间。

    只报告，不计入阻塞项：开发期天天如此，真要出包时 build 会重新打包。
    但只要落后，就说明「现在这个安装包装的不是最新代码」——这条以前没人查得出来。
    按 exe 分开算，是为了不误报：改前端不该让设备客户端显示"落后"。
    """
    import time as _time

    lines: list[str] = []

    for folder, exe_name, src_dirs in ARTIFACTS:
        exe = ROOT / folder / exe_name
        if not exe.exists():
            lines.append(f"{exe_name}: 尚未构建（{folder} 下没有这个文件）")
            continue

        code_mtime, code_file = 0.0, None
        for src_dir in src_dirs:
            mtime, path = _newest_mtime(ROOT / src_dir)
            if mtime > code_mtime:
                code_mtime, code_file = mtime, path

        exe_mtime = exe.stat().st_mtime
        built = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(exe_mtime))
        if code_mtime > exe_mtime + 60:
            gap = _age_text(code_mtime - exe_mtime)
            name = code_file.relative_to(ROOT) if code_file else "源码"
            code_when = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(code_mtime))
            lines.append(
                f"{exe_name}: 落后 {gap}（建于 {built}，之后 {name} 改到 {code_when}）"
                f" —— 装这个包得不到最新代码"
            )
        else:
            lines.append(f"{exe_name}: 最新（建于 {built}）")

    # payload 里那份 exe 必须和 build 出来的是同一个，否则安装包塞的是旧壳
    payload_exe = ROOT / "workbench_desktop" / "payload" / "WorkFlowWorkbench.exe"
    build_exe = ROOT / "workbench_desktop_build" / "WorkFlowWorkbench.exe"
    if payload_exe.exists() and build_exe.exists():
        if sha(payload_exe) != sha(build_exe):
            lines.append("payload 里的 WorkFlowWorkbench.exe 和构建目录的不是同一个文件")
    return lines


def cmd_sync() -> int:
    if not SRC.is_dir():
        print("找不到源码目录")
        return 1
    PAYLOAD.mkdir(parents=True, exist_ok=True)

    added = updated = removed = 0
    for p in SRC.rglob("*"):
        if p.is_dir() or "__pycache__" in p.parts:
            continue
        r = p.relative_to(SRC)
        if skip_rel(r) or r.name in TARGET_SPECIFIC or r.name in RUNTIME_DATA_FILES:
            continue
        q = PAYLOAD / r
        q.parent.mkdir(parents=True, exist_ok=True)
        if not q.exists():
            shutil.copy2(p, q)
            added += 1
        elif sha(p) != sha(q):
            shutil.copy2(p, q)
            updated += 1

    for p in list(PAYLOAD.rglob("*")):
        if p.is_file() and ignored(p.name):
            p.unlink()
            removed += 1

    # 安装源的项目卡一律是空库：别人装上是干净的工作台，看不到开发机的真实剧目。
    # 只写空数组、不删文件——程序启动时如果没有 projects.json 也能跑，但留着空文件
    # 语义更明确，也方便用户第一次建项目时直接落盘。
    target_projects = PAYLOAD / "projects.json"
    target_projects.parent.mkdir(parents=True, exist_ok=True)
    empty_bank = "[]\n"
    try:
        current = (
            target_projects.read_text(encoding="utf-8")
            if target_projects.is_file()
            else ""
        )
    except Exception:
        current = ""
    if current != empty_bank:
        target_projects.write_text(empty_bank, encoding="utf-8")
        updated += 1

    # 清掉源码里已经不存在的文件。只删垃圾是不够的：源码删掉某个模块或脚本后，
    # payload 里那份会一直留着，跟着打进安装包——装出来的东西跟源码对不上，
    # 而且像废弃的 UTF-8 .bat 这种残留还会误导人。运行期状态和本机专属配置除外。
    keep = set()
    for p in SRC.rglob("*"):
        if p.is_dir() or "__pycache__" in p.parts:
            continue
        r = p.relative_to(SRC)
        if skip_rel(r):
            continue
        keep.add(r)

    orphans = 0
    for p in list(PAYLOAD.rglob("*")):
        if not p.is_file():
            continue
        r = p.relative_to(PAYLOAD)
        if r in keep:
            continue
        if r.parts and r.parts[0] == RUNTIME_DIR:
            # data/ 是运行时状态，永远不该进安装包。
            # 以前这里直接 continue，导致旧的 accounts.json / sessions.json /
            # device_agent_token.txt 一直躺在 payload 里，跟着打进安装包——
            # 那里面有真实账号、未过期的登录令牌和设备令牌（2026-11-27 查出）。
            # 只有 models.json 是例外：新装机器需要一个默认模型清单。
            if p.name in RUNTIME_KEEP:
                continue
            p.unlink()
            orphans += 1
            continue
        if p.name in TARGET_SPECIFIC or p.name in RUNTIME_KEEP:
            continue
        if ignored(p.name):
            continue
        p.unlink()
        orphans += 1
    if orphans:
        print(f"清理源码已删除的残留文件：{orphans} 个")

    print(f"同步完成：新增 {added}，更新 {updated}，清理垃圾 {removed}")

    # shared/ 必须一起进 payload。
    # 2026-11-27 查出来：安装器只复制 payload/workflow_console，shared/ 从来没装过，
    # 而 config.SAFE_WRITE = 安装目录/shared/safe_write.py 是「必需项」——
    # 同事装上后自检直接红，而且流水线写文档会静默失败（_safe_write 调它）。
    shared_src = ROOT / "shared"
    if shared_src.is_dir():
        shared_dst = PAYLOAD_DIR / "shared"
        shared_dst.mkdir(parents=True, exist_ok=True)
        n = 0
        for p in shared_src.rglob("*"):
            if not p.is_file() or "__pycache__" in p.parts:
                continue
            rel = p.relative_to(shared_src)
            q = shared_dst / rel
            q.parent.mkdir(parents=True, exist_ok=True)
            if not q.exists() or sha(p) != sha(q):
                shutil.copy2(p, q)
                n += 1
        print(f"shared/ 已同步：{n} 个文件更新")

    probs = local_module_problems(PAYLOAD)
    if probs:
        print("同步后仍有问题：")
        for b in probs:
            print("  " + b)
        return 1
    print("payload 自检通过，可以打包")
    return 0


def cmd_build() -> int:
    py = sys.executable
    icon = ROOT / "workbench_desktop" / "icon.ico"
    steps = [
        (
            "桌面壳 EXE",
            ROOT / "workbench_desktop",
            [
                py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "WorkFlowWorkbench", "--icon", str(icon),
                "--distpath", str(BUILD), "--workpath", str(BUILD / "build"),
                "--specpath", str(BUILD),
                "--collect-all", "webview", "--collect-all", "keyboard",
                "desktop_shell.py",
            ],
        ),
        (
            "安装器 EXE",
            ROOT / "workbench_desktop",
            [
                py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "WorkFlowWorkbenchSetup", "--icon", str(icon),
                "--distpath", str(BUILD), "--workpath", str(BUILD / "build"),
                "--specpath", str(BUILD),
                "--add-data", f"{PAYLOAD_DIR};payload",
                "--add-data", f"{BUILD / 'WorkFlowWorkbench.exe'};.",
                "setup_dialog.py",
            ],
        ),
        (
            # 给别的电脑连这台工作台用的客户端。以前从来不在这里打，
            # 结果它永远停在某个旧日期，体检一直报"落后"。
            "设备客户端 EXE",
            ROOT / "device_client",
            [
                py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "WorkFlowDeviceClient", "--icon", str(icon),
                "--distpath", str(DEVICE_BUILD), "--workpath", str(DEVICE_BUILD / "build"),
                "--specpath", str(DEVICE_BUILD),
                "--add-data", f"{ROOT / 'device_client' / 'config.json'};.",
                "--add-data", f"{ROOT / 'device_client' / 'version.json'};.",
                "client_app.py",
            ],
        ),
    ]
    # 先把新 EXE 放进 payload，安装器里带的那份才不是旧的
    shell = BUILD / "WorkFlowWorkbench.exe"
    for title, cwd, argv in steps:
        print(f"\n>>> {title}")
        rc = subprocess.call(argv, cwd=str(cwd))
        if rc != 0:
            print(f"{title} 打包失败，退出码 {rc}")
            return rc
        if title == "桌面壳 EXE":
            shutil.copy2(shell, PAYLOAD_DIR / "WorkFlowWorkbench.exe")
            print("    已同步到 payload")

    # 记下这次打包用的版本号和客户端代码指纹。下次体检靠它判断
    # 「代码改了但版本号没升」——那种情况别人的客户端永远收不到更新。
    try:
        sys.path.insert(0, str(ROOT / "workflow_console"))
        import client_package

        stamp = {
            "version": client_package._version_info().get("version"),
            "code_sha256": hashlib.sha256(client_package.code_zip()).hexdigest(),
            "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        (DEVICE_BUILD / "version_stamp.json").write_text(
            json.dumps(stamp, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as exc:
        print(f"    警告：没写下更新链基准（{exc}），下次体检会跳过这一项")

    manifest = BUILD / "workbench_manifest.json"
    data = {}
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
    setup = BUILD / "WorkFlowWorkbenchSetup.exe"
    data.update(
        {
            "ok": True,
            "released_at": time.strftime("%Y-%m-%d"),
            "shell_sha256": sha(shell),
            "shell_size": shell.stat().st_size,
            "setup_sha256": sha(setup),
            "setup_size": setup.stat().st_size,
            "shell_url": "/api/device/workbench_shell",
            "setup_url": "/api/device/workbench_setup",
        }
    )
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n更新清单已刷新，版本 {data.get('latest_version')} 发布时间 {data['released_at']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="WorkFlow 发布工具")
    ap.add_argument("cmd", choices=["check", "sync", "build"])
    ap.add_argument(
        "--allow-dirty", action="store_true",
        help="工作区有未提交改动也放行（包里的内容不对应任何提交，慎用）",
    )
    args = ap.parse_args()
    if args.cmd == "check":
        return cmd_check(allow_dirty=args.allow_dirty)
    return {"sync": cmd_sync, "build": cmd_build}[args.cmd]()


if __name__ == "__main__":
    raise SystemExit(main())
