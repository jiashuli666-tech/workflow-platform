# -*- coding: utf-8 -*-
"""「交付包」工序执行器。

老板 2026-11-26 拍板：**A 树管生产、B 树管成品，两棵保持分开**。
所以这个执行器不碰全局 MANJU，只认 `projects.json` 里该项目自己的
`deliver_dir`（本来就指着 B 树的 04_成片）。

做三件事：
1. 扫交付目录，把文件按类别数清楚（成片 / 分镜原片 / 字幕 / 清单 / 封面）
2. 对照项目卡上的总集数，报出**缺哪几集**
3. 只在你明确要求时才写清单文件，默认只读

注意：不移动、不复制、不改名任何现有文件。
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from . import register
from .base import RunContext, fail, ok, write_file_safely

PROJECTS_FILE = Path(__file__).resolve().parent.parent / "projects.json"

VIDEO = {".mp4", ".mov", ".mkv", ".avi"}
SUBTITLE = {".srt", ".ass", ".vtt"}
IMAGE = {".jpg", ".jpeg", ".png", ".webp"}
SHEET = {".csv", ".xlsx", ".xls"}


def _load_projects() -> list[dict]:
    try:
        return json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _find_project(drama: str) -> dict | None:
    """按剧名找项目卡。允许前后缀差异，取最长匹配。"""
    if not drama:
        return None
    best, best_len = None, 0
    for project in _load_projects():
        name = str(project.get("name") or "")
        if not name:
            continue
        if name == drama:
            return project
        shorter, longer = (name, drama) if len(name) < len(drama) else (drama, name)
        if shorter and shorter in longer and len(shorter) > best_len:
            best, best_len = project, len(shorter)
    return best


def _episode_number(path: Path) -> int | None:
    """从文件名里抠集号。成片常见命名：`12.mp4`、`第12集.mp4`、`E12.mp4`。"""
    stem = path.stem
    patterns = (
        r"^(\d{1,4})$",
        r"[Ee](\d{1,4})",
        r"第\s*(\d{1,4})\s*集",
        r"^(\d{1,4})[-_ ]",
    )
    for pattern in patterns:
        match = re.search(pattern, stem)
        if match:
            return int(match.group(1))
    return None


def _classify(files: list[Path], root: Path):
    buckets = {"video": [], "subtitle": [], "image": [], "sheet": [], "other": []}
    for f in files:
        ext = f.suffix.lower()
        if ext in VIDEO:
            buckets["video"].append(f)
        elif ext in SUBTITLE:
            buckets["subtitle"].append(f)
        elif ext in IMAGE:
            buckets["image"].append(f)
        elif ext in SHEET:
            buckets["sheet"].append(f)
        else:
            buckets["other"].append(f)
    return buckets


# 成片可能散在根目录，也可能收在叫这些名字的子目录里
FINAL_DIR_HINTS = ("成片", "成品", "交付", "final", "deliver")


def _final_episodes(videos: list[Path], root: Path) -> dict[int, str]:
    """找出「成片」：根目录下的编号视频，或成片目录里的编号视频。

    分镜原片（`寒霜原片_21-50/E21/分镜001.mp4` 这种按集分组的镜头素材）
    不算成片，要排除掉。
    """
    found: dict[int, str] = {}
    for f in videos:
        try:
            rel = f.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        if len(parts) == 1:
            in_final_dir = True
        elif len(parts) == 2 and any(h in parts[0].lower() for h in FINAL_DIR_HINTS):
            in_final_dir = True
        else:
            in_final_dir = False
        if not in_final_dir:
            continue
        num = _episode_number(f)
        if num is not None:
            found.setdefault(num, str(rel))
    return found


@register("delivery_pack", "交付包")
def run(ctx: RunContext) -> dict:
    project = None
    explicit_dir = ctx.options.get("deliver_dir")
    if explicit_dir:
        project = {"name": ctx.drama or "（未指定项目）", "paths": {"deliver_dir": explicit_dir}}
    else:
        project = _find_project(ctx.drama)

    if not project:
        return fail(
            f"在 projects.json 里找不到《{ctx.drama}》的项目卡，因此不知道交付目录在哪。"
            "可以用 options.deliver_dir 直接指定目录。"
        )

    deliver_dir = Path((project.get("paths") or {}).get("deliver_dir") or "")
    if not str(deliver_dir) or not deliver_dir.is_dir():
        return fail(f"交付目录不存在：{deliver_dir}")

    files = [f for f in deliver_dir.rglob("*") if f.is_file()]
    if not files:
        return fail(f"交付目录是空的：{deliver_dir}")

    buckets = _classify(files, deliver_dir)
    finals = _final_episodes(buckets["video"], deliver_dir)

    # 分镜原片按所在目录分组（成片不计入）
    final_paths = set(finals.values())
    shots = defaultdict(int)
    for f in buckets["video"]:
        try:
            rel = f.relative_to(deliver_dir)
        except ValueError:
            continue
        if str(rel) in final_paths:
            continue
        shots[str(rel.parent)] += 1

    expected = project.get("episodes")
    numbers = sorted(finals)
    missing: list[int] = []
    gap = 0
    if isinstance(expected, int) and expected > 0 and numbers:
        gap = expected - len(numbers)
        # 只有编号从 1 开始时，才能确定「缺的是第几集」。
        # 有些剧的成片是从 41 集接着编号的，那种只能报总数差多少。
        if numbers[0] == 1:
            missing = [n for n in range(1, expected + 1) if n not in finals]

    total_bytes = sum(f.stat().st_size for f in files)
    manifest = {
        "drama": project.get("name"),
        "deliver_dir": str(deliver_dir),
        "generated_by": "workflow_console.executors.delivery_pack",
        "counts": {
            "files_total": len(files),
            "video": len(buckets["video"]),
            "subtitle": len(buckets["subtitle"]),
            "image": len(buckets["image"]),
            "sheet": len(buckets["sheet"]),
            "other": len(buckets["other"]),
        },
        "size_mb": round(total_bytes / 1024 / 1024, 1),
        "episodes": {
            "expected": expected,
            "finished_found": len(finals),
            "finished_numbers": numbers,
            "number_range": [numbers[0], numbers[-1]] if numbers else [],
            "gap": gap,
            "missing": missing,
        },
        "shot_groups": dict(sorted(shots.items())),
    }

    output = ctx.options.get("output")
    if output:
        target = Path(output)
        payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        backup = write_file_safely(target, payload)
        manifest["written_to"] = str(target)
        if backup:
            manifest["backup"] = str(backup)

    ready = bool(finals) and gap <= 0
    if not finals:
        tail = "没识别到成片文件"
    elif missing:
        tail = f"，缺 {len(missing)} 集（{missing[:8]}{'…' if len(missing) > 8 else ''}）"
    elif gap > 0:
        tail = f"，比项目卡记的 {expected} 集少 {gap} 集"
    else:
        tail = "，集数齐全"
    message = (
        f"《{manifest['drama']}》交付目录共 {len(files)} 个文件、{manifest['size_mb']} MB，"
        f"成片 {len(finals)} 集{tail}。"
    )
    return ok(
        stage="delivery_pack",
        deliver_dir=str(deliver_dir),
        all_ready=ready,
        manifest=manifest,
        message=message,
    )
