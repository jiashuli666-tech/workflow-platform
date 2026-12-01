#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""搭一个隔离的「新同事沙箱」实例，给验收用（Grok 任务 A 第 0 步）。

为什么有这个脚本
----------------
验收「新同事第一次用」需要装好的安装布局 + 空库 + 独立端口。
直接双击安装器会和 8898 上的开发服务抢端口，而且 payload 里的
config.json 指向开发机的真实业务目录——不改就写到点点的真实数据里。

这个脚本把 check_real_install.py（release_flow 第 6b 步）的布局逻辑
变成「保持运行」的模式：

  1. 解压 payload/python-embed.zip 到 <沙箱>/python/
  2. 复制 payload/workflow_console + payload/shared（真实安装布局）
  3. config.json 的 paths 全部指向沙箱内目录（业务数据零接触）
  4. data/ 清成空库（只留 models.json）——同事装上就是空的
  5. 用包里那份嵌入式 Python 起服务，端口默认 8897（绝不碰 8898）
  6. /api/health 200 后打印地址、PID、怎么停

用法
----
    py -3.12 tools/sandbox_install.py                # 起一个沙箱（默认 8897）
    py -3.12 tools/sandbox_install.py --port 8899    # 指定端口
    py -3.12 tools/sandbox_install.py --stop        # 停掉最近一个沙箱
    py -3.12 tools/sandbox_install.py --list        # 看现存沙箱

