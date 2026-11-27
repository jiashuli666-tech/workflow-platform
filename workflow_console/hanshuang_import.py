#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""寒霜分镜落库与资产导入：本机后台 Python + 本地 SQLite，不走沙箱。

安全边界：
- 寒霜进程未完全退出时，只读预检，拒绝写库。
- 写库前自动备份 hanshuangai.db / -wal / -shm。
- 默认 dry-run，只有显式 apply 且 plan_token 匹配后才写。
- 只写 projects / subtitles / project_seedance_assets 与工程目录。
- 资产上传复用本机已有凭据；只读 device_info 计算 machine_id，不改激活信息。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import config


DB_PATH = Path(config.HANSHUANG_DB)
# 寒霜的工程目录和导入脚本都在工作台之外，用环境变量可以改；
# 默认值保留开发机上的位置，这样老板这台行为完全不变。
# 别人装到自己电脑上时寒霜通常没装，调用处会给出「寒霜未安装」的明确提示，
# 而不是抛一个看不懂的路径异常。
WORKS_ROOT = Path(
    os.environ.get("WORKFLOW_HANSHUANG_WORKS", "").strip()
    or r"D:\我的文件\寒霜\Works"
)
RUNS_ROOT = config.WORKSPACE / "_inbox" / "pipelines"
BACKUP_ROOT = config.WORKSPACE / "_备份" / "寒霜"
LOG_PATH = config.WORKSPACE / "_日志" / "hanshuang_import.jsonl"

# 沙箱模式下把「寒霜自己的落盘位置」也一起挪走
# --------------------------------------------
# config.py 的闸门只换了 HANSHUANG_DB / HANSHUANG_APP。但真正写盘的不止库：
# 工程目录（每部剧的分镜、素材、导出）、备份目录、日志都还是真实位置。
# 也就是说 `WORKFLOW_SANDBOX=1` 下跑一次 apply，库写不进去、工程目录照样被写
# ——半个闸门比没有闸门更危险，因为它让人以为已经隔离了。
# 这里统一落到 config 给的占位目录（同 TEMP 下、故意不存在的那个），
# 任何写入立刻失败。非沙箱时这三行不执行，生产行为零变化。
if getattr(config, "_SANDBOX_MODE", False):
    _SANDBOX_ROOT = Path(config.HANSHUANG_DB).parent
    WORKS_ROOT = _SANDBOX_ROOT / "Works"
    BACKUP_ROOT = _SANDBOX_ROOT / "_备份" / "寒霜"
    LOG_PATH = _SANDBOX_ROOT / "hanshuang_import.jsonl"


def _sandbox_write_refused(op: str) -> dict:
    """沙箱模式下的写操作统一拒绝。

    为什么不用「占位目录不存在」当唯一防线：hanshuang_import 里有 7 处
    mkdir(parents=True, exist_ok=True)，跑一次写日志就把占位目录建出来，
    之后 sqlite3.connect 能正常建库 —— 物理闸门会被自己的 mkdir 打开
    （CodeBuddy 实证、Gemini 复现确认）。

    所以沙箱下的语义是明确的：**写操作一律拒绝**。这不会写生产库
    （路径仍在 TEMP 占位里），但也不会假装成功 —— 假成功比失败更危险，
    它让人以为整条链路真的跑通了。

    只读操作（预检、校验、catalog）不受影响，沙箱里照常可用。
    """
    return {
        "ok": False,
        "error": (
            f"沙箱模式（WORKFLOW_SANDBOX=1）：{op} 是写操作，已拒绝执行。"
            "沙箱只用于验证流程，不写真实寒霜库；"
            "要真实写入请在非沙箱环境（生产服务）下执行。"
        ),
        "sandbox_refused": True,
    }
ASSET_API = "http://hanshuang.xgdr.cc/api"
ASSET_CREDENTIAL_SCRIPT = Path(
    os.environ.get("WORKFLOW_HANSHUANG_IMPORT_SCRIPT", "").strip()
    or (
        r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据\漫剧流水线"
        r"\.workbuddy\skills\hanshuang-asset-import\scripts\import_asset.py"
    )
)

ASSET_ID = r"[A-Za-z0-9][A-Za-z0-9_\-]*"
FULL_REF = re.compile(r"\[@(" + ASSET_ID + r"):([^\]\n]+)\]")
BARE_REF = re.compile(
    r"[\[［]?@([\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9_·\-]{0,60})[\]］]?"
)
SEGMENT_HEAD = re.compile(r"(?m)^分镜(\d+)\s*$")
_ASSET_REGION_LOCKS = {
    "cn": threading.Lock(),
    "databao": threading.Lock(),
    "wan3": threading.Lock(),
}
_ASSET_DB_WRITE_LOCK = threading.Lock()
_RUN_STATE_LOCK = threading.RLock()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _iso_z() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S") + ".000Z"


def _safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", (name or "").strip()) or "未命名"


def _running_processes() -> list[dict]:
    for encoding in ("utf-8", "gbk", "mbcs"):
        try:
            result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq 寒霜AI.exe", "/NH"],
                capture_output=True,
                text=True,
                encoding=encoding,
                errors="replace",
                timeout=10,
            )
        except Exception:
            continue
        processes = []
        for line in result.stdout.splitlines():
            if "寒霜AI" not in line:
                continue
            parts = line.split()
            pid = 0
            if len(parts) > 1:
                try:
                    pid = int(parts[1])
                except ValueError:
                    pid = 0
            processes.append({"pid": pid, "line": line.strip()})
        if processes:
            return processes
    return []


def _load_run(run_id: str) -> dict | None:
    path = RUNS_ROOT / run_id / "run.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_run(state: dict) -> None:
    path = RUNS_ROOT / state["id"] / "run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _add_event(
    state: dict,
    text: str,
    kind: str = "system",
    stdout: str = "",
    data: dict | None = None,
) -> None:
    state.setdefault("events", []).append(
        {
            "at": _now(),
            "role": "assistant",
            "text": text,
            "stage": "import_storyboard",
            "kind": kind,
            "data": {"stdout": stdout, **(data or {})},
        }
    )
    state["updated_at"] = _now()


def _merge_run_state(run_id: str, updater) -> dict | None:
    with _RUN_STATE_LOCK:
        state = _load_run(run_id)
        if not state:
            return None
        updater(state)
        state["updated_at"] = _now()
        _save_run(state)
        return state


def _save_asset_progress(run_id: str, region: str, progress: dict) -> dict | None:
    def updater(state: dict) -> None:
        state.setdefault("hanshuang_asset_imports", {})[region] = progress
        state["hanshuang_asset_import"] = progress

    return _merge_run_state(run_id, updater)


def _storyboard_files(state: dict) -> dict[int, Path]:
    root = Path(state.get("paths", {}).get("storyboard_dir") or "")
    out: dict[int, Path] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.txt")):
        if path.name.startswith("_") or "预演" in path.name:
            continue
        match = re.search(r"-(\d{1,3})-分镜\.txt$", path.name)
        if not match:
            continue
        ep = int(match.group(1))
        if ep > 0 and ep not in out:
            out[ep] = path
    return out


def _split_segments(text: str) -> list[tuple[int, str]]:
    matches = list(SEGMENT_HEAD.finditer(text))
    out = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        out.append((int(match.group(1)), text[match.start():end].strip()))
    return out


