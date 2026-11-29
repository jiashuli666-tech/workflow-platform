#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""按真实安装布局验证：用安装包里那份嵌入式 Python 启动工作台。

为什么要有这个脚本
------------------
v1.0.5 发出去了才发现「所有人都装不上」。两个原因：
  1. 安装器引用了一个不存在的变量，默认选项必失败
  2. 装进去的嵌入式 Python 缺 Pillow，server.py 一启动就报错

而当时所有的「空机器验证」都是绿的 —— 因为它用的是**开发机上完整的 Python**，
不是包里那份嵌入版。缺 Pillow、`._pth` 路径没写对，这些只有真用包里那份才暴露。

这个脚本补的就是这一层：严格照安装器装完后的目录结构摆一遍，
只用包里的 python.exe 启动，缺东西立刻红。

它做的事
--------
1. 解压 payload/python-embed.zip 到 <临时>/python/
2. 复制 payload/workflow_console 和 payload/shared 到 <临时>/
3. 用 <临时>/python/python.exe 验 PIL / video_qc 能不能 import
4. 用它真启动 server.py，打 /api/health 看返回

用法：
    py -3.12 tools/check_real_install.py
    py -3.12 tools/check_real_install.py --keep    # 保留临时目录排查

退出码：0 通过；1 有问题。
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = ROOT / "workbench_desktop" / "payload"
PORT = 8913


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def wait_port(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="按真实安装布局验证嵌入式 Python")
    ap.add_argument("--keep", action="store_true", help="保留临时目录")
    ap.add_argument(
        "--embed",
        default="",
        help="改用指定的 python-embed.zip（用于变异验证：拿一个缺 Pillow 的包来测）",
    )
    args = ap.parse_args()

    embed = Path(args.embed) if args.embed else PAYLOAD / "python-embed.zip"
    if not embed.is_file():
        print(f"没有 {embed}\n先跑 py -3.12 tools/build_embed_python.py")
        return 1
    if not (PAYLOAD / "workflow_console").is_dir():
        print("payload 里没有 workflow_console，先跑 py -3.12 tools/release_check.py sync")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="real_install_"))
    print(f"模拟安装目录：{tmp}\n")
    bad = 0
    proc = None
    try:
        # 1) 解压嵌入式 Python（安装器就是这么做的）
        py_dir = tmp / "python"
        py_dir.mkdir()
        with zipfile.ZipFile(embed) as zf:
            zf.extractall(py_dir)
        missing = [n for n in ("python.exe", "pythonw.exe") if not (py_dir / n).is_file()]
        if missing:
            print(f"[1] [缺 ] 解压后没有 {missing}")
            bad += 1
        else:
            print("[1] [OK ] python.exe / pythonw.exe 都在")

        # 2) 照安装器布局复制代码
        shutil.copytree(
            PAYLOAD / "workflow_console", tmp / "workflow_console",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shared = PAYLOAD / "shared"
        if shared.is_dir():
            shutil.copytree(
                shared, tmp / "shared",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        print("[2] [OK ] workflow_console + shared 已按安装布局摆好")

        # 3) 只用包里那份 Python 验关键 import —— 这一步专门抓 Pillow / _pth
        print("\n[3] 用包里的 Python 验 import（缺 Pillow 这里就会炸）")
        probe = tmp / "workflow_console" / "_probe_real_install.py"
        probe.write_text(
            "import sys\n"
            "print('python:', sys.executable)\n"
            "try:\n"
            "    from PIL import Image\n"
            "    print('PIL: OK')\n"
            "except Exception as exc:\n"
            "    print('PIL: FAIL', exc); sys.exit(2)\n"
            "try:\n"
            "    import actions\n"
            "    print('actions: OK')\n"
            "except Exception as exc:\n"
            "    print('actions: FAIL（._pth 没写对？）', exc); sys.exit(3)\n"
            "try:\n"
            "    import video_qc\n"
            "    print('video_qc: OK')\n"
            "except Exception as exc:\n"
            "    print('video_qc: FAIL', exc); sys.exit(4)\n",
            encoding="utf-8",
        )
        res = subprocess.run(
            [str(py_dir / "python.exe"), probe.name],
            cwd=str(tmp / "workflow_console"),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180,
        )
        for line in (res.stdout or "").splitlines():
            print(f"    {line}")
        if res.returncode != 0:
            tail = (res.stderr or "").strip()[-400:]
            if tail:
                print(f"    stderr: {tail}")
            bad += 1
        else:
            print("    [OK ] 三个 import 都通")

        # 4) 真启动 server.py
        print("\n[4] 用包里的 Python 真启动 server.py")
        (tmp / "tmp").mkdir(exist_ok=True)
        env = {
            "WORKFLOW_PORT": str(PORT),
            "WORKFLOW_HOST": "127.0.0.1",
            "WORKFLOW_REQUIRE_AUTH": "0",
            "WORKFLOW_SANDBOX": "1",
            "SYSTEMROOT": r"C:\Windows",
            "TEMP": str(tmp / "tmp"),
            "TMP": str(tmp / "tmp"),
            "PATH": str(py_dir) + ";" + str(Path(sys.executable).parent),
        }
        proc = subprocess.Popen(
            [str(py_dir / "python.exe"), "server.py",
             "--host", "127.0.0.1", "--port", str(PORT)],
            cwd=str(tmp / "workflow_console"),
            env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        if wait_port(PORT, 30):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{PORT}/api/health", timeout=8
                ) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                py_ver = ((data.get("build") or {}).get("python") or "?")
                print(f"    [OK ] /api/health ok={data.get('ok')}  python={py_ver}")
                if not data.get("ok"):
                    bad += 1
            except Exception as exc:
                print(f"    [坏 ] 健康接口取不到：{exc}")
                bad += 1
        else:
            print("    [坏 ] 服务没起来（同事装完就是这个现象：双击没反应）")
            if proc.poll() is not None:
                print(f"          进程退出码 {proc.poll()}")
            bad += 1

        print("\n" + "=" * 56)
        if bad:
            print(f"失败：{bad} 项没过 —— 这个包装到同事机器上会起不来")
            return 1
        print("通过：用包里的嵌入式 Python 能正常启动工作台")
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        if not args.keep:
            time.sleep(0.4)
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print(f"临时目录保留在：{tmp}")


if __name__ == "__main__":
    raise SystemExit(main())
