# -*- coding: utf-8 -*-
"""「字幕校对」工序执行器。

做的是**机械质检**：把 SRT 丢给 check_srt.py，跑 7 类硬指标，
返回能不能过闸门、哪几条要改。

注意边界：这个执行器不负责「改字幕」。
改字幕要人（或 AI 读剧本后重写），质检只是把问题列清楚。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import register
from .base import RunContext, fail, ok, run_tool

TOOL = Path(__file__).resolve().parent.parent / "tools" / "external" / "check_srt.py"


def _find_srt(ctx: RunContext) -> list[Path]:
    """定位要质检的 SRT。

    优先用调用方指定的路径；否则在剧名相关目录下递归找 .srt。
    """
    explicit = ctx.options.get("srt") or ctx.options.get("srt_path")
    if explicit:
        p = Path(explicit)
        return [p] if p.is_file() else []

    roots: list[Path] = []
    for key in ("deliver_dir", "storyboard_dir", "asset_dir"):
        p = ctx.path(key)
        if p and p.exists():
            roots.append(p)
    if ctx.drama:
        storyboard = ctx.path("storyboard_dir")
        if storyboard:
            roots.append(storyboard.parent / ctx.drama)

    seen: set[Path] = set()
    found: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for item in root.rglob("*.srt"):
            if item not in seen:
                seen.add(item)
                found.append(item)
    return sorted(found)


def _check_one(path: Path, max_chars: int | None) -> dict:
    args = [sys.executable, str(TOOL), str(path), "--json"]
    if max_chars:
        args += ["--max-chars", str(max_chars)]
    result = run_tool(args, timeout=120)
    # check_srt 约定：0=通过，1=有问题，其他=执行失败
    if result["returncode"] not in (0, 1):
        return {
            "file": path.name,
            "ok": False,
            "error": (result["stderr"] or result["stdout"]).strip()[:500] or "check_srt 执行失败",
        }
    try:
        report = json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {
            "file": path.name,
            "ok": False,
            "error": "check_srt 没有返回合法 JSON：" + result["stdout"][:300],
        }
    errors = report.get("errors") or []
    return {
        "file": str(path),
        "ok": True,
        "passed": not errors,
        "errors": errors,
        "warnings": report.get("warnings") or [],
        "notes": report.get("notes") or [],
        "stats": report.get("stats") or {},
    }


@register("subtitle", "字幕校对")
def run(ctx: RunContext) -> dict:
    if not TOOL.exists():
        return fail(f"缺少质检脚本：{TOOL}")

    files = _find_srt(ctx)
    if not files:
        return fail(
            "没有找到 SRT 字幕文件。请用 options.srt 指定路径，"
            "或确认剧名目录下已导出 .srt。"
        )

    max_chars = ctx.options.get("max_chars")
    results = [_check_one(p, max_chars) for p in files]

    broken = [r for r in results if not r["ok"]]
    if broken:
        return fail(
            f"{len(broken)} 个字幕文件质检执行失败："
            + "；".join(f"{Path(b['file']).name}：{b['error']}" for b in broken[:3]),
            files=results,
        )

    failed = [r for r in results if not r["passed"]]
    total_errors = sum(len(r["errors"]) for r in results)
    all_pass = not failed

    return ok(
        stage="subtitle",
        files_checked=len(results),
        all_passed=all_pass,
        error_count=total_errors,
        files=results,
        message=(
            f"已质检 {len(results)} 个字幕文件，全部通过。"
            if all_pass
            else f"已质检 {len(results)} 个字幕文件，"
            f"{len(failed)} 个有问题，共 {total_errors} 处硬错误。"
        ),
    )
