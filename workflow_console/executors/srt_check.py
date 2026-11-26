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


def _candidate_roots(ctx: RunContext) -> list[Path]:
    """按项目既有约定列出可能放 SRT 的目录。

    实际约定（manju_workspace）：
        06_字幕/<剧名>/*.srt          字幕主目录
        05_交付包/<...>/              交付物里也可能带 srt
    注意流水线 state["paths"] 里**没有** deliver_dir，
    所以不能只靠 state，要按 MANJU 的目录结构推。
    """
    roots: list[Path] = []

    explicit_dir = ctx.options.get("srt_dir") or ctx.options.get("dir")
    if explicit_dir:
        roots.append(Path(explicit_dir))

    # 1) 项目里配过的交付目录（projects.json 有，pipeline state 没有）
    try:
        projects = json.loads((Path(__file__).resolve().parent.parent / "projects.json").read_text(encoding="utf-8"))
        for project in projects:
            if ctx.drama and project.get("name") == ctx.drama:
                for key in ("deliver_dir",):
                    value = (project.get("paths") or {}).get(key)
                    if value:
                        roots.append(Path(value))
    except Exception:
        pass

    # 2) MANJU 标准目录：06_字幕 / 05_交付包
    storyboard = ctx.path("storyboard_dir")
    if storyboard and ctx.drama:
        # storyboard_dir = MANJU/03_分镜脚本/<风格>/<剧名>
        manju = storyboard
        for _ in range(3):
            manju = manju.parent
        roots.append(manju / "06_字幕" / ctx.drama)
        roots.append(manju / "05_交付包" / ctx.drama)

    # 3) 兜底：流水线自己记录的目录
    for key in ("deliver_dir", "storyboard_dir"):
        p = ctx.path(key)
        if p:
            roots.append(p)
    return roots


def _find_srt(ctx: RunContext) -> list[Path]:
    """定位要质检的 SRT。

    优先用调用方指定的文件路径；否则按目录约定递归找 .srt。
    """
    explicit = ctx.options.get("srt") or ctx.options.get("srt_path")
    if explicit:
        p = Path(explicit)
        return [p] if p.is_file() else []

    seen: set[Path] = set()
    found: list[Path] = []
    for root in _candidate_roots(ctx):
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
            "name": path.name,
            "ok": False,
            "error": (result["stderr"] or result["stdout"]).strip()[:500] or "check_srt 执行失败",
        }
    try:
        report = json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {
            "file": path.name,
            "name": path.name,
            "ok": False,
            "error": "check_srt 没有返回合法 JSON：" + result["stdout"][:300],
        }
    errors = report.get("errors") or []
    return {
        "file": str(path),
        # 界面按 name 显示短文件名；file 保留完整路径方便排查
        "name": path.name,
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
        checked = "、".join(str(p) for p in _candidate_roots(ctx))
        return fail(
            "没有找到 SRT 字幕文件。已查找：" + (checked or "（没有可用目录）")
            + "。可以用 options.srt 直接指定某个 .srt 的路径。"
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
