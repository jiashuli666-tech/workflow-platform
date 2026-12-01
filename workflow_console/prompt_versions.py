#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提示词版本台账 + 快照 + 回滚。

为什么要有这个模块
------------------
WorkBuddy 那套流水线里，提示词的变更有一整套规程（见
`00_流程文档/01_提示词/提示词台账.md` 与
`02_规范与手册/提示词变更备份与回滚规程_v1.md`）：

1. 在用的每类提示词只有一份现行版，旧版进 `_历史版本/`
2. 升版四步：**先快照 → 再升版 → 补全快照 → 写快照说明**
3. 回滚分三档；**台账只追加，回滚时绝不拿旧台账覆盖现有台账**

工作台这边 `prompts/` 只有一份现行版 + `manifest.json`，
换提示词是手工改文件，改错了没有还原点。这个模块把上面第 1/2/3 条
落成可执行的东西，供命令行和工作台界面调用。

存储位置
--------
`workflow_console/data/prompt_versions/`（运行时目录，不进安装包）：

    ledger.jsonl                 变更台账，只追加，一行一条
    versions/<KEY>/<版本>.txt    登记过的每一版内容
    snapshots/<KEY>/<时间戳>/    每次切换前的现场：before.txt / after.txt / meta.json

不放在 `prompts/versions/` 的原因：台账里记着「谁改的」（账号名），
版本历史也只是本机的事；跟着安装包发给同事既泄名字又让新机器
凭空多出一堆别人机器上的历史。

用法（命令行）
--------------
    py -3.12 workflow_console/prompt_versions.py list
    py -3.12 workflow_console/prompt_versions.py history PROMPT_3D_ASSET
    py -3.12 workflow_console/prompt_versions.py register PROMPT_3D_ASSET V16.4 新文件.txt --note "服装栏改四区"
    py -3.12 workflow_console/prompt_versions.py apply PROMPT_3D_ASSET V16.3 --dry-run
    py -3.12 workflow_console/prompt_versions.py apply PROMPT_3D_ASSET V16.4 --actor 点点 --note "验证后启用"
    py -3.12 workflow_console/prompt_versions.py rollback PROMPT_3D_ASSET --actor 点点
    py -3.12 workflow_console/prompt_versions.py verify

HTTP 路由由 server.py 的负责人挂两行（本模块不直接改 server.py）：

    if prompt_versions.handle_get(self, parsed): return
    if prompt_versions.handle_post(self, parsed): return

接口（与 Claude 定的契约一致）：

    GET  /api/prompts/versions?name=<KEY>   → 当前版本 + 历史 + 可用版本
    GET  /api/prompts/content?name=<KEY>    → 现行提示词正文（前端组装请求用）
    GET  /api/prompts/preview?name=<KEY>&version=<版本>  → 差异预览（dry-run）
    POST /api/prompts/apply    {name, version, note, dry_run}
    POST /api/prompts/rollback {name, note, force}
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
MANIFEST = PROMPTS_DIR / "manifest.json"
DEFAULT_ROOT = Path(__file__).resolve().parent / "data" / "prompt_versions"
VERSIONS_ROOT = Path(os.environ.get("WORKFLOW_PROMPT_VERSIONS_DIR") or DEFAULT_ROOT)

_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")
_VERSION_RE = re.compile(r"[vV]?(\d+(?:\.\d+){1,3}(?:-[A-Za-z0-9]+)?)")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_LOCK_STALE_SECONDS = 30


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def _check_key(key: str) -> str:
    value = str(key or "").strip()
    if not _KEY_RE.match(value):
        raise ValueError(f"提示词名不合法：{key!r}")
    return value


def _check_version(version: str) -> str:
    value = str(version or "").strip()
    if not _SAFE_VERSION_RE.match(value):
        raise ValueError(f"版本号不合法：{version!r}")
    return value


class _Lock:
    """台账/清单写入的短临界区锁。

    用 O_CREAT|O_EXCL 建占位文件，跨平台可用；占位超过 30 秒视为
    上次进程崩了，自动接管——和 `.release_flow.lock` 的语义一致。
    """

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + 10
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {_now()}".encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                except OSError:
                    age = 0
                if age > _LOCK_STALE_SECONDS:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.time() > deadline:
                    raise RuntimeError(f"等待写入锁超时：{self.path}")
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except OSError:
            pass
        return False


