#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生产数据快照 / 恢复 —— 一条命令代替手工翻 archives。

背景（2026-11-27）：同一天里生产数据被覆盖了三次
    09:24  accounts.json     被测试夹具覆盖（3 账号 + 2 邀请码消失）
    15:41  projects.json     被隔离失败的测试追加（已恢复）
    16:57  accounts/sessions 被手工临时代码覆盖（全员被迫重新登录）
每次恢复都在重复同一个动作：去 archives/ 里翻某个时间点的手工备份、
人工核对、复制回去。这个动作没有任何理由不变成一条命令。

子命令：
    snapshot                 快照当前生产数据（带时间戳，保留最近 20 份）
    list                     列出已有快照
    restore <时间戳> [--yes]  恢复到指定快照（默认 dry-run 预览，--yes 才落盘）

设计约束（今天三次事故的教训都在这）：
    1. 只用文件复制，绝不 import 生产模块、绝不调用它们的写函数——
       「验证脚本 import 生产模块后调写函数」正是三次事故的共同形状。
    2. restore 默认 dry-run；服务在监听 8898 时拒绝落盘（内存里可能攥着旧
       状态，写回会覆盖恢复——reset-password 事故验证过这个顺序问题）。
    3. 恢复前把当前（被污染的）状态先存一份，误恢复可回退。
    4. 快照带 SHA256 清单，恢复时可核对没有中途损坏。

保护清单与 tools/check_test_isolation.py 的 PROTECTED_GLOBS 保持同一口径。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / "workflow_console" / "data"
PROJECTS_FILE = REPO_ROOT / "workflow_console" / "projects.json"
SNAP_ROOT = REPO_ROOT / "archives" / "data_snapshots"
KEEP = 20

PROTECTED_FILES = (
    "accounts.json",
    "accounts.json.bak",
    "sessions.json",
    "flow_jobs.json",
    "project_members.json",
    "project_members.json.bak",
)

SERVICE_PORT = 8898


def enable_utf8() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def protected_targets() -> list[Path]:
    """当前真实存在、值得快照的数据文件。"""
    targets = [PROJECTS_FILE]
    for name in PROTECTED_FILES:
        p = DATA / name
        if p.exists():
            targets.append(p)
    return targets


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def service_listening(port: int = SERVICE_PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def cmd_snapshot(_args) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = SNAP_ROOT / stamp
    targets = protected_targets()
    if not targets:
        print("没有可快照的数据文件")
        return 1
    dest.mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": stamp, "files": {}}
    for src in targets:
        rel = src.relative_to(REPO_ROOT)
        out = dest / src.name
        shutil.copy2(src, out)
        manifest["files"][str(rel)] = {
            "bytes": src.stat().st_size,
            "sha256": sha256(src),
        }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # 只保留最近 KEEP 份
    snaps = sorted(d for d in SNAP_ROOT.iterdir() if d.is_dir())
    for old in snaps[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    print(f"快照 {stamp}：{len(targets)} 个文件 → {dest}")
    for rel, info in manifest["files"].items():
        print(f"  {Path(rel).name:24} {info['bytes']:>9} 字节")
    return 0


def cmd_list(_args) -> int:
    if not SNAP_ROOT.exists():
        print("还没有快照，先跑 snapshot")
        return 0
    snaps = sorted(d for d in SNAP_ROOT.iterdir() if d.is_dir())
    for snap in snaps:
        manifest_path = snap / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            count = len(manifest.get("files", {}))
        except Exception:
            count = "?"
        print(f"{snap.name}    {count} 个文件")
    return 0


def _load_snapshot(stamp: str) -> tuple[Path, dict]:
    snap = SNAP_ROOT / stamp
    manifest_path = snap / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"快照不存在或没有 manifest：{stamp}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return snap, manifest


def cmd_restore(args) -> int:
    snap, manifest = _load_snapshot(args.stamp)
    repo = REPO_ROOT.resolve()

    # 核对快照文件完好
    damaged = []
    for rel, info in manifest["files"].items():
        f = snap / Path(rel).name
        if not f.exists() or sha256(f) != info["sha256"]:
            damaged.append(rel)
    if damaged:
        print(f"快照已损坏，拒绝恢复：{damaged}")
        return 1

    plan = []
    for rel in manifest["files"]:
        target = repo / rel
        source = snap / Path(rel).name
        current = target.exists()
        plan.append((rel, target, source, current))

    print(f"恢复计划（快照 {args.stamp}）：")
    for rel, target, _source, current in plan:
        mark = "覆盖" if current else "新建"
        print(f"  [{mark}] {rel}")

    if service_listening():
        print(
            "\n拒绝落盘：8898 服务正在监听。它的内存里可能攥着旧状态，"
            "恢复后一次写入就会把恢复结果覆盖回去（reset-password 事故验证过）。"
            "\n先停服务（或用 tools/release_flow.py 的安全重启），再跑本命令。"
        )
        return 1

    if not args.yes:
        print("\n[dry-run] 未落盘。确认无误后加 --yes。")
        return 0

    # 恢复前先把当前状态存一份（误恢复可回退）
    current_targets = [t for _rel, t, _s, exists in plan if exists]
    if current_targets:
        safety = SNAP_ROOT / f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        safety.mkdir(parents=True, exist_ok=True)
        for target in current_targets:
            shutil.copy2(target, safety / target.name)
        print(f"当前状态已存 {safety.name}（误恢复可回退）")

    for rel, target, source, _current in plan:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        print(f"已恢复 {rel}")
    print("完成。所有登录会话可能已随 sessions.json 回退，请重新登录。")
    return 0


def main() -> int:
    enable_utf8()
    parser = argparse.ArgumentParser(description="生产数据快照/恢复")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("snapshot", help="快照当前生产数据")
    sub.add_parser("list", help="列出已有快照")
    restore = sub.add_parser("restore", help="恢复到指定快照（默认 dry-run）")
    restore.add_argument("stamp", help="快照时间戳，见 list 输出")
    restore.add_argument("--yes", action="store_true", help="真正落盘")
    args = parser.parse_args()
    return {"snapshot": cmd_snapshot, "list": cmd_list, "restore": cmd_restore}[
        args.command
    ](args)


if __name__ == "__main__":
    raise SystemExit(main())
