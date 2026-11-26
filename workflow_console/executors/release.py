# -*- coding: utf-8 -*-
"""「发布物料索引」工序执行器。

蓝图里的定义：登记剧名、集数、成片路径、封面、发布时间和交付状态。
也就是——把每个项目现在到底能不能发、发到哪一步，拉成一张总表。

和 delivery_pack 的分工：
- delivery_pack 看**一部剧**，细到每一集和分镜原片；
- release 看**所有剧**，只回答「哪几部能发、差在哪」。

不写任何业务目录。要给清单就显式传 options.output；
默认只在返回值里给你，界面可以直接展示。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import register
from .base import RunContext, fail, ok, write_file_safely
from .delivery_pack import (
    IMAGE,
    SUBTITLE,
    _final_episodes,
    _find_project,
    _load_projects,
)


def _coverage(deliver_dir: Path, expected) -> dict:
    """算一部剧的交付完成度。"""
    if not deliver_dir.is_dir():
        return {
            "deliver_dir": str(deliver_dir),
            "exists": False,
            "files": 0,
            "size_mb": 0.0,
            "episodes_found": 0,
            "episodes_expected": expected,
            "covers": 0,
            "subtitles": 0,
            "last_modified": None,
            "verdict": "还没开始交付",
        }

    files = [f for f in deliver_dir.rglob("*") if f.is_file()]
    videos = [f for f in files if f.suffix.lower() in {".mp4", ".mov", ".mkv", ".avi"}]
    finals = _final_episodes(videos, deliver_dir)
    covers = sum(1 for f in files if f.suffix.lower() in IMAGE)
    subtitles = sum(1 for f in files if f.suffix.lower() in SUBTITLE)
    size_mb = round(sum(f.stat().st_size for f in files) / 1024 / 1024, 1)

    newest = None
    if files:
        newest = max(f.stat().st_mtime for f in files)
        newest = datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")

    found = len(finals)
    if not files:
        verdict = "还没开始交付"
    elif not found:
        verdict = "有文件但没成片"
    elif isinstance(expected, int) and expected > 0 and found < expected:
        verdict = f"成片不全（{found}/{expected}）"
    elif covers == 0:
        verdict = "成片齐全，缺封面"
    else:
        verdict = "可发布"

    return {
        "deliver_dir": str(deliver_dir),
        "exists": True,
        "files": len(files),
        "size_mb": size_mb,
        "episodes_found": found,
        "episodes_expected": expected,
        "covers": covers,
        "subtitles": subtitles,
        "last_modified": newest,
        "verdict": verdict,
    }


@register("release", "发布物料索引")
def run(ctx: RunContext) -> dict:
    projects = _load_projects()
    if not projects:
        return fail("读不到 projects.json，没法建索引")

    # 默认全量索引 —— 这个工序的价值就是「哪几部能发」。
    # 不能用 ctx.drama：界面调过来时会带上当前项目的剧名，
    # 那样永远只能看到一部，总览就没了。要单看一部请显式传 options.drama。
    wanted = ctx.options.get("drama")
    if wanted:
        one = _find_project(str(wanted))
        if not one:
            return fail(f"在 projects.json 里找不到《{wanted}》")
        projects = [one]

    rows = []
    for project in projects:
        expected = project.get("episodes")
        deliver_dir = Path((project.get("paths") or {}).get("deliver_dir") or "")
        item = {
            "id": project.get("id"),
            "drama": project.get("name"),
            "style": project.get("style"),
            "status": project.get("status"),
            "blockers": project.get("blockers") or [],
        }
        item.update(_coverage(deliver_dir, expected))
        rows.append(item)

    ready = [r for r in rows if r["verdict"] == "可发布"]
    index = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "generated_by": "workflow_console.executors.release",
        "total": len(rows),
        "ready_count": len(ready),
        "items": rows,
    }

    output = ctx.options.get("output")
    if output:
        target = Path(output)
        payload = json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8")
        backup = write_file_safely(target, payload)
        index["written_to"] = str(target)
        if backup:
            index["backup"] = str(backup)

    return ok(
        stage="release",
        total=len(rows),
        ready_count=len(ready),
        index=index,
        message=(
            f"共 {len(rows)} 部剧，{len(ready)} 部可发布。"
            + (
                "其余：" + "；".join(f"{r['drama']}（{r['verdict']}）" for r in rows if r not in ready)
                if len(ready) < len(rows)
                else ""
            )
        ),
    )