# ---------------------------------------------------------------------------
# 清单
# ---------------------------------------------------------------------------
def load_manifest() -> dict:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("prompts"), list):
        raise ValueError("manifest.json 结构不对：缺少 prompts 数组")
    return data


def _entries(manifest: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for item in manifest.get("prompts") or []:
        key = str(item.get("key") or "").strip()
        if key:
            out[key] = item
    return out


def _entry(manifest: dict, key: str) -> dict:
    entry = _entries(manifest).get(_check_key(key))
    if not entry:
        raise KeyError(f"manifest 里没有这个提示词：{key}")
    return entry


def _live_path(entry: dict) -> Path:
    rel = str(entry.get("file") or "").strip()
    if not rel:
        raise ValueError("manifest 条目缺少 file")
    return PROMPTS_DIR / rel


def _version_from_entry(entry: dict) -> str:
    version = str(entry.get("version") or "").strip()
    if version:
        return version
    match = _VERSION_RE.search(Path(str(entry.get("file") or "")).name)
    return match.group(1).lstrip("vV") if match else ""


# ---------------------------------------------------------------------------
# 台账
# ---------------------------------------------------------------------------
def _ledger_path() -> Path:
    return VERSIONS_ROOT / "ledger.jsonl"


def _append_ledger(record: dict) -> None:
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _Lock(VERSIONS_ROOT / ".ledger.lock"):
        with open(_ledger_path(), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())


def _ledger_records(key: str = "") -> list[dict]:
    path = _ledger_path()
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if key and str(record.get("key") or "") != key:
            continue
        out.append(record)
    return out


# ---------------------------------------------------------------------------
# 版本文件
# ---------------------------------------------------------------------------
def _version_dir(key: str) -> Path:
    return VERSIONS_ROOT / "versions" / key


def _version_file(key: str, version: str) -> Path:
    return _version_dir(key) / f"{version}.txt"


def _available_versions(key: str) -> list[str]:
    folder = _version_dir(key)
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.txt"))


def _read_version(key: str, version: str) -> bytes:
    path = _version_file(key, version)
    if not path.is_file():
        raise KeyError(f"没有登记过的版本：{key} {version}")
    return path.read_bytes()


def register(key: str, version: str, source: str = "", actor: str = "", note: str = "") -> dict:
    """把一份提示词内容登记为一个版本（不改现行文件）。

    source 为空时登记「当前现行文件的内容」——用于手工改完之后补登记。
    """
    key = _check_key(key)
    version = _check_version(version)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    raw = Path(source).read_bytes() if source else _live_path(entry).read_bytes()
    if not raw.strip():
        raise ValueError("提示词内容为空，拒绝登记")

    current = _version_from_entry(entry)
    with _Lock(VERSIONS_ROOT / ".ledger.lock"):
        _atomic_write(_version_file(key, version), raw)
        record = {
            "ts": _now(),
            "type": "register",
            "key": key,
            "from": current,
            "to": version,
            "bytes": len(raw),
            "sha256": _sha256(raw),
            "actor": str(actor or ""),
            "note": str(note or ""),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(_ledger_path(), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    return {"ok": True, **record}


# ---------------------------------------------------------------------------
# 查询 / 预览
# ---------------------------------------------------------------------------
def list_prompts() -> list[dict]:
    manifest = load_manifest()
    out = []
    for key, entry in _entries(manifest).items():
        live = _live_path(entry)
        raw = live.read_bytes() if live.is_file() else b""
        out.append(
            {
                "key": key,
                "file": str(entry.get("file") or ""),
                "version": _version_from_entry(entry),
                "bytes": len(raw),
                "sha256": _sha256(raw)[:16] if raw else "",
                "updated": str(entry.get("updated") or ""),
                "versions": _available_versions(key),
                "exists": live.is_file(),
            }
        )
    return out


def content(key: str) -> dict:
    """返回现行提示词正文，供前端组装请求（如剧名与封面卡）。只读。"""
    key = _check_key(key)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    live = _live_path(entry)
    if not live.is_file():
        raise FileNotFoundError(f"现行提示词不存在：{live}")
    raw = live.read_bytes()
    return {
        "ok": True,
        "key": key,
        "version": _version_from_entry(entry),
        "file": str(entry.get("file") or ""),
        "bytes": len(raw),
        "sha256": _sha256(raw)[:16],
        "text": raw.decode("utf-8", errors="replace"),
    }


def _latest_snapshot(key: str) -> dict | None:
    folder = VERSIONS_ROOT / "snapshots" / key
    if not folder.is_dir():
        return None
    for snap in sorted((p for p in folder.iterdir() if p.is_dir()), reverse=True):
        meta = snap / "meta.json"
        if not meta.is_file():
            continue
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            continue
        data["_dir"] = str(snap)
        return data
    return None


def history(key: str) -> dict:
    key = _check_key(key)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    live = _live_path(entry)
    return {
        "ok": True,
        "key": key,
        "file": str(entry.get("file") or ""),
        "current": _version_from_entry(entry),
        "current_sha256": _sha256(live.read_bytes())[:16] if live.is_file() else "",
        "available": _available_versions(key),
        "records": [r for r in _ledger_records(key)],
    }


def _affected_stages(live_path: Path) -> list[dict]:
    """哪些工序在用这份提示词。capabilities 导入失败时返回空，不影响主流程。"""
    try:
        import capabilities  # 延迟导入：本模块单独使用时不必依赖它

        hit = str(live_path.resolve())
        out = []
        for item in getattr(capabilities, "CAPABILITIES", []) or []:
            prompt = str(item.get("prompt") or "")
            if prompt and str(Path(prompt).resolve()) == hit:
                out.append({"id": item.get("id", ""), "name": item.get("name", "")})
        return out
    except Exception:
        return []


def preview(key: str, version: str) -> dict:
    """切换前预览：返回差异 + 影响工序，不写任何文件。"""
    key = _check_key(key)
    version = _check_version(version)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    live = _live_path(entry)
    if not live.is_file():
        raise FileNotFoundError(f"现行提示词不存在：{live}")
    before = live.read_bytes()
    after = _read_version(key, version)
    same = _sha256(before) == _sha256(after)
    before_text = before.decode("utf-8", errors="replace").splitlines()
    after_text = after.decode("utf-8", errors="replace").splitlines()
    diff = list(
        difflib.unified_diff(
            before_text,
            after_text,
            fromfile=f"现行:{_version_from_entry(entry) or '?'}",
            tofile=f"目标:{version}",
            lineterm="",
        )
    )
    added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    return {
        "ok": True,
        "key": key,
        "from": _version_from_entry(entry),
        "to": version,
        "same": same,
        "added_lines": added,
        "removed_lines": removed,
        "diff": diff[:300],
        "diff_truncated": len(diff) > 300,
        "affected": _affected_stages(live),
    }


# ---------------------------------------------------------------------------
# 切换 / 回滚
# ---------------------------------------------------------------------------
def _write_manifest_version(manifest: dict, key: str, version: str, raw: bytes) -> None:
    for item in manifest.get("prompts") or []:
        if str(item.get("key") or "").strip() != key:
            continue
        item["version"] = version
        item["bytes"] = len(raw)
        item["sha256"] = _sha256(raw)[:16]
        item["updated"] = datetime.now().strftime("%Y-%m-%d")
        break
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(MANIFEST, text.encode("utf-8"))


def apply(key: str, version: str, actor: str = "", note: str = "", dry_run: bool = False) -> dict:
    """切换到指定版本。先快照、再落盘、再记台账；dry_run 只返回预览。"""
    key = _check_key(key)
    version = _check_version(version)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    live = _live_path(entry)

    if dry_run:
        return preview(key, version)
    if not live.is_file():
        raise FileNotFoundError(f"现行提示词不存在：{live}")

    before = live.read_bytes()
    after = _read_version(key, version)
    before_sha = _sha256(before)
    after_sha = _sha256(after)
    current = _version_from_entry(entry)

    if before_sha == after_sha:
        # 内容相同、只是清单版本号没跟上（手工改完再登记的情况）
        if current == version:
            raise ValueError(f"{key} 已经是 {version}")
        with _Lock(VERSIONS_ROOT / ".ledger.lock"):
            _write_manifest_version(manifest, key, version, after)
            record = {
                "ts": _now(), "type": "activate", "key": key,
                "from": current, "to": version,
                "bytes": len(after), "sha256": after_sha,
                "actor": str(actor or ""), "note": str(note or ""),
            }
            line = json.dumps(record, ensure_ascii=False) + "\n"
            with open(_ledger_path(), "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        return {"ok": True, **record}

    snap_dir = VERSIONS_ROOT / "snapshots" / key / _stamp()
    snap_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(snap_dir / "before.txt", before)
    _atomic_write(snap_dir / "after.txt", after)
    meta = {
        "key": key,
        "from_version": current,
        "to_version": version,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "bytes_before": len(before),
        "bytes_after": len(after),
        "created_at": _now(),
        "actor": str(actor or ""),
        "note": str(note or ""),
    }
    _atomic_write(snap_dir / "meta.json", (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    # 先快照后改：快照和元数据都落盘之后才动现行文件
    _atomic_write(live, after)
    with _Lock(VERSIONS_ROOT / ".ledger.lock"):
        _write_manifest_version(manifest, key, version, after)
        record = {
            "ts": _now(), "type": "apply", "key": key,
            "from": current, "to": version,
            "before_sha256": before_sha, "after_sha256": after_sha,
            "bytes": len(after), "sha256": after_sha,
            "actor": str(actor or ""), "note": str(note or ""),
            "snapshot": str(snap_dir.relative_to(VERSIONS_ROOT)),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(_ledger_path(), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    return {"ok": True, **record}


def rollback(key: str, actor: str = "", note: str = "", force: bool = False) -> dict:
    """回到最近一次切换之前的状态。

    台账只追加一条 rollback 记录，绝不删除或覆盖之前的记录。
    如果现行文件在上次切换后被手工改过（sha 对不上），默认拒绝，
    要求 force——避免把没登记过的修改静默冲掉。
    """
    key = _check_key(key)
    manifest = load_manifest()
    entry = _entry(manifest, key)
    live = _live_path(entry)
    snap = _latest_snapshot(key)
    if not snap:
        raise RuntimeError(f"{key} 没有可回滚的切换记录")
    before_path = Path(snap["_dir"]) / "before.txt"
    if not before_path.is_file():
        raise FileNotFoundError(f"快照缺 before.txt：{snap['_dir']}")

    current_raw = live.read_bytes() if live.is_file() else b""
    if not force and _sha256(current_raw) != str(snap.get("after_sha256") or ""):
        raise RuntimeError(
            "现行文件与上次切换记录不一致（可能被手工改过），回滚会覆盖它；"
            "确认要覆盖请加 force"
        )

    restored = before_path.read_bytes()
    _atomic_write(live, restored)
    with _Lock(VERSIONS_ROOT / ".ledger.lock"):
        _write_manifest_version(manifest, key, str(snap.get("from_version") or ""), restored)
        record = {
            "ts": _now(), "type": "rollback", "key": key,
            "from": str(snap.get("to_version") or ""),
            "to": str(snap.get("from_version") or ""),
            "bytes": len(restored), "sha256": _sha256(restored),
            "actor": str(actor or ""), "note": str(note or ""),
            "snapshot": str(Path(snap["_dir"]).relative_to(VERSIONS_ROOT)),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(_ledger_path(), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    return {"ok": True, **record}


def verify() -> dict:
    """核对：现行文件 vs 清单、登记版本 vs 台账记录。"""
    problems: list[str] = []
    manifest = load_manifest()
    records = _ledger_records()
    last_by_key_version: dict[tuple[str, str], dict] = {}
    for record in records:
        key = str(record.get("key") or "")
        version = str(record.get("to") or "")
        if key and version:
            last_by_key_version[(key, version)] = record

    for key, entry in _entries(manifest).items():
        live = _live_path(entry)
        if not live.is_file():
            problems.append(f"{key}: 现行文件不存在 {live}")
            continue
        raw = live.read_bytes()
        if _sha256(raw)[:16] != str(entry.get("sha256") or ""):
            problems.append(f"{key}: 现行文件与清单 sha256 不一致")
        for version in _available_versions(key):
            record = last_by_key_version.get((key, version))
            if not record:
                continue
            data = _version_file(key, version).read_bytes()
            if _sha256(data) != str(record.get("sha256") or ""):
                problems.append(f"{key} {version}: 版本文件与台账 sha256 不一致")
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------------------
# HTTP（由 server.py 负责人在 do_GET / do_POST 里各挂一行）
# ---------------------------------------------------------------------------
def _actor(handler) -> dict:
    try:
        return handler.actor() or {}
    except Exception:
        return {}


def _can_mutate(handler) -> bool:
    actor = _actor(handler)
    if not actor:
        return True  # 未开鉴权的本机单人模式
    return str(actor.get("role") or "") in {"owner", "admin"}


def handle_get(handler, parsed) -> bool:
    from urllib.parse import parse_qs

    if parsed.path == "/api/prompts/versions":
        name = (parse_qs(parsed.query).get("name") or [""])[0].strip()
        try:
            if name:
                handler.send_json(history(name))
            else:
                handler.send_json({"ok": True, "items": list_prompts()})
        except Exception as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        return True
    if parsed.path == "/api/prompts/content":
        name = (parse_qs(parsed.query).get("name") or [""])[0].strip()
        try:
            handler.send_json(content(name))
        except Exception as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        return True
    if parsed.path == "/api/prompts/preview":
        params = parse_qs(parsed.query)
        name = (params.get("name") or [""])[0].strip()
        version = (params.get("version") or [""])[0].strip()
        try:
            handler.send_json(preview(name, version))
        except Exception as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        return True
    return False


def handle_post(handler, parsed) -> bool:
    if parsed.path not in {"/api/prompts/apply", "/api/prompts/rollback"}:
        return False
    if not _can_mutate(handler):
        handler.send_json({"ok": False, "error": "只有所有者或管理员可以切换提示词"}, 403)
        return True
    try:
        payload = handler.read_json_body()
    except Exception:
        payload = {}
    actor = str(_actor(handler).get("username") or _actor(handler).get("user_id") or "")
    try:
        if parsed.path == "/api/prompts/apply":
            result = apply(
                payload.get("name", ""),
                payload.get("version", ""),
                actor=actor,
                note=str(payload.get("note") or ""),
                dry_run=bool(payload.get("dry_run")),
            )
        else:
            result = rollback(
                payload.get("name", ""),
                actor=actor,
                note=str(payload.get("note") or ""),
                force=bool(payload.get("force")),
            )
        handler.send_json(result)
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    return True


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
def _main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="提示词版本台账 / 快照 / 回滚")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出全部提示词与当前版本")
    p_hist = sub.add_parser("history", help="查看某个提示词的版本记录")
    p_hist.add_argument("name")
    p_content = sub.add_parser("content", help="打印现行提示词正文")
    p_content.add_argument("name")
    p_reg = sub.add_parser("register", help="登记一个版本（不改现行文件）")
    p_reg.add_argument("name")
    p_reg.add_argument("version")
    p_reg.add_argument("source", nargs="?", default="", help="提示词文件；省略则用现行文件")
    p_reg.add_argument("--actor", default="")
    p_reg.add_argument("--note", default="")
    p_apply = sub.add_parser("apply", help="切换到指定版本")
    p_apply.add_argument("name")
    p_apply.add_argument("version")
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.add_argument("--actor", default="")
    p_apply.add_argument("--note", default="")
    p_rb = sub.add_parser("rollback", help="回到最近一次切换之前")
    p_rb.add_argument("name")
    p_rb.add_argument("--force", action="store_true")
    p_rb.add_argument("--actor", default="")
    p_rb.add_argument("--note", default="")
    sub.add_parser("verify", help="核对现行文件与台账")
    args = parser.parse_args(argv)

    if args.cmd == "list":
        for item in list_prompts():
            mark = "" if item["exists"] else "（文件缺失）"
            print(f"{item['key']:<32} {item['version']:<10} {item['bytes']:>8} 字节  "
                  f"可用版本 {','.join(item['versions']) or '-'}{mark}")
        return 0
    if args.cmd == "history":
        print(json.dumps(history(args.name), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "content":
        print(content(args.name)["text"], end="")
        return 0
    if args.cmd == "register":
        print(json.dumps(register(args.name, args.version, args.source, args.actor, args.note),
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "apply":
        print(json.dumps(apply(args.name, args.version, args.actor, args.note, args.dry_run),
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "rollback":
        print(json.dumps(rollback(args.name, args.actor, args.note, args.force),
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "verify":
        result = verify()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
