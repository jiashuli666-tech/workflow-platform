#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""safe_write.py — 生产写入的唯一入口。

规则：
1. 默认 dry-run，只有显式 --apply 才落盘。
2. 写前备份原文件，写后记录 SHA256 与日志。
3. 原子替换，失败不留下半截文件。
4. 寒霜库、剪映草稿、WorkBuddy 会话、magpie 配置等保护对象一律硬拒绝。
5. 只能写允许根目录下的文本文件，二进制/数据库后缀直接拒绝。

示例：
  python safe_write.py --target "D:\\...\\00_治理\\状态.md" ^
      --content-file "_inbox\\状态_追加.md" --mode append --apply

不传 --apply 时只打印 diff，不改任何文件。
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")


WORKSPACE = Path(r"D:\我的文件\AI模型工作区\Codex工作区\工作区")
MANJU = Path(r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据\漫剧流水线")
JIANYING_POST = Path(r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据\剪映剪辑与配乐")
HIGHLIGHT = Path(r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据\2026-10-21-09-50-19")
DEEPSEEK_LEGACY = Path(r"D:\我的文件\AI模型工作区\DeepSeek工作区\漫剧工作区")

ALLOWED_ROOTS = [WORKSPACE, MANJU, JIANYING_POST, HIGHLIGHT, DEEPSEEK_LEGACY]

PROTECTED_DIRS = [
    Path(r"C:\Users\j\AppData\Local\ai-vidu-electron"),
    Path(r"C:\Users\j\.config\magpie"),
    Path(r"C:\Users\j\.workbuddy"),
    Path(r"D:\我的文件\AI模型工作区\workbuddy工作区\.workbuddy"),
    Path(r"D:\我的文件\剪映\草稿\JianyingPro Drafts"),
    Path(r"D:\我的文件\寒霜"),
]

PROTECTED_MARKERS = [
    "\\ai-vidu-electron\\",
    "\\jianyingpro drafts\\",
    "\\.workbuddy\\",
    "\\.config\\magpie\\",
    "\\appdata\\local\\jianyingpro\\",
    "\\我的文件\\寒霜\\",
]

PROTECTED_NAMES = {
    "hanshuangai.db",
    "hanshuangai.db-wal",
    "hanshuangai.db-shm",
    "activation.json",
    "draft_content.json",
    "draft_meta_info.json",
    "crypto_key_store.dat",
    "workbuddy.db",
    "workbuddy.db-wal",
    "workbuddy.db-shm",
    "keyblob",
    "device-id",
    "device-id.machine",
    "login-device-nonce",
    "qimei-cache.json",
    "zen-relay-session.txt",
    "zen-relay-key.txt",
    "failover.json",
}

BLOCKED_SUFFIXES = {
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".dat",
    ".exe", ".dll", ".sys", ".msi", ".msix", ".zip", ".7z", ".rar",
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".wav", ".mp3", ".m4a",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".psd", ".tif", ".tiff",
}

ALLOWED_SUFFIXES = {
    ".md", ".txt", ".json", ".jsonl", ".csv", ".tsv", ".py", ".ps1", ".bat",
    ".cmd", ".html", ".htm", ".css", ".js", ".ts", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".srt", ".ass", ".vtt", ".tex",
}

DEFAULT_BACKUP = WORKSPACE / "_备份" / "writes"
LOG_PATH = WORKSPACE / "_日志" / "写入日志.jsonl"


def norm(path: Path) -> str:
    return str(path.resolve()).replace("/", "\\").lower()


def is_under(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_text(path: Path) -> tuple[str, bool]:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig"), has_bom


def running_processes() -> set[str]:
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=15,
        )
        names: set[str] = set()
        for row in csv.reader(result.stdout.splitlines()):
            if row:
                names.add(row[0].strip().lower())
        return names
    except Exception:
        return set()


def protected_reason(target: Path) -> str | None:
    name = target.name.lower()
    if name in PROTECTED_NAMES:
        return f"文件名在保护名单：{target.name}"

    target_norm = norm(target)
    for marker in PROTECTED_MARKERS:
        if marker in target_norm:
            return f"路径命中保护标记：{marker}"

    for directory in PROTECTED_DIRS:
        if is_under(target, directory):
            return f"路径位于保护目录：{directory}"

    if target.suffix.lower() in BLOCKED_SUFFIXES:
        return f"后缀禁止写入：{target.suffix}"

    if target.suffix.lower() not in ALLOWED_SUFFIXES:
        return f"后缀不在允许列表：{target.suffix or '(无后缀)'}"

    return None


def ensure_allowed(target: Path, extra_roots: list[str]) -> str | None:
    roots = ALLOWED_ROOTS + [Path(p) for p in extra_roots]
    for root in roots:
        if is_under(target, root):
            return None
    return "目标不在允许根目录内；如确需写入，请显式传 --allow-root"


def make_backup(target: Path, backup_root: Path) -> Path:
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dest = backup_root / f"{stamp}_{target.name}"
    counter = 1
    while dest.exists():
        dest = backup_root / f"{stamp}_{counter}_{target.name}"
        counter += 1
    shutil.copy2(target, dest)
    return dest


def write_log(record: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=".safe_write_", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


def build_new_text(
    old: str,
    addition: str,
    mode: str,
    marker: str | None,
    old_block: str | None,
) -> str:
    if mode == "replace":
        return addition
    if mode == "prepend":
        header = addition if addition.endswith("\n") else addition + "\n"
        return header + "\n" + old
    if mode == "append":
        body = old
        if body and not body.endswith("\n"):
            body += "\n"
        if body and not body.endswith("\n\n"):
            body += "\n"
        return body + addition
    if mode == "insert-before":
        if not marker:
            raise ValueError("insert-before 需要 --marker")
        index = old.find(marker)
        if index < 0:
            raise ValueError(f"找不到锚点：{marker}")
        head = old[:index].rstrip("\n")
        tail = old[index:]
        block = addition.strip("\n")
        return head + "\n\n" + block + "\n\n" + tail
    if mode == "replace-text":
        if not old_block:
            raise ValueError("replace-text 需要 --old-file")
        count = old.count(old_block)
        if count != 1:
            raise ValueError(f"旧文本命中 {count} 次，必须恰好 1 次")
        return old.replace(old_block, addition, 1)
    raise ValueError(f"未知 mode：{mode}")


def main() -> int:
    parser = argparse.ArgumentParser(description="生产写入唯一入口（默认 dry-run）")
    parser.add_argument("--target", required=True, help="目标文件绝对路径")
    parser.add_argument("--content-file", required=True, help="新内容文件（UTF-8）")
    parser.add_argument(
        "--mode",
        choices=["replace", "append", "prepend", "insert-before", "replace-text"],
        default="replace",
    )
    parser.add_argument("--marker", default=None, help="insert-before 的锚点文本")
    parser.add_argument("--old-file", default=None, help="replace-text 的旧文本文件")
    parser.add_argument("--apply", action="store_true", help="真正落盘；不传则只 dry-run")
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP))
    parser.add_argument("--allow-root", action="append", default=[], help="额外允许根目录")
    parser.add_argument("--expect-sha256", default=None, help="目标当前 SHA256，防止过期覆盖")
    parser.add_argument("--bom", action="store_true", help="强制 UTF-8 BOM")
    parser.add_argument("--no-bom", action="store_true", help="强制无 BOM")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    target = Path(args.target).expanduser()
    content_path = Path(args.content_file).expanduser()
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "target": str(target),
        "content_file": str(content_path),
        "mode": args.mode,
        "apply": bool(args.apply),
    }

    reason = protected_reason(target)
    if reason:
        record["result"] = "refused"
        record["reason"] = reason
        write_log(record)
        message = f"拒绝写入：{reason}"
        print(json.dumps(record, ensure_ascii=False) if args.json else message)
        return 2

    reason = ensure_allowed(target, args.allow_root)
    if reason:
        record["result"] = "refused"
        record["reason"] = reason
        write_log(record)
        print(json.dumps(record, ensure_ascii=False) if args.json else f"拒绝写入：{reason}")
        return 2

    if target.exists() and target.is_dir():
        record["result"] = "refused"
        record["reason"] = "目标是目录"
        write_log(record)
        print("拒绝写入：目标是目录")
        return 2

    if not content_path.exists():
        record["result"] = "error"
        record["reason"] = "内容文件不存在"
        write_log(record)
        print(f"内容文件不存在：{content_path}")
        return 1

    old_text = ""
    old_bom = False
    old_sha = None
    if target.exists():
        old_text, old_bom = read_text(target)
        old_sha = sha256_file(target)
        if args.expect_sha256 and old_sha.lower() != args.expect_sha256.lower():
            record["result"] = "refused"
            record["reason"] = "SHA256 不匹配，目标已被改动"
            record["expected_sha256"] = args.expect_sha256
            record["actual_sha256"] = old_sha
            write_log(record)
            print("拒绝写入：SHA256 不匹配，目标已被改动")
            return 2

    addition = content_path.read_bytes().decode("utf-8-sig")
    old_block = None
    if args.mode == "replace-text":
        if not args.old_file:
            print("拒绝写入：replace-text 需要 --old-file")
            return 2
        old_block_path = Path(args.old_file).expanduser()
        if not old_block_path.exists():
            print(f"拒绝写入：旧文本文件不存在：{old_block_path}")
            return 2
        old_block = old_block_path.read_bytes().decode("utf-8-sig")

    try:
        new_text = build_new_text(old_text, addition, args.mode, args.marker, old_block)
    except ValueError as exc:
        record["result"] = "refused"
        record["reason"] = str(exc)
        write_log(record)
        print(f"拒绝写入：{exc}")
        return 2

    if not args.apply:
        diff = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile=str(target),
                tofile=str(target) + " (new)",
                lineterm="",
            )
        )
        record["result"] = "dry-run"
        record["diff_lines"] = len(diff)
        if args.json:
            print(json.dumps(record, ensure_ascii=False))
        else:
            print("\n".join(diff[:300]))
            if len(diff) > 300:
                print(f"... 省略 {len(diff) - 300} 行 diff")
            print("\n[dry-run] 未落盘。确认无误后加 --apply。")
        return 0

    processes = running_processes()
    if "jianyingpro.exe" in processes and is_under(target, JIANYING_POST):
        print("警告：剪映正在运行；本次只写后期仓文档，不写草稿。")
    if "workbuddy.exe" in processes and is_under(target, MANJU):
        print("警告：WorkBuddy 正在运行；本次只写主仓文档，写前请确认没有会话同时改同一文件。")
    if (
        "ai-vidu-electron.exe" in processes
        or "hanshuang.exe" in processes
        or "寒霜ai.exe" in processes
    ):
        print("警告：寒霜AI 正在运行；保护对象仍会被拒绝。")

    backup_path = None
    if target.exists():
        backup_path = make_backup(target, Path(args.backup_dir))

    bom = old_bom if target.exists() else target.suffix.lower() in {".ps1", ".bat", ".cmd"}
    if args.bom:
        bom = True
    if args.no_bom:
        bom = False

    payload = new_text.encode("utf-8")
    if bom:
        payload = b"\xef\xbb\xbf" + payload

    atomic_write(target, payload)
    new_sha = sha256_file(target)

    record.update(
        {
            "result": "written",
            "bytes": len(payload),
            "sha_before": old_sha,
            "sha_after": new_sha,
            "backup": str(backup_path) if backup_path else None,
            "bom": bom,
        }
    )
    write_log(record)

    if args.json:
        print(json.dumps(record, ensure_ascii=False))
    else:
        print(f"已写入：{target}")
        print(f"大小：{len(payload)} 字节 | BOM：{bom}")
        print(f"SHA256：{new_sha}")
        if backup_path:
            print(f"备份：{backup_path}")
        print(f"日志：{LOG_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