def _read_db(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(
        f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=8
    )
    con.execute("PRAGMA query_only=ON")
    return con


def _read_db_write(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path), timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


def _db_info(db_path: Path) -> dict:
    info = {
        "path": str(db_path),
        "exists": db_path.is_file(),
        "bytes": db_path.stat().st_size if db_path.is_file() else 0,
        "wal": (db_path.with_name(db_path.name + "-wal")).is_file(),
        "shm": (db_path.with_name(db_path.name + "-shm")).is_file(),
    }
    return info


def _find_root(con: sqlite3.Connection, drama: str, root_path: Path):
    rows = list(
        con.execute(
            "select id,pid,name,project_path from projects "
            "where pid=0 and (name=? or project_path=?) order by id",
            (drama, str(root_path)),
        )
    )
    if len(rows) == 1:
        return rows[0]
    if len(rows) > 1:
        return {"ambiguous": rows}
    return None


def _create_root_project(
    con: sqlite3.Connection,
    state: dict,
    works_root: Path | None = None,
) -> tuple:
    drama = str(state.get("drama") or "").strip()
    if not drama:
        raise RuntimeError("项目剧名为空，无法创建寒霜项目")
    root_path = Path(works_root or WORKS_ROOT) / _safe_name(drama)
    root_path.mkdir(parents=True, exist_ok=True)
    now = _iso_z()
    cur = con.execute(
        "insert into projects (pid,episode_number,name,story_brief,cover_image_path,"
        "project_path,audio_file_path,subtitle_file_path,plot,image_generation_count,"
        "prefix_id,suffix_id,progress,subtitle_count,image_count,video_count,"
        "created_at,updated_at) values (0,0,?,'',NULL,?,NULL,NULL,?,2,NULL,NULL,0,0,0,0,?,?)",
        (
            drama,
            str(root_path),
            "资产先行 · 工作流自动创建",
            now,
            now,
        ),
    )
    return (
        cur.lastrowid,
        0,
        drama,
        str(root_path),
    )


def ensure_root_project(
    run_id: str,
    apply: bool = False,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if apply and getattr(config, "_SANDBOX_MODE", False):
        return _sandbox_write_refused("寒霜建项目(apply)")
    db_path = Path(db_path or DB_PATH)
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在", "state": state}
    root_path = Path(works_root or WORKS_ROOT) / _safe_name(state.get("drama") or "")
    con = _read_db(db_path)
    try:
        root = _find_root(con, state.get("drama") or "", root_path)
    finally:
        con.close()
    if isinstance(root, dict) and root.get("ambiguous"):
        return {"ok": False, "error": "寒霜里存在多个同名根项目，已中止", "state": state}
    if root:
        return {
            "ok": True,
            "created": False,
            "root_id": root[0],
            "root_name": root[2],
            "root_path": root[3],
            "state": state,
        }
    if not apply:
        return {
            "ok": True,
            "created": False,
            "needs_create": True,
            "root_name": state.get("drama") or "",
            "root_path": str(root_path),
            "state": state,
        }
    if getattr(config, "_SANDBOX_MODE", False):
        return _sandbox_write_refused("寒霜建项目(apply)")
    processes = _running_processes()
    if processes:
        return {
            "ok": False,
            "error": (
                f"寒霜正在运行（{len(processes)} 个进程），不能创建项目。"
                "请先完全退出寒霜AI。"
            ),
            "state": state,
        }
    backup = backup_database(db_path)
    if not backup.get("ok"):
        return {"ok": False, "error": backup.get("error"), "state": state}
    with _ASSET_DB_WRITE_LOCK:
        con = _read_db_write(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            existing = _find_root(con, state.get("drama") or "", root_path)
            if existing:
                root = existing
            else:
                root = _create_root_project(con, state, works_root)
            con.commit()
        except Exception as exc:
            con.rollback()
            return {
                "ok": False,
                "error": f"创建寒霜项目失败，已回滚：{exc}",
                "backup": backup,
                "state": state,
            }
        finally:
            con.close()
    summary = f"已自动创建寒霜根项目：{root[2]}（ID {root[0]}）"
    latest = _merge_run_state(
        run_id,
        lambda current: _add_event(
            current,
            summary,
            kind="stage",
            stdout=summary,
            data={"root_id": root[0], "auto_created": True},
        ),
    )
    return {
        "ok": True,
        "created": True,
        "root_id": root[0],
        "root_name": root[2],
        "root_path": root[3],
        "backup": backup,
        "state": latest or state,
    }


REGION_LABELS = {
    "all": "全部",
    "cn": "国内",
    "databao": "CZ",
    "wan3": "万相",
}


def _load_assets(
    con: sqlite3.Connection, root_id: int | None, region: str = "all"
) -> dict:
    if not root_id:
        return {}
    out = {}
    sql = (
        "select id,name,type,duration,status,updated_at,region "
        "from project_seedance_assets where project_id=? "
    )
    params: list = [root_id]
    if region in ("cn", "databao", "wan3"):
        sql += "and coalesce(region,'cn')=? "
        params.append(region)
    sql += "order by coalesce(updated_at,'') asc"
    for aid, name, typ, dur, st, upd, reg in con.execute(sql, params):
        current = out.get(name)
        if (
            current is None
            or (current.get("status") != "Active" and st == "Active")
            or (
                current.get("status") == st
                and (upd or "") >= (current.get("updated_at") or "")
            )
        ):
            out[name] = {
                "id": aid,
                "type": typ,
                "duration": dur,
                "status": st,
                "updated_at": upd,
                "region": reg or "cn",
            }
    return out


def _load_presets(con: sqlite3.Connection, root_id: int | None) -> dict:
    if not root_id:
        return {}
    out = {}
    for name, typ, ref in con.execute(
        "select name,preset_type,reference_images from presets where project_id=?",
        (root_id,),
    ):
        if name and name not in out:
            out[name] = {"type": typ, "reference_images": ref}
    return out


def _resolve_refs(body: str, assets: dict, presets: dict) -> tuple[str, list, list, list]:
    keep = []

    def stash(match):
        keep.append(match.group(0))
        return f"\x00{len(keep) - 1}\x00"

    protected = FULL_REF.sub(stash, body)
    names = []
    unresolved = []

    def repl(match):
        name = match.group(1).strip()
        hit = assets.get(name)
        if not hit:
            for key, value in assets.items():
                if key.replace(" ", "") == name.replace(" ", ""):
                    hit, name = value, key
                    break
        if not hit:
            if name not in unresolved:
                unresolved.append(name)
            return match.group(0)
        if name not in names:
            names.append(name)
        return f"[@{hit['id']}:{name}]"

    resolved = BARE_REF.sub(repl, protected)
    resolved = re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], resolved)
    preset_names = []
    preset_data = []
    for name in names:
        hit = assets.get(name) or {}
        if hit.get("type") != "image":
            continue
        preset_names.append(name)
        ref = (presets.get(name) or {}).get("reference_images")
        preset_data.append(
            {"name": name, "referenceImages": [ref] if ref else []}
        )
    return resolved, preset_names, preset_data, unresolved


def _build_plan(
    con: sqlite3.Connection,
    state: dict,
    grouping: str = "episode",
    episodes: list[int] | None = None,
    overwrite: bool = False,
    works_root: Path | None = None,
    custom_groups: list[str] | None = None,
    asset_region: str = "all",
) -> dict:
    drama = state.get("drama") or ""
    root_path = Path(works_root or WORKS_ROOT) / _safe_name(drama)
    root = _find_root(con, drama, root_path)
    if isinstance(root, dict) and root.get("ambiguous"):
        return {
            "ok": False,
            "error": "寒霜里存在多个同名根项目，已中止",
            "ambiguous": root["ambiguous"],
        }
    root_id = root[0] if root else None
    root_name = root[2] if root else drama
    asset_region = (
        asset_region if asset_region in ("cn", "databao", "wan3") else "all"
    )
    assets = _load_assets(con, root_id, asset_region)
    presets = _load_presets(con, root_id)
    storyboards = _storyboard_files(state)
    available = sorted(storyboards)
    wanted = set(int(ep) for ep in (episodes or available))
    selected = [ep for ep in available if ep in wanted]
    if not selected:
        return {"ok": False, "error": "没有找到可导入的分镜 TXT"}

    groups = []
    if grouping == "block30":
        chunks = [selected[i : i + 30] for i in range(0, len(selected), 30)]
        for chunk in chunks:
            groups.append({"name": f"{chunk[0]}-{chunk[-1]}", "episodes": chunk})
    elif grouping == "custom":
        specs = [str(item).strip() for item in (custom_groups or []) if str(item).strip()]
        if not specs:
            return {"ok": False, "error": "自定义组合为空，请填写如 1-10,11-25,26-80"}
        used = set()
        for spec in specs:
            match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", spec)
            if match:
                start, end = int(match.group(1)), int(match.group(2))
            elif spec.isdigit():
                start = end = int(spec)
            else:
                return {"ok": False, "error": f"无法识别自定义区间：{spec}"}
            if start > end:
                start, end = end, start
            chunk = [ep for ep in selected if start <= ep <= end]
            if not chunk:
                return {"ok": False, "error": f"自定义区间 {spec} 没有可用分镜"}
            overlap = used & set(chunk)
            if overlap:
                return {
                    "ok": False,
                    "error": f"自定义区间重叠：{spec} 与已有区间重复 {sorted(overlap)[:8]}",
                }
            used.update(chunk)
            name = f"{start}-{end}" if start != end else f"第{start:02d}集"
            groups.append({"name": name, "episodes": chunk})
    else:
        groups = [
            {"name": f"第{ep:02d}集", "episodes": [ep]} for ep in selected
        ]

    children = {}
    if root_id:
        for row in con.execute(
            "select id,pid,name,project_path,subtitle_count,episode_number "
            "from projects where pid=?",
            (root_id,),
        ):
            children[row[2]] = {
                "id": row[0],
                "project_path": row[3],
                "subtitle_count": row[4] or 0,
                "episode_number": row[5] or 0,
            }

    max_order = max((item["episode_number"] for item in children.values()), default=0)
    next_order = max_order
    plans = []
    total_segments = 0
    total_unresolved = 0
    unresolved_names = []
    blockers = []
    for group in groups:
        segments = []
        for ep in group["episodes"]:
            segments.extend(_split_segments(storyboards[ep].read_text(encoding="utf-8")))
        prepared = []
        group_unresolved = []
        for source_idx, body in segments:
            resolved, preset_names, preset_data, unresolved = _resolve_refs(
                body, assets, presets
            )
            for name in unresolved:
                if name not in group_unresolved:
                    group_unresolved.append(name)
            prepared.append(
                {
                    "source_idx": source_idx,
                    "body": resolved,
                    "preset_names": preset_names,
                    "preset_data": preset_data,
                }
            )
        existing = children.get(group["name"])
        action = "create"
        if existing:
            action = "update" if existing["subtitle_count"] == 0 else "blocked"
            if action == "blocked" and overwrite:
                action = "overwrite"
            if action == "blocked":
                blockers.append(
                    f"子项目「{group['name']}」已有 {existing['subtitle_count']} 条分镜；"
                    "默认不覆盖"
                )
        if not prepared:
            action = "blocked"
            blockers.append(f"子项目「{group['name']}」没有识别到分镜段")
        if action == "create":
            next_order += 1
            order = next_order
        elif existing:
            order = existing["episode_number"]
        else:
            order = next_order
        total_segments += len(prepared)
        total_unresolved += len(group_unresolved)
        for name in group_unresolved:
            if name not in unresolved_names:
                unresolved_names.append(name)
        plans.append(
            {
                "name": group["name"],
                "episodes": group["episodes"],
                "action": action,
                "order": order,
                "path": str(root_path / group["name"]),
                "segments": prepared,
                "segment_count": len(prepared),
                "unresolved": group_unresolved[:30],
                "existing_id": existing["id"] if existing else None,
            }
        )
    if not root_id:
        blockers.insert(0, "寒霜里还没有该剧根项目；apply 时会新建")
    if not assets:
        blockers.append("根项目下还没有资产；@ 名称会保留裸文本，资产入库后再回填")
    return {
        "ok": not any("多个同名" in item for item in blockers),
        "drama": drama,
        "root": {
            "id": root_id,
            "name": root_name,
            "path": str(root_path),
            "action": "exists" if root_id else "create",
        },
        "grouping": grouping,
        "custom_groups": [str(item).strip() for item in (custom_groups or []) if str(item).strip()],
        "asset_region": asset_region,
        "episodes": selected,
        "groups": plans,
        "totals": {
            "groups": len(plans),
            "segments": total_segments,
            "unresolved": total_unresolved,
            "assets": len(assets),
            "presets": len(presets),
        },
        "unresolved_names": unresolved_names[:80],
        "blockers": blockers,
        "can_apply": not blockers or all(
            item.startswith(("寒霜里还没有该剧根项目", "根项目下还没有资产"))
            for item in blockers
        ),
    }


def _compact_plan(plan: dict) -> dict:
    compact = {key: value for key, value in plan.items() if key != "groups"}
    compact["groups"] = [
        {key: value for key, value in group.items() if key != "segments"}
        for group in plan.get("groups") or []
    ]
    return compact


def _plan_text(plan: dict) -> str:
    root = plan.get("root") or {}
    totals = plan.get("totals") or {}
    lines = [
        f"剧名：{plan.get('drama')}",
        f"根项目：{'已存在' if root.get('action') == 'exists' else '将新建'} "
        f"{root.get('name') or ''}（{root.get('path') or ''}）",
        f"分组：{'每30集' if plan.get('grouping') == 'block30' else '自定义 ' + ','.join(plan.get('custom_groups') or []) if plan.get('grouping') == 'custom' else '按集'}",
        f"计划：{totals.get('groups', 0)} 个子项目，{totals.get('segments', 0)} 条分镜",
        f"资产：{totals.get('assets', 0)} 个，预设 {totals.get('presets', 0)} 个，"
        f"未解析 @ {totals.get('unresolved', 0)} 处",
    ]
    if plan.get("unresolved_names"):
        lines.append("未解析名称：" + "、".join(plan["unresolved_names"][:20]))
    for blocker in plan.get("blockers") or []:
        lines.append(f"注意：{blocker}")
    return "\n".join(lines)


def preflight(
    run_id: str,
    db_path: Path | None = None,
    works_root: Path | None = None,
    record: bool = True,
) -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    db_path = Path(db_path or DB_PATH)
    processes = _running_processes()
    info = _db_info(db_path)
    storyboards = _storyboard_files(state)
    report = {
        "ok": True,
        "running": bool(processes),
        "processes": processes,
        "db": info,
        "storyboards": {
            "episodes": sorted(storyboards),
            "count": len(storyboards),
        },
        "root": None,
        "children": [],
        "assets": 0,
        "presets": 0,
        "can_apply": False,
    }
    if not info["exists"]:
        report["ok"] = False
        report["error"] = "寒霜数据库不存在"
    else:
        try:
            con = _read_db(db_path)
            tables = {
                row[0]
                for row in con.execute(
                    "select name from sqlite_master where type='table'"
                )
            }
            required = {"projects", "subtitles", "project_seedance_assets", "presets"}
            missing = required - tables
            if missing:
                report["ok"] = False
                report["error"] = "寒霜库缺表：" + "、".join(sorted(missing))
            else:
                root_path = Path(works_root or WORKS_ROOT) / _safe_name(
                    state.get("drama") or ""
                )
                root = _find_root(con, state.get("drama") or "", root_path)
                if isinstance(root, dict) and root.get("ambiguous"):
                    report["root"] = {"ambiguous": root["ambiguous"]}
                elif root:
                    report["root"] = {
                        "id": root[0],
                        "name": root[2],
                        "path": root[3],
                    }
                    report["children"] = [
                        {
                            "id": row[0],
                            "name": row[1],
                            "subtitle_count": row[2],
                        }
                        for row in con.execute(
                            "select id,name,subtitle_count from projects where pid=? order by episode_number",
                            (root[0],),
                        )
                    ]
                    report["assets"] = con.execute(
                        "select count(*) from project_seedance_assets where project_id=?",
                        (root[0],),
                    ).fetchone()[0]
                    report["asset_regions"] = {
                        (row[0] or "cn"): row[1]
                        for row in con.execute(
                            "select coalesce(region,'cn'), count(*) "
                            "from project_seedance_assets where project_id=? "
                            "group by coalesce(region,'cn')",
                            (root[0],),
                        )
                    }
                    report["imported_stuck"] = len(
                        _imported_stuck_rows(con, root[0])
                    )
                    report["presets"] = con.execute(
                        "select count(*) from presets where project_id=?",
                        (root[0],),
                    ).fetchone()[0]
            con.close()
        except Exception as exc:
            report["ok"] = False
            report["error"] = f"只读检查失败：{exc}"
    report["can_apply"] = bool(
        report["ok"]
        and not report["running"]
        and report["storyboards"]["count"] > 0
        and not (isinstance(report.get("root"), dict) and report["root"].get("ambiguous"))
    )
    blockers = []
    if report["running"]:
        blockers.append(
            f"寒霜正在运行（{len(processes)} 个进程），写库前必须完全退出寒霜AI"
        )
    if report.get("root") is None:
        blockers.append("寒霜里还没有该剧根项目；apply 时会新建")
    if report.get("assets") == 0:
        blockers.append("根项目下还没有资产；@ 名称会保留裸文本，资产入库后再回填")
    report["blockers"] = blockers
    lines = [
        f"寒霜：{'运行中（' + str(len(processes)) + ' 个进程，禁止写库）' if processes else '已完全退出，可写库'}",
        f"库：{info['bytes'] / 1024 / 1024:.1f} MB"
        + ("，WAL/SHM 存在" if info["wal"] or info["shm"] else ""),
        f"分镜：{report['storyboards']['count']} 集",
        f"根项目：{report['root']['name'] if isinstance(report.get('root'), dict) and report['root'].get('name') else '未建立'}",
        f"子项目：{len(report['children'])} 个；资产：{report['assets']} 个"
        f"（国内 {report.get('asset_regions',{}).get('cn',0)} / "
        f"CZ {report.get('asset_regions',{}).get('databao',0)} / "
        f"万相 {report.get('asset_regions',{}).get('wan3',0)}）；预设：{report['presets']} 个",
    ]
    if report.get("imported_stuck"):
        lines.append(
            f"导入状态异常：{report['imported_stuck']} 条已导入分镜显示“生成中”，应清空为“—”"
        )
    if report.get("error"):
        lines.append("错误：" + report["error"])
    message = "\n".join(lines)
    if record:
        text = "寒霜落库预检：" + message.replace("\n", " · ")
        latest = _merge_run_state(
            run_id,
            lambda latest: _add_event(latest, text, stdout=message),
        )
        report["state"] = latest or state
    report["message"] = message
    return report


def backup_database(db_path: Path | None = None) -> dict:
    processes = _running_processes()
    if processes:
        return {
            "ok": False,
            "error": f"寒霜仍在运行（{len(processes)} 个进程），先完全退出再备份",
        }
    db_path = Path(db_path or DB_PATH)
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在"}
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = BACKUP_ROOT / stamp
    target.mkdir(parents=True, exist_ok=True)
    copied = []
    try:
        for source in (
            db_path,
            db_path.with_name(db_path.name + "-wal"),
            db_path.with_name(db_path.name + "-shm"),
        ):
            if source.is_file():
                dest = target / source.name
                shutil.copy2(source, dest)
                copied.append({"name": source.name, "bytes": dest.stat().st_size})
    except Exception as exc:
        shutil.rmtree(target, ignore_errors=True)
        return {
            "ok": False,
            "error": f"备份失败，寒霜库可能仍被占用或没有完全退出：{exc}",
        }
    try:
        sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
        manifest = {
            "created_at": _now(),
            "source": str(db_path),
            "backup_dir": str(target),
            "sha256": sha,
            "files": copied,
        }
        (target / "backup.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"ok": True, **manifest}
    except Exception as exc:
        shutil.rmtree(target, ignore_errors=True)
        return {"ok": False, "error": f"备份校验失败：{exc}"}


def backup_with_event(run_id: str) -> dict:
    result = backup_database()
    state = _load_run(run_id) if run_id else None
    if state:
        if result.get("ok"):
            text = (
                f"寒霜库已备份：{result.get('backup_dir')}，"
                f"SHA256 {result.get('sha256', '')[:16]}…"
            )
        else:
            text = "寒霜库备份失败：" + str(result.get("error"))
        latest = _merge_run_state(
            run_id,
            lambda latest: _add_event(
                latest,
                text,
                kind="stage" if result.get("ok") else "error",
                stdout=text,
                data={"backup": result.get("backup_dir"), "ok": result.get("ok")},
            ),
        )
        result["state"] = latest or state
    return result


def import_storyboards(
    run_id: str,
    apply: bool = False,
    grouping: str = "episode",
    episodes: list[int] | None = None,
    custom_groups: list[str] | None = None,
    asset_region: str = "all",
    overwrite: bool = False,
    plan_token: str | None = None,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    if apply and getattr(config, "_SANDBOX_MODE", False):
        return _sandbox_write_refused("寒霜分镜落库(apply)")
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    processes = _running_processes()
    if processes and apply:
        message = (
            f"寒霜正在运行（{len(processes)} 个进程），不能写库。"
            "请先完全退出寒霜AI（不是只关窗口），再执行落库。"
        )
        _add_event(state, "寒霜落库被拒绝：" + message, kind="error", stdout=message)
        _save_run(state)
        return {"ok": False, "error": message, "state": state}
    db_path = Path(db_path or DB_PATH)
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在", "state": state}
    try:
        con = _read_db(db_path)
        plan = _build_plan(
            con,
            state,
            grouping=grouping,
            episodes=episodes,
            overwrite=overwrite,
            works_root=works_root,
            custom_groups=custom_groups,
            asset_region=asset_region,
        )
        con.close()
    except Exception as exc:
        return {"ok": False, "error": f"预检失败：{exc}", "state": state}
    if not plan.get("ok"):
        _add_event(
            state,
            "寒霜落库计划失败：" + str(plan.get("error") or "无法生成计划"),
            kind="error",
            stdout=str(plan.get("error") or ""),
        )
        _save_run(state)
        return {"ok": False, "error": plan.get("error"), "state": state}
    plan["running"] = bool(processes)
    if processes:
        plan.setdefault("blockers", []).insert(
            0,
            f"寒霜正在运行（{len(processes)} 个进程），写库前必须完全退出寒霜AI",
        )
        plan["can_apply"] = False
    plan_text = _plan_text(plan)
    if not apply:
        token = uuid.uuid4().hex
        state["hanshuang_plan"] = {
            "token": token,
            "created_at": _now(),
            "grouping": grouping,
            "custom_groups": plan.get("custom_groups") or [],
            "asset_region": plan.get("asset_region") or "all",
            "episodes": plan["episodes"],
            "groups": [
                {"name": item["name"], "segments": item["segment_count"]}
                for item in plan["groups"]
            ],
            "summary": plan_text,
        }
        _add_event(
            state,
            "寒霜落库试运行完成（未写库）。确认后执行「确认写入寒霜」。",
            stdout=plan_text,
            data={"plan_token": token, "plan": plan["totals"]},
        )
        _save_run(state)
        return {
            "ok": True,
            "dry_run": True,
            "plan": _compact_plan(plan),
            "plan_token": token,
            "message": plan_text,
            "state": state,
        }
    stored = state.get("hanshuang_plan") or {}
    if not plan_token or plan_token != stored.get("token"):
        return {
            "ok": False,
            "error": "没有匹配的试运行计划；请先执行「导入分镜到寒霜」预演",
            "state": state,
        }
    stored_groups = stored.get("groups") or []
    actual_groups = [
        {"name": group["name"], "segments": group["segment_count"]}
        for group in plan["groups"]
    ]
    if (
        stored_groups != actual_groups
        or stored.get("grouping") != grouping
        or (stored.get("custom_groups") or []) != (plan.get("custom_groups") or [])
        or (stored.get("asset_region") or "all") != (plan.get("asset_region") or "all")
        or stored.get("episodes") != plan["episodes"]
    ):
        return {
            "ok": False,
            "error": "分镜文件或分组已变化，请重新执行试运行",
            "state": state,
        }
    if stored.get("created_at"):
        try:
            created = time.mktime(
                time.strptime(stored["created_at"][:19], "%Y-%m-%dT%H:%M:%S")
            )
            if time.time() - created > 1800:
                return {
                    "ok": False,
                    "error": "试运行计划已超过 30 分钟，请重新预演",
                    "state": state,
                }
        except Exception:
            pass
    if not plan.get("can_apply"):
        blockers = "\n".join(plan.get("blockers") or [])
        _add_event(
            state,
            "寒霜落库被阻止：" + (blockers or "计划存在阻塞项"),
            kind="error",
            stdout=blockers,
        )
        _save_run(state)
        return {"ok": False, "error": blockers or "计划存在阻塞项", "state": state}
    backup = backup_database(db_path)
    if not backup.get("ok"):
        return {"ok": False, "error": backup.get("error"), "state": state}
    con = _read_db_write(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        now = _iso_z()
        root_id = plan["root"]["id"]
        root_path = Path(plan["root"]["path"])
        root_path.mkdir(parents=True, exist_ok=True)
        if not root_id:
            cur = con.execute(
                "insert into projects (pid,episode_number,name,story_brief,cover_image_path,"
                "project_path,audio_file_path,subtitle_file_path,plot,image_generation_count,"
                "prefix_id,suffix_id,progress,subtitle_count,image_count,video_count,"
                "created_at,updated_at) values (0,0,?,'',NULL,?,NULL,NULL,?,2,NULL,NULL,0,0,0,0,?,?)",
                (
                    plan["drama"],
                    str(root_path),
                    "3D漫 · 自动落库",
                    now,
                    now,
                ),
            )
            root_id = cur.lastrowid
        inserted_groups = []
        inserted_segments = 0
        for group in plan["groups"]:
            sub_path = Path(group["path"])
            (sub_path / "视频").mkdir(parents=True, exist_ok=True)
            (sub_path / "缩略图").mkdir(parents=True, exist_ok=True)
            srt_path = sub_path / "subtitles.srt"
            existing_id = group.get("existing_id")
            if existing_id:
                sub_id = existing_id
                con.execute(
                    "update projects set subtitle_count=?, subtitle_file_path=?, updated_at=? where id=?",
                    (group["segment_count"], str(srt_path), now, sub_id),
                )
                if group["action"] == "overwrite":
                    con.execute("delete from subtitles where project_id=?", (sub_id,))
            else:
                order = group.get("order") or 1
                cur = con.execute(
                    "insert into projects (pid,episode_number,name,story_brief,cover_image_path,"
                    "project_path,audio_file_path,subtitle_file_path,plot,image_generation_count,"
                    "prefix_id,suffix_id,progress,subtitle_count,image_count,video_count,"
                    "created_at,updated_at) values (?,?,?,'',NULL,?,NULL,?,?,2,NULL,NULL,0,?,0,0,?,?)",
                    (
                        root_id,
                        order,
                        group["name"],
                        str(sub_path),
                        str(srt_path),
                        "3D漫 · 自动落库",
                        group["segment_count"],
                        now,
                        now,
                    ),
                )
                sub_id = cur.lastrowid
            con.execute("delete from subtitles where project_id=?", (sub_id,))
            for idx, segment in enumerate(group["segments"], 1):
                con.execute(
                    "insert into subtitles (project_id,idx,start_time,end_time,video_description,"
                    "optional_image_paths,original_optional_image_urls,selected_preset_names,"
                    "selected_preset_data,has_generated_video,has_generated_images,status,source,vidu_phase) "
                    "values (?,?,'','',?,'[]','[]',?,?,0,0,NULL,'import','idle')",
                    (
                        sub_id,
                        idx,
                        segment["body"],
                        json.dumps(segment["preset_names"], ensure_ascii=False),
                        json.dumps(segment["preset_data"], ensure_ascii=False),
                    ),
                )
                inserted_segments += 1
            with srt_path.open("w", encoding="utf-8") as handle:
                for idx in range(1, group["segment_count"] + 1):
                    handle.write(f"{idx}\n --> \n\n")
            inserted_groups.append(
                {"name": group["name"], "id": sub_id, "segments": group["segment_count"]}
            )
        con.execute("update projects set updated_at=? where id=?", (now, root_id))
        con.commit()
        verify = con.execute(
            "select count(*), coalesce(sum(subtitle_count),0) from projects where pid=?",
            (root_id,),
        ).fetchone()
    except Exception as exc:
        con.rollback()
        return {
            "ok": False,
            "error": f"写入失败，已回滚：{exc}",
            "backup": backup,
            "state": state,
        }
    finally:
        con.close()
    state.pop("hanshuang_plan", None)
    manual = state.setdefault("manual_stages", {})
    manual["import_storyboard"] = {
        "status": "done",
        "note": f"寒霜根项目 {root_id}，{len(inserted_groups)} 个子项目，{inserted_segments} 条分镜；备份 {backup.get('backup_dir')}",
        "at": _now(),
    }
    summary = (
        f"寒霜落库完成：根项目 {root_id}，{len(inserted_groups)} 个子项目，"
        f"{inserted_segments} 条分镜；备份 {backup.get('backup_dir')}。"
        f"校验：子项目 {verify[0]}，分镜 {verify[1]}。"
    )
    _add_event(state, summary, kind="stage", stdout=summary, data={"root_id": root_id})
    _save_run(state)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "at": _now(),
                        "run_id": run_id,
                        "db": str(db_path),
                        "backup": backup.get("backup_dir"),
                        "root_id": root_id,
                        "groups": inserted_groups,
                        "segments": inserted_segments,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except Exception:
        pass
    return {
        "ok": True,
        "applied": True,
        "root_id": root_id,
        "groups": inserted_groups,
        "segments": inserted_segments,
        "backup": backup,
        "message": summary,
        "state": state,
    }


_IMPORTED_STUCK_WHERE = """
    s.source='import' AND s.status=3
    AND COALESCE(s.has_generated_video,0)=0
    AND (s.vidu_task_id IS NULL OR s.vidu_task_id='')
    AND (s.vidu_queue_id IS NULL OR s.vidu_queue_id='')
    AND (s.generate_video_id IS NULL OR s.generate_video_id='')
"""


def _imported_stuck_rows(con: sqlite3.Connection, root_id: int):
    return list(
        con.execute(
            "select s.id, s.project_id, s.idx, p.name "
            "from subtitles s join projects p on p.id=s.project_id "
            "where p.pid=? and " + _IMPORTED_STUCK_WHERE +
            " order by p.episode_number, s.idx",
            (root_id,),
        )
    )


def fix_imported_status(
    run_id: str,
    apply: bool = False,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if apply and getattr(config, "_SANDBOX_MODE", False):
        return _sandbox_write_refused("寒霜状态修正(apply)")
    db_path = Path(db_path or DB_PATH)
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在"}
    processes = _running_processes()
    if processes and apply:
        message = (
            f"寒霜正在运行（{len(processes)} 个进程），不能修复状态。"
            "请先完全退出寒霜AI。"
        )
        _add_event(state, "修复导入状态被拒绝：" + message, kind="error", stdout=message)
        _save_run(state)
        return {"ok": False, "error": message, "state": state}
    try:
        con = _read_db(db_path)
        root_path = Path(works_root or WORKS_ROOT) / _safe_name(
            state.get("drama") or ""
        )
        root = _find_root(con, state.get("drama") or "", root_path)
        if isinstance(root, dict) and root.get("ambiguous"):
            con.close()
            return {"ok": False, "error": "寒霜里存在多个同名根项目，已中止"}
        if not root:
            con.close()
            return {"ok": False, "error": "寒霜里还没有该剧根项目"}
        rows = _imported_stuck_rows(con, root[0])
        con.close()
    except Exception as exc:
        return {"ok": False, "error": f"读取导入状态失败：{exc}"}
    counts = {}
    for _, _, _, name in rows:
        counts[name] = counts.get(name, 0) + 1
    message = (
        f"剧名：{state.get('drama')}\n"
        f"根项目：{root[0]} {root[2]}\n"
        f"待修复：{len(rows)} 条“已导入但未生成视频”的分镜，"
        f"分布在 {len(counts)} 个子项目\n"
        "修复动作：只把这些行的 status 从 3(生成中) 清空为 NULL(—)，"
        "不动已生成视频、排队任务或资产绑定。"
    )
    if counts:
        message += "\n分布：" + "、".join(
            f"{name} {count}" for name, count in sorted(counts.items())[:20]
        )
    if not apply:
        _add_event(
            state,
            "导入生成状态修复试运行：待修复 " + str(len(rows)) + " 条（未写库）",
            stdout=message,
            data={"imported_stuck": len(rows)},
        )
        _save_run(state)
        return {
            "ok": True,
            "dry_run": True,
            "count": len(rows),
            "groups": counts,
            "message": message,
            "state": state,
        }
    if not rows:
        return {
            "ok": True,
            "count": 0,
            "message": "没有需要修复的导入状态",
            "state": state,
        }
    backup = backup_database(db_path)
    if not backup.get("ok"):
        return {"ok": False, "error": backup.get("error"), "state": state}
    con = _read_db_write(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "update subtitles set status=NULL where id in ("
            "select s.id from subtitles s join projects p on p.id=s.project_id "
            "where p.pid=? and " + _IMPORTED_STUCK_WHERE + ")",
            (root[0],),
        )
        con.commit()
        remaining = con.execute(
            "select count(*) from subtitles s join projects p on p.id=s.project_id "
            "where p.pid=? and " + _IMPORTED_STUCK_WHERE,
            (root[0],),
        ).fetchone()[0]
    except Exception as exc:
        con.rollback()
        return {"ok": False, "error": f"修复失败，已回滚：{exc}", "state": state}
    finally:
        con.close()
    summary = (
        f"已修复导入生成状态：{len(rows)} 条从“生成中”清空为“—”，"
        f"剩余 {remaining} 条。备份：{backup.get('backup_dir')}"
    )
    _add_event(state, summary, kind="stage", stdout=summary, data={"fixed": len(rows)})
    _save_run(state)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "at": _now(),
                        "run_id": run_id,
                        "action": "fix_imported_status",
                        "root_id": root[0],
                        "fixed": len(rows),
                        "backup": backup.get("backup_dir"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except Exception:
        pass
    return {
        "ok": True,
        "count": len(rows),
        "remaining": remaining,
        "backup": backup,
        "message": summary,
        "state": state,
    }


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
ASSET_KIND_BY_DIR = {
    "character": "人物",
    "location": "场景",
    "scene": "场景",
    "item": "道具",
    "prop": "道具",
}
ASSET_KIND_ORDER = {"人物": 0, "场景": 1, "道具": 2, "预演": 3, "未分类": 4}
PREVIZ_SEGMENT_RE = re.compile(r"^E\d{2,3}_\d{2,3}$")
PREVIZ_STEM_RE = re.compile(r"^E(\d{2,3})_(\d{2,3})$")


def preview_asset_name(path: Path) -> str:
    match = PREVIZ_STEM_RE.fullmatch(path.stem)
    if match:
        # 与预演图片实际文件名一致：E01_01.png -> E01_01
        return f"E{int(match.group(1)):02d}_{int(match.group(2)):02d}"
    return path.stem


def _local_asset_images(state: dict) -> list[Path]:
    base = (
        Path(config.MANJU)
        / "02_资产库"
        / (state.get("style_dir") or "")
        / (state.get("drama") or "")
        / "01_资产清单"
        / "images"
    )
    if not base.is_dir():
        return []
    images = []
    for path in base.rglob("*"):
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            if any(part in {"99_历史版本", "_备份", "_归档"} for part in path.parts):
                continue
            images.append(path)
    return sorted(images)


def _previz_asset_images(state: dict) -> list[Path]:
    previz_root = (
        Path(state.get("paths", {}).get("storyboard_dir") or "") / "_预演"
    )
    upload_dir = previz_root / "_寒霜上传_分镜图"
    if upload_dir.is_dir():
        images = sorted(
            path
            for path in upload_dir.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        )
        if images:
            return images
    if previz_root.is_dir():
        images = sorted(
            path
            for path in previz_root.iterdir()
            if path.is_file()
            and path.suffix.lower() in IMAGE_SUFFIXES
            and PREVIZ_SEGMENT_RE.fullmatch(path.stem)
        )
        if images:
            return images
    fallback = []
    for item in (state.get("previz_batch") or {}).get("results", {}).values():
        output = Path(item.get("output_path") or "")
        if not output.is_dir():
            continue
        fallback.extend(
            path
            for path in output.iterdir()
            if path.is_file()
            and path.suffix.lower() in IMAGE_SUFFIXES
            and PREVIZ_SEGMENT_RE.fullmatch(path.stem)
        )
    return sorted({path.resolve(): path for path in fallback}.values())


def _manifest_asset_info(state: dict) -> dict[str, str]:
    path = Path(state.get("paths", {}).get("asset_json") or "")
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    info = {}
    for key, field, kind in (
        ("人物设定", "角色名称", "人物"),
        ("场景设定", "场景名称", "场景"),
        ("道具设定", "道具名称", "道具"),
    ):
        for item in data.get(key) or []:
            name = str(item.get(field) or "").strip()
            if name:
                info[name] = kind
    return info


def _asset_candidates(state: dict, existing: dict) -> list[dict]:
    manifest = _manifest_asset_info(state)
    grouped = {}
    for path in _local_asset_images(state):
        grouped.setdefault(path.stem, []).append(("asset", path))
    for path in _previz_asset_images(state):
        grouped.setdefault(preview_asset_name(path), []).append(("previz", path))
    candidates = []
    for name in sorted(grouped):
        paths = grouped[name]
        source, path = paths[0]
        kind = (
            "预演"
            if source == "previz"
            else manifest.get(name)
            or ASSET_KIND_BY_DIR.get(path.parent.name.casefold(), "未分类")
        )
        current = existing.get(name) or {}
        candidates.append(
            {
                "name": name,
                "path": path,
                "kind": kind,
                "source": source,
                "listed": name in manifest and source == "asset",
                "existing": name in existing,
                "existing_status": current.get("status"),
                "duplicate_files": len(paths),
            }
        )
    return candidates


def _asset_plan_fingerprint(candidates: list[dict], existing: dict) -> str:
    rows = []
    for item in candidates:
        path = item["path"]
        stat = path.stat()
        current = existing.get(item["name"]) or {}
        rows.append(
            [
                item["name"],
                str(path.resolve()),
                item["kind"],
                item["source"],
                item["listed"],
                stat.st_size,
                stat.st_mtime_ns,
                current.get("id"),
                current.get("status"),
            ]
        )
    return hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def dedupe_assets(
    run_id: str,
    region: str = "cn",
    apply: bool = False,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    region = region if region in _ASSET_REGION_LOCKS else "cn"
    if not _ASSET_REGION_LOCKS[region].acquire(blocking=False):
        return {
            "ok": False,
            "error": f"{REGION_LABELS[region]}资产库正在同步，请等待该库当前任务结束",
        }
    try:
        return _dedupe_assets_apply(
            run_id,
            region=region,
            apply=apply,
            db_path=db_path,
            works_root=works_root,
        )
    finally:
        _ASSET_REGION_LOCKS[region].release()


def _dedupe_assets_apply(
    run_id: str,
    region: str = "cn",
    apply: bool = False,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    region = region if region in ("cn", "databao", "wan3") else "cn"
    if apply:
        if getattr(config, "_SANDBOX_MODE", False):
            return _sandbox_write_refused("寒霜资产去重(apply)")
        processes = _running_processes()
        if processes:
            return {
                "ok": False,
                "error": f"寒霜正在运行（{len(processes)} 个进程），请先完全退出",
            }
    db_path = Path(db_path or DB_PATH)
    con = _read_db(db_path)
    try:
        root_path = Path(works_root or WORKS_ROOT) / _safe_name(
            state.get("drama") or ""
        )
        root = _find_root(con, state.get("drama") or "", root_path)
        if not root:
            return {"ok": False, "error": "寒霜里还没有该剧根项目"}
        rows = con.execute(
            "select id,name,status,created_at,updated_at "
            "from project_seedance_assets where project_id=? and region=?",
            (root[0], region),
        ).fetchall()
    finally:
        con.close()
    grouped = {}
    for row in rows:
        grouped.setdefault(row[1], []).append(row)
    remove_ids = []
    groups = 0
    for name, items in grouped.items():
        if len(items) <= 1:
            continue
        groups += 1
        keep = max(
            items,
            key=lambda item: (
                1 if item[2] == "Active" else 0,
                item[4] or "",
                item[3] or "",
                item[0],
            ),
        )
        remove_ids.extend(item[0] for item in items if item[0] != keep[0])
    preview = {
        "ok": True,
        "dry_run": not apply,
        "region": region,
        "root_id": root[0],
        "total": len(rows),
        "unique": len(grouped),
        "duplicate_groups": groups,
        "duplicate_rows": len(remove_ids),
        "message": (
            f"资产库 {REGION_LABELS[region]}：共 {len(rows)} 条，"
            f"唯一资产 {len(grouped)} 个，重复组 {groups} 个，"
            f"可清理 {len(remove_ids)} 条"
        ),
        "state": state,
    }
    if not apply or not remove_ids:
        return preview
    backup = backup_database(db_path)
    if not backup.get("ok"):
        return {"ok": False, "error": backup.get("error"), "state": state}
    with _ASSET_DB_WRITE_LOCK:
        con = _read_db_write(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            for asset_id in remove_ids:
                con.execute(
                    "delete from project_seedance_assets where project_id=? and id=?",
                    (root[0], asset_id),
                )
            con.commit()
        except Exception as exc:
            con.rollback()
            return {
                "ok": False,
                "error": f"清理重复资产失败，已回滚：{exc}",
                "state": state,
            }
        finally:
            con.close()
    summary = (
        f"已清理重复资产：删除 {len(remove_ids)} 条，保留唯一资产 "
        f"{len(grouped)} 个；备份 {backup.get('backup_dir')}"
    )
    latest_state = _merge_run_state(
        run_id,
        lambda latest: _add_event(latest, summary, kind="system", stdout=summary),
    )
    return {
        **preview,
        "ok": True,
        "dry_run": False,
        "removed": len(remove_ids),
        "backup": backup,
        "message": summary,
        "state": latest_state or state,
    }


def plan_asset_import(run_id: str, region: str = "cn") -> dict:
    region = region if region in _ASSET_REGION_LOCKS else "cn"
    if not _ASSET_REGION_LOCKS[region].acquire(blocking=False):
        return {
            "ok": False,
            "error": f"{REGION_LABELS[region]}资产库正在同步，请等待该库当前任务结束",
        }
    try:
        return _plan_asset_import(run_id, region)
    finally:
        _ASSET_REGION_LOCKS[region].release()


def _plan_asset_import(run_id: str, region: str = "cn") -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    region = region if region in ("cn", "databao", "wan3") else "cn"
    db_path = DB_PATH
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在"}
    try:
        con = _read_db(db_path)
        root_path = WORKS_ROOT / _safe_name(state.get("drama") or "")
        root = _find_root(con, state.get("drama") or "", root_path)
        if isinstance(root, dict) and root.get("ambiguous"):
            con.close()
            return {"ok": False, "error": "寒霜里存在多个同名根项目，已中止"}
        if not root:
            con.close()
            return {
                "ok": False,
                "needs_project": True,
                "error": "寒霜里还没有该剧根项目，可先自动创建项目再导资产",
            }
        existing = _load_assets(con, root[0], region)
        con.close()
    except Exception as exc:
        return {"ok": False, "error": f"读取寒霜资产失败：{exc}"}
    candidates = _asset_candidates(state, existing)
    listed = [item for item in candidates if item["listed"]]
    unlisted = [
        item
        for item in candidates
        if item["source"] == "asset" and not item["listed"]
    ]
    preview_items = [item for item in candidates if item["source"] == "previz"]
    new_items = [item for item in candidates if not item["existing"]]
    skipped = [item for item in candidates if item["existing"]]
    duplicates = [item["name"] for item in candidates if item["duplicate_files"] > 1]
    new_kind_counts = {}
    for item in new_items:
        new_kind_counts[item["kind"]] = new_kind_counts.get(item["kind"], 0) + 1
    fingerprint = _asset_plan_fingerprint(candidates, existing)
    mode = {
        "cn": "云端 /createAssetOnly（region=cn）+ /getAssetStatus",
        "databao": "云端 /createDatabaoAssetOnly + /getDatabaoAssetStatus",
        "wan3": "云端 /upload（profile=wan3）+ 本地直存 region=wan3，状态 Active",
    }[region]
    summary_lines = [
        f"剧名：{state.get('drama')}",
        f"根项目：{root[0]} {root[2]}",
        f"目标库：{REGION_LABELS[region]}（{region}）",
        f"上传方式：{mode}",
        f"本地资产图：{len(listed) + len(unlisted)} 张；预演段图 "
        f"{len(preview_items)} 张；清单内 {len(listed)}，清单外 {len(unlisted)}"
        f"（也可选择导入）；当前库已有 {len(skipped)}；本次可选新增 {len(new_items)}",
    ]
    if duplicates:
        summary_lines.append("同图名重复：" + "、".join(duplicates[:10]))
    if unlisted:
        summary_lines.append(
            "清单外图名（按所在文件夹识别类型）："
            + "、".join(item["name"] for item in unlisted[:20])
        )
    if not candidates:
        summary_lines.append("警告：没有找到本地资产图目录")
    summary = "\n".join(summary_lines)
    token = uuid.uuid4().hex
    plan_obj = {
        "token": token,
        "fingerprint": fingerprint,
        "created_at": _now(),
        "region": region,
        "root_id": root[0],
        "images": len(candidates),
        "asset_images": len(listed) + len(unlisted),
        "previz_images": len(preview_items),
        "matched": len(listed),
        "new": len(new_items),
        "skipped": len(skipped),
        "unmatched": len(unlisted),
        "preview": len(preview_items),
        "kind_counts": new_kind_counts,
        "items": [
            {
                "name": item["name"],
                "type": item["kind"],
                "source": item["source"],
                "listed": item["listed"],
                "existing": item["existing"],
                "existing_status": item["existing_status"],
                "duplicate_files": item["duplicate_files"],
            }
            for item in candidates
        ],
        "summary": summary,
    }

    def updater(latest: dict) -> None:
        latest.setdefault("hanshuang_asset_plans", {})[region] = plan_obj
        latest["hanshuang_asset_plan"] = plan_obj
        latest.setdefault("hanshuang_asset_imports", {}).pop(region, None)
        previous_import = latest.get("hanshuang_asset_import") or {}
        if previous_import.get("region") == region:
            latest.pop("hanshuang_asset_import", None)
        if new_items:
            latest.setdefault("manual_stages", {})["import_assets"] = {
                "status": "pending",
                "note": (
                    f"资产库 {region}：待同步 {len(new_items)} 个"
                    f"（预演段图 {len(preview_items)} 个）"
                ),
                "at": _now(),
            }
        _add_event(
            latest,
            f"资产导入试运行（{REGION_LABELS[region]}）：可选新增 {len(new_items)} 个，"
            f"其中预演段图 {len(preview_items)} 个，清单外 {len(unlisted)} 个，"
            f"已有 {len(skipped)} 个（未上传）",
            stdout=summary,
            data={"asset_region": region, "plan_token": token},
        )

    latest_state = _merge_run_state(run_id, updater)
    if not latest_state:
        return {"ok": False, "error": "流水线状态写入失败"}
    return {
        "ok": True,
        "dry_run": True,
        "region": region,
        "root_id": root[0],
        "images": len(candidates),
        "asset_images": len(listed) + len(unlisted),
        "previz_images": len(preview_items),
        "matched": len(listed),
        "new": len(new_items),
        "skipped": len(skipped),
        "unmatched": len(unlisted),
        "preview": len(preview_items),
        "kind_counts": new_kind_counts,
        "items": plan_obj["items"],
        "summary": summary,
        "plan_token": token,
        "state": latest_state,
    }


def _activation_code() -> str:
    if not ASSET_CREDENTIAL_SCRIPT.is_file():
        raise RuntimeError("找不到本机寒霜上传凭据脚本")
    text = ASSET_CREDENTIAL_SCRIPT.read_text(encoding="utf-8", errors="replace")
    match = re.search(r'(?m)^\s*ACT\s*=\s*["\']([^"\']+)["\']', text)
    if not match:
        raise RuntimeError("本机寒霜上传凭据脚本里没有 ACT")
    return match.group(1)


def _device_machine_id(db_path: Path) -> str:
    con = _read_db(db_path)
    row = con.execute(
        "select data1,data2,data3 from device_info limit 1"
    ).fetchone()
    con.close()
    if not row:
        raise RuntimeError("寒霜 device_info 为空")
    return hashlib.sha256(("%s-%s-%s" % row).encode()).hexdigest()[:32].upper()


def _post_asset_json(path: str, body: dict, timeout: int = 120) -> dict:
    request = urllib.request.Request(
        ASSET_API + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(data.get("message") or f"寒霜接口失败 code={data.get('code')}")
    return data.get("data") or {}


def _upload_asset_file(
    path: Path, machine_id: str, activate_code: str, profile: str | None = None
) -> dict:
    boundary = "----" + uuid.uuid4().hex
    content_type = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
    }.get(path.suffix.lower(), "application/octet-stream")
    chunks = []

    def add_field(name: str, value: str) -> None:
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
                f"\r\n\r\n{value}\r\n"
            ).encode("utf-8")
        )

    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{path.name}"\r\nContent-Type: {content_type}\r\n\r\n'
        ).encode("utf-8")
    )
    chunks.append(path.read_bytes())
    chunks.append(b"\r\n")
    add_field("machine_id", machine_id)
    add_field("activate_code", activate_code)
    if profile:
        add_field("profile", profile)
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    request = urllib.request.Request(
        ASSET_API + "/upload",
        data=b"".join(chunks),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        data = json.loads(response.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(data.get("message") or "寒霜上传失败")
    return data.get("data") or {}


def _create_asset(
    region: str,
    url: str,
    name: str,
    machine_id: str,
    activate_code: str,
    project_id: int,
    asset_type: str = "Image",
) -> dict:
    body = {
        "url": url,
        "name": name,
        "machine_id": machine_id,
        "activate_code": activate_code,
        "assetType": asset_type,
        "projectId": project_id,
    }
    if region == "cn":
        body["region"] = "cn"
        return _post_asset_json("/createAssetOnly", body)
    if region == "databao":
        return _post_asset_json("/createDatabaoAssetOnly", body)
    raise RuntimeError("该资产库不支持云端创建")


def _asset_status(
    region: str, asset_id: str, machine_id: str, activate_code: str
) -> dict:
    body = {
        "assetId": asset_id,
        "machine_id": machine_id,
        "activate_code": activate_code,
    }
    if region == "cn":
        body["region"] = "cn"
        return _post_asset_json("/getAssetStatus", body, timeout=60)
    if region == "databao":
        return _post_asset_json("/getDatabaoAssetStatus", body, timeout=60)
    raise RuntimeError("该资产库不支持状态查询")


def _poll_asset_status(
    region: str,
    asset_id: str,
    machine_id: str,
    activate_code: str,
    timeout: int = 180,
) -> tuple[str, dict]:
    deadline = time.time() + timeout
    status = "Processing"
    detail = {}
    while time.time() < deadline:
        time.sleep(3)
        detail = _asset_status(region, asset_id, machine_id, activate_code)
        status = detail.get("status") or status
        if status in ("Active", "Failed", "Rejected", "Error"):
            break
    return status, detail


def _upload_one_asset(
    path: Path,
    name: str,
    region: str,
    project_id: int,
    machine_id: str,
    activate_code: str,
    asset_type: str = "Image",
) -> dict:
    uploaded = _upload_asset_file(
        path,
        machine_id,
        activate_code,
        "wan3" if region == "wan3" else None,
    )
    url = str(uploaded.get("url") or "")
    if not url:
        raise RuntimeError("上传接口未返回 URL")
    if region == "wan3":
        if not re.match(r"^https?://", url):
            raise RuntimeError("万相上传未返回公网 URL")
        return {
            "name": name,
            "asset_id": f"wan-{uuid.uuid4()}",
            "url": url,
            "status": "Active",
            "region": "wan3",
            "duration": uploaded.get("duration") or 0,
            "error": None,
        }
    created = _create_asset(
        region,
        url,
        name,
        machine_id,
        activate_code,
        project_id,
        asset_type=asset_type,
    )
    asset_id = created.get("assetId")
    if not asset_id:
        raise RuntimeError("创建资产未返回 assetId")
    status = created.get("status") or "Processing"
    detail = created
    if status not in ("Active", "Failed", "Rejected", "Error"):
        status, detail = _poll_asset_status(
            region, asset_id, machine_id, activate_code
        )
    return {
        "name": name,
        "asset_id": asset_id,
        "url": url,
        "status": status,
        "region": region,
        "duration": 0,
        "error": detail.get("errorMsg") or detail.get("message"),
    }


def import_assets(
    run_id: str,
    region: str = "cn",
    apply: bool = False,
    plan_token: str | None = None,
    limit: int | None = None,
    names: list[str] | None = None,
    db_path: Path | None = None,
    works_root: Path | None = None,
    require_all_groups: bool = True,
) -> dict:
    if apply and getattr(config, "_SANDBOX_MODE", False):
        return _sandbox_write_refused("寒霜资产导入(apply)")
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = (((state.get("stages") or {}).get("asset_gen") or {}).get("result") or {})
    groups = result.get("groups") or {}
    missing = [
        label
        for group, label in (
            ("character", "人物"),
            ("location", "场景"),
            ("item", "道具"),
        )
        if (groups.get(group) or {}).get("status") != "approved"
    ]
    if missing and require_all_groups:
        detail = (
            "人物必须先逐张完成终审；"
            if "人物" in missing
            else ""
        )
        return {
            "ok": False,
            "error": (
                f"{'、'.join(missing)}组还没有拍板。"
                f"{detail}场景和道具回图齐后会自动通过，全部通过后再导资产。"
            ),
        }
    if not apply:
        return plan_asset_import(run_id, region)
    region = region if region in _ASSET_REGION_LOCKS else "cn"
    if not _ASSET_REGION_LOCKS[region].acquire(blocking=False):
        return {
            "ok": False,
            "error": f"{REGION_LABELS[region]}资产库正在同步，可切换其他库继续",
        }
    try:
        return _import_assets_apply(
            run_id,
            region=region,
            plan_token=plan_token,
            limit=limit,
            names=names,
            db_path=db_path,
            works_root=works_root,
        )
    finally:
        _ASSET_REGION_LOCKS[region].release()


def _import_assets_apply(
    run_id: str,
    region: str = "cn",
    plan_token: str | None = None,
    limit: int | None = None,
    names: list[str] | None = None,
    db_path: Path | None = None,
    works_root: Path | None = None,
) -> dict:
    state = _load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    region = region if region in ("cn", "databao", "wan3") else "cn"
    processes = _running_processes()
    if processes:
        message = (
            f"寒霜正在运行（{len(processes)} 个进程），不能写资产库。"
            "请先完全退出寒霜AI。"
        )
        latest = _merge_run_state(
            run_id,
            lambda latest: _add_event(
                latest,
                "资产导入被拒绝：" + message,
                kind="error",
                stdout=message,
            ),
        )
        return {"ok": False, "error": message, "state": latest or state}
    plan = (state.get("hanshuang_asset_plans") or {}).get(region) or {}
    legacy_plan = state.get("hanshuang_asset_plan") or {}
    if not plan and legacy_plan.get("region") == region:
        plan = legacy_plan
    if not plan_token or plan_token != plan.get("token"):
        return {
            "ok": False,
            "error": "没有匹配的资产导入计划；请先试运行",
            "state": state,
        }
    if plan.get("region") != region:
        return {"ok": False, "error": "资产库选择与计划不一致，请重新试运行", "state": state}
    db_path = Path(db_path or DB_PATH)
    try:
        con = _read_db(db_path)
        root_path = Path(works_root or WORKS_ROOT) / _safe_name(
            state.get("drama") or ""
        )
        root = _find_root(con, state.get("drama") or "", root_path)
        if not root:
            con.close()
            return {"ok": False, "error": "寒霜里还没有该剧根项目"}
        existing = _load_assets(con, root[0], region)
        con.close()
    except Exception as exc:
        return {"ok": False, "error": f"读取资产库失败：{exc}"}
    candidates = _asset_candidates(state, existing)
    try:
        fingerprint = _asset_plan_fingerprint(candidates, existing)
    except Exception as exc:
        return {"ok": False, "error": f"读取本地资产图失败：{exc}", "state": state}
    if fingerprint != plan.get("fingerprint"):
        return {
            "ok": False,
            "error": "资产图、文件版本或目标库已变化，请重新试运行资产导入计划",
            "state": state,
        }
    new_items = [item for item in candidates if not item["existing"]]
    new_names = {item["name"] for item in new_items}
    if len(new_items) != int(plan.get("new") or 0):
        return {
            "ok": False,
            "error": "可导入资产数量已变化，请重新试运行资产导入计划",
            "state": state,
        }
    if isinstance(names, str):
        names = [names]
    requested_names = {str(name) for name in (names or [])} or new_names
    unknown = sorted(requested_names - new_names)
    if unknown:
        return {
            "ok": False,
            "error": "选择中包含已存在或计划外的资产：" + "、".join(unknown[:20]),
            "state": state,
        }
    selected_items = [item for item in new_items if item["name"] in requested_names]
    if limit:
        selected_items = selected_items[: max(1, int(limit))]
    if not selected_items:
        return {"ok": True, "count": 0, "message": "没有需要上传的资产", "state": state}
    selected_names = [item["name"] for item in selected_items]
    try:
        activate_code = _activation_code()
        machine_id = _device_machine_id(db_path)
    except Exception as exc:
        return {"ok": False, "error": f"本机上传凭据不可用：{exc}", "state": state}
    backup = backup_database(db_path)
    if not backup.get("ok"):
        return {"ok": False, "error": backup.get("error"), "state": state}
    progress = {
        "status": "running",
        "region": region,
        "total": len(selected_items),
        "done": 0,
        "active": 0,
        "failed": 0,
        "started_at": _now(),
        "updated_at": _now(),
        "recent": [],
    }
    _save_asset_progress(run_id, region, progress)
    results = []
    with ThreadPoolExecutor(max_workers=min(5, len(selected_items))) as pool:
        futures = {
            pool.submit(
                _upload_one_asset,
                item["path"],
                item["name"],
                region,
                root[0],
                machine_id,
                activate_code,
            ): item["name"]
            for item in selected_items
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                item_result = future.result()
            except Exception as exc:
                item_result = {
                    "name": name,
                    "asset_id": None,
                    "url": "",
                    "status": "Failed",
                    "region": region,
                    "duration": 0,
                    "error": str(exc),
                }
            results.append(item_result)
            progress["done"] = len(results)
            progress["active"] = sum(
                1 for item in results if item.get("status") == "Active"
            )
            progress["failed"] = len(results) - progress["active"]
            progress["updated_at"] = _now()
            progress["recent"] = (
                progress.get("recent") or []
                + [
                    {
                        "name": item_result["name"],
                        "status": item_result.get("status"),
                        "error": item_result.get("error"),
                    }
                ]
            )[-6:]
            if (
                len(results) % 5 == 0
                or item_result.get("status") != "Active"
                or len(results) == len(selected_items)
            ):
                _save_asset_progress(run_id, region, progress)
    now = _iso_z()
    with _ASSET_DB_WRITE_LOCK:
        con = _read_db_write(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            for item in results:
                if not item.get("asset_id"):
                    continue
                finaly_url = (
                    f"asset://{item['asset_id']}"
                    if region in ("cn", "databao")
                    else item["url"]
                )
                con.execute(
                    "insert or replace into project_seedance_assets "
                    "(id,project_id,name,url,finaly_url,type,duration,status,"
                    "created_at,updated_at,region) values (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        item["asset_id"],
                        root[0],
                        item["name"],
                        item["url"],
                        finaly_url,
                        "image",
                        item.get("duration") or 0,
                        item.get("status") or "Processing",
                        now,
                        now,
                        region,
                    ),
                )
            con.commit()
        except Exception as exc:
            con.rollback()
            progress["status"] = "failed"
            progress["error"] = str(exc)
            progress["finished_at"] = _now()
            progress["updated_at"] = progress["finished_at"]
            latest = _save_asset_progress(run_id, region, progress)
            return {
                "ok": False,
                "error": f"资产写库失败，已回滚：{exc}",
                "state": latest or state,
            }
        finally:
            con.close()
    active = progress["active"]
    failed = progress["failed"]
    complete = (
        not limit
        and active == len(results)
        and len(results) == len(new_names)
        and set(selected_names) == new_names
    )
    progress["status"] = (
        "done" if complete else ("partial" if active else "failed")
    )
    progress["finished_at"] = _now()
    progress["updated_at"] = progress["finished_at"]
    summary = (
        f"资产导入完成（{REGION_LABELS[region]}）：提交 {len(results)} 个，"
        f"Active {active} 个，其它/失败 {failed} 个；备份 {backup.get('backup_dir')}"
    )
    region_note = (
        f"{REGION_LABELS[region]}：上传 {len(results)} 个，Active {active} 个"
    )

    def updater(latest: dict) -> None:
        latest.setdefault("hanshuang_asset_imports", {})[region] = progress
        latest["hanshuang_asset_import"] = progress
        plans = latest.setdefault("hanshuang_asset_plans", {})
        plans.pop(region, None)
        legacy = latest.get("hanshuang_asset_plan") or {}
        if legacy.get("region") == region:
            latest.pop("hanshuang_asset_plan", None)
        notes = latest.setdefault("hanshuang_asset_notes", {})
        notes[region] = region_note
        running_other = any(
            item.get("status") == "running"
            for other_region, item in latest.get("hanshuang_asset_imports", {}).items()
            if other_region != region
        )
        other_plan_pending = any(
            int((item or {}).get("new") or 0) > 0
            for other_region, item in latest.get("hanshuang_asset_plans", {}).items()
            if other_region != region
        )
        manual = latest.setdefault("manual_stages", {})
        manual["import_assets"] = {
            "status": (
                "done"
                if complete and not running_other and not other_plan_pending
                else "pending"
            ),
            "note": "；".join(
                f"{REGION_LABELS[item_region]}：{notes[item_region]}"
                if not notes[item_region].startswith(f"{REGION_LABELS[item_region]}：")
                else notes[item_region]
                for item_region in ("cn", "databao", "wan3")
                if item_region in notes
            )
            + ("；其它资产库仍有待同步计划" if other_plan_pending else ""),
            "at": _now(),
        }
        _add_event(
            latest,
            summary,
            kind="stage" if complete else ("error" if failed else "system"),
            stdout=summary,
        )

    latest_state = _merge_run_state(run_id, updater)
    if not latest_state:
        return {"ok": False, "error": "资产导入状态写入失败", "state": state}
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "at": _now(),
                        "run_id": run_id,
                        "action": "import_assets",
                        "region": region,
                        "count": len(results),
                        "active": active,
                        "failed": failed,
                        "backup": backup.get("backup_dir"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except Exception:
        pass
    return {
        "ok": active > 0,
        "applied": True,
        "region": region,
        "count": len(results),
        "active": active,
        "failed": failed,
        "results": results,
        "backup": backup,
        "message": summary,
        "state": latest_state,
    }