安全边界
--------
- 只读 payload，不写开发机业务目录（paths 全部重定向进沙箱）
- WORKFLOW_SANDBOX=1：寒霜库路径被替换成占位目录，物理隔离
- 端口冲突时自动换下一个，不会去抢 8898
"""
from __future__ import annotations

import argparse
import json
import os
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
SANDBOX_ROOT = Path(os.environ.get("TEMP", os.environ.get("TMP", "/tmp"))) / "wf_sandbox"
MARKER = "sandbox.json"
# 绝不允许沙箱用的端口：8898 是开发服务，8897 是云端后台
FORBIDDEN_PORTS = {8898, 8897}


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(requested: int) -> int:
    if requested not in FORBIDDEN_PORTS and port_free(requested):
        return requested
    port = 8899
    while port < 8999:
        if port not in FORBIDDEN_PORTS and port_free(port):
            return port
        port += 1
    raise SystemExit("8899-8998 之间找不到空闲端口")


def wait_health(port: int, timeout: float) -> dict | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                if r.status == 200:
                    return json.loads(r.read().decode())
        except Exception:
            time.sleep(1)
    return None


def setup_sandbox(target: Path) -> None:
    embed = PAYLOAD / "python-embed.zip"
    if not embed.is_file():
        raise SystemExit(f"没有 {embed}，先跑 py -3.12 tools/build_embed_python.py")
    if not (PAYLOAD / "workflow_console").is_dir():
        raise SystemExit("payload 里没有 workflow_console，先跑 py -3.12 tools/release_check.py sync")

    py_dir = target / "python"
    py_dir.mkdir(parents=True)
    with zipfile.ZipFile(embed) as zf:
        zf.extractall(py_dir)

    shutil.copytree(
        PAYLOAD / "workflow_console", target / "workflow_console",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if (PAYLOAD / "shared").is_dir():
        shutil.copytree(
            PAYLOAD / "shared", target / "shared",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

    # paths 全部指向沙箱内（业务数据零接触）
    cfg_path = target / "workflow_console" / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    p = cfg["paths"]
    biz = target / "biz"
    for name in ("workspace", "manju", "jianying", "highlight", "deepseek"):
        (biz / name).mkdir(parents=True, exist_ok=True)
        p[name] = str(biz / name)
    p["projects"] = str(target / "workflow_console" / "projects.json")
    p["threads"] = str(target / "workflow_console" / "data" / "threads")
    p["log"] = str(target / "logs" / "workflow_console.log")
    p["action_log"] = str(target / "logs" / "agent_actions.jsonl")
    for name in ("hanshuang_db", "hanshuang_app", "jianying_drafts"):
        if name in p:
            p[name] = str(target / "sandbox_disabled" / name)
    if "safe_write" in p and not Path(p["safe_write"]).is_file():
        p["safe_write"] = str(ROOT / "shared" / "safe_write.py")
    if "workflows" in p:
        p["workflows"] = str(target / "workflow_console" / "workflows.json")
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # data/ 清成空库（同事装上就是空的），只留 models.json
    data_dir = target / "workflow_console" / "data"
    for f in list(data_dir.glob("*.json")):
        if f.name != "models.json":
            f.unlink()
    if (target / "workflow_console" / "projects.json").is_file():
        (target / "workflow_console" / "projects.json").unlink()
    (target / "logs").mkdir(exist_ok=True)


def start_server(target: Path, port: int) -> subprocess.Popen:
    py = target / "python" / "python.exe"
    if not py.is_file():
        py = target / "python" / "pythonw.exe"
    tmp = target / "tmp"
    tmp.mkdir(exist_ok=True)
    env = {
        "WORKFLOW_PORT": str(port),
        "WORKFLOW_HOST": "127.0.0.1",
        "WORKFLOW_SANDBOX": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(target / "workflow_console"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "PATH": os.environ.get("PATH", ""),
    }
    proc = subprocess.Popen(
        [str(py), "server.py"],
        cwd=str(target / "workflow_console"),
        env=env,
        stdout=open(target / "logs" / "server_stdout.log", "ab"),
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    return proc


def write_marker(target: Path, port: int, pid: int) -> None:
    (target / MARKER).write_text(
        json.dumps({"port": port, "pid": pid, "created": time.strftime("%Y-%m-%d %H:%M:%S")}),
        encoding="utf-8",
    )


def list_sandboxes() -> None:
    if not SANDBOX_ROOT.is_dir():
        print("当前没有沙箱")
        return
    for d in sorted(SANDBOX_ROOT.iterdir()):
        marker = d / MARKER
        if marker.is_file():
            info = json.loads(marker.read_text(encoding="utf-8"))
            alive = False
            try:
                if sys.platform == "win32":
                    out = subprocess.run(
                        ["tasklist", "/FI", f"PID eq {info['pid']}"],
                        capture_output=True, text=True,
                    ).stdout
                    alive = str(info["pid"]) in out
            except Exception:
                pass
            state = "运行中" if alive else "已停止"
            print(f"{d.name}  port={info['port']}  pid={info['pid']}  {state}  {info['created']}")


def stop_latest() -> int:
    if not SANDBOX_ROOT.is_dir():
        print("当前没有沙箱")
        return 0
    stopped = 0
    for d in sorted(SANDBOX_ROOT.iterdir()):
        marker = d / MARKER
        if not marker.is_file():
            continue
        info = json.loads(marker.read_text(encoding="utf-8"))
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(info["pid"]), "/F"], capture_output=True)
            else:
                os.kill(info["pid"], 9)
            print(f"已停止 {d.name}（pid {info['pid']}，port {info['port']}）")
            stopped += 1
        except OSError as exc:
            print(f"停止 {d.name} 失败：{exc}")
    if not stopped:
        print("没有需要停止的沙箱进程")
    return 0


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="搭一个隔离的新同事沙箱实例")
    ap.add_argument("--port", type=int, default=8899, help="沙箱端口（默认 8899；8897=云端后台、8898=开发服务，禁用，冲突自动顺延）")
    ap.add_argument("--stop", action="store_true", help="停掉所有沙箱服务")
    ap.add_argument("--list", action="store_true", help="列出现存沙箱")
    args = ap.parse_args()

    if args.list:
        list_sandboxes()
        return 0
    if args.stop:
        return stop_latest()

    port = pick_port(args.port)
    target = Path(tempfile.mkdtemp(prefix="s", dir=SANDBOX_ROOT) if SANDBOX_ROOT.is_dir() else tempfile.mkdtemp(prefix="wf_sandbox_"))
    if SANDBOX_ROOT.is_dir() and target.parent != SANDBOX_ROOT:
        pass
    print(f"沙箱目录：{target}")
    print(f"沙箱端口：{port}")

    setup_sandbox(target)
    print("[OK ] 安装布局就绪（python + workflow_console + shared，paths 已指向沙箱内）")

    proc = start_server(target, port)
    info = wait_health(port, timeout=90)
    if not info:
        print("[BAD] 服务 90 秒内没起来，日志：")
        log = target / "logs" / "server_stdout.log"
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-1500:])
        return 1

    write_marker(target, port, proc.pid)
    build = info.get("build") or {}
    print(f"[OK ] 服务已起：pid={proc.pid}")
    print(f"     commit={build.get('commit')}  dirty={build.get('dirty')}")
    print()
    print("=" * 60)
    print(f"  浏览器打开   http://127.0.0.1:{port}/")
    print(f"  健康检查     http://127.0.0.1:{port}/api/health")
    print(f"  停止         py -3.12 tools/sandbox_install.py --stop")
    print(f"  列出         py -3.12 tools/sandbox_install.py --list")
    print("=" * 60)
    print()
    print("验收提示：")
    print("  - 这是全新空库（0 部剧），登录用回环 bootstrap（首次打开不弹密码）")
    print("  - 拖剧本 / 建项目 / 生图计划 都落在这个沙箱目录里，")
    print("    不会碰开发机的真实业务数据")
    print(f"  - 沙箱业务数据在 {target / 'biz'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
