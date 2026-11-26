# -*- coding: utf-8 -*-
"""「配乐 BGM」工序执行器。

包的是 bgm_tool.py —— 一个已经做成「跨设备可用」的剪映配乐工具：
草稿目录和 ffmpeg 都能配置，不依赖某台机器的绝对路径。

支持的 action：
    config   看当前解析到的路径（排查环境问题先跑这个）
    info     看某个草稿的时间线结构
    verify   校验某个草稿的 BGM 是否铺满、淡入淡出是否齐全
    catalog  列出 BGM 素材库（可 --grep 关键词）
    apply    按 plan.json 写入 BGM（这是唯一会改草稿的动作）

默认 action = verify。
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import register
from .base import RunContext, fail, ok, run_tool

TOOL = Path(__file__).resolve().parent.parent / "tools" / "external" / "bgm_tool.py"
ALLOWED = {"config", "info", "verify", "catalog", "apply"}


def _build_args(action: str, opts: dict) -> list[str] | None:
    args = [sys.executable, str(TOOL)]

    drafts = opts.get("drafts") or opts.get("drafts_dir")
    if drafts:
        args += ["--drafts", str(drafts)]
    ffmpeg = opts.get("ffmpeg")
    if ffmpeg:
        args += ["--ffmpeg", str(ffmpeg)]

    args.append(action)

    if action in {"info", "verify", "apply"}:
        draft = opts.get("draft")
        if not draft:
            return None
        args.append(str(draft))
    if action == "apply":
        plan = opts.get("plan")
        if not plan:
            return None
        args.append(str(plan))
        if opts.get("reset"):
            args.append("--reset")
    if action == "catalog":
        if opts.get("grep"):
            args += ["--grep", str(opts["grep"])]
        if opts.get("limit"):
            args += ["--limit", str(opts["limit"])]
    return args


@register("bgm", "配乐 BGM")
def run(ctx: RunContext) -> dict:
    if not TOOL.exists():
        return fail(f"缺少配乐工具：{TOOL}")

    action = str(ctx.options.get("action") or "verify").strip()
    if action not in ALLOWED:
        return fail(f"不支持的 action「{action}」，可用：{'、'.join(sorted(ALLOWED))}")

    args = _build_args(action, ctx.options)
    if args is None:
        need = "draft" if action in {"info", "verify", "apply"} else "plan"
        return fail(f"action「{action}」缺少参数：{need}")

    # apply 会改草稿，给足时间；其余是只读，超时短一些
    timeout = 1800 if action == "apply" else 180
    result = run_tool(args, timeout=timeout)
    output = (result["stdout"] or "") + (result["stderr"] or "")
    output = output.strip()

    if result["returncode"] != 0:
        return fail(f"bgm_tool 执行失败（退出码 {result['returncode']}）", output=output[:4000])

    if action == "verify":
        passed = "全部通过" in output
        return ok(
            stage="bgm",
            action=action,
            passed=passed,
            output=output[:4000],
            message="配乐校验通过。" if passed else "配乐校验未通过，详见 output。",
        )

    if action == "config":
        ready = "✓ 存在" in output
        return ok(
            stage="bgm",
            action=action,
            ready=ready,
            output=output[:4000],
            message="配乐工具环境就绪。" if ready else "配乐工具还没配置好草稿目录。",
        )

    return ok(stage="bgm", action=action, output=output[:4000], message=f"bgm_tool {action} 执行完成。")
