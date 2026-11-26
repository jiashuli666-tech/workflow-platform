# -*- coding: utf-8 -*-
"""「视频分集」工序执行器。

包的是剪映分集工具 `split_all.py`（漫剧流水线\08_素材与工具包\剪映分集工具）。

口径是老板定的，别自己调：
    单条一分钟左右 —— 目标 60 秒，硬下限 45 秒不许低于
    55–65 为舒适带，45–70 为硬界，70–80 仅无解兜底
    切点必须落在原有镜头边界，不切割任何素材
    原稿只读，一律复制副本（原名 + "_分集"）

默认**只算切点**（出 CSV + 核验，不碰草稿）。真要写盘必须显式传 apply=true。
这个工具会改剪映草稿，属于不可逆操作，所以默认值必须是安全的那个。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from . import register
from .base import RunContext, fail, ok, run_tool

TOOL_DIR = Path(
    r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据"
    r"\漫剧流水线\08_素材与工具包\剪映分集工具"
)
TOOL = TOOL_DIR / "scripts" / "split_all.py"


def _build_args(ctx: RunContext) -> tuple[list[str] | None, str | None]:
    tool = Path(ctx.options.get("tool") or TOOL)
    if not tool.exists():
        return None, f"找不到分集脚本：{tool}"

    drafts = ctx.options.get("drafts")
    if isinstance(drafts, str):
        drafts = [drafts]
    single = ctx.options.get("draft")
    if single and not drafts:
        drafts = [single]
    if not drafts:
        return None, "缺少草稿名。传 options.draft（或 options.drafts 传多个）。"

    args = [sys.executable, str(tool), *[str(d) for d in drafts]]

    only = ctx.options.get("only")
    if only:
        args += ["--only", str(only)]
    for key, flag in (("target", "--target"), ("min", "--min"), ("max", "--max"),
                      ("hard_max", "--hard-max")):
        if ctx.options.get(key) is not None:
            args += [flag, str(ctx.options[key])]

    if ctx.options.get("apply"):
        args.append("--apply")
        if ctx.options.get("in_place"):
            args.append("--in-place")
    return args, None


def _summary(output: str) -> dict:
    """从工具输出里抠出能直接看的数字，抠不到就留空。"""
    info: dict = {}
    m = re.search(r"切点\D*?(\d+)\s*条", output)
    if m:
        info["cut_count"] = int(m.group(1))
    m = re.search(r"舒适带\D*?(\d+)", output)
    if m:
        info["comfort_zone"] = int(m.group(1))
    m = re.search(r"总时长\D*?([\d.]+)\s*s", output)
    if m:
        info["total_seconds"] = float(m.group(1))
    return info


@register("video_split", "视频分集")
def run(ctx: RunContext) -> dict:
    args, error = _build_args(ctx)
    if args is None:
        return fail(error or "参数不完整")

    apply_mode = bool(ctx.options.get("apply"))
    # 只算切点是纯计算；apply 要复制几 GB 草稿并写盘，给足时间
    timeout = 3600 if apply_mode else 600

    result = run_tool(args, timeout=timeout, cwd=TOOL_DIR)
    output = ((result["stdout"] or "") + (result["stderr"] or "")).strip()

    if result["returncode"] != 0:
        return fail(
            f"分集脚本执行失败（退出码 {result['returncode']}）",
            output=output[-4000:],
            apply=apply_mode,
        )

    # 草稿被剪映加密时同样是退出码 0，但一个切点都算不出来。
    if "读不到明文" in output:
        return fail(
            "这份草稿是加密的（剪映新版会加密时间线），工具读不出镜头边界，没法算切点。"
            "需要先在剪映里另存/导出成未加密的草稿再试。",
            output=output[-4000:],
        )

    # 这个脚本找不到草稿时**退出码仍是 0**，只能从输出判断。
    # 不认这条的话，界面会显示「执行完成」，实际一个切点都没算。
    if "找不到草稿" in output:
        missing = re.findall(r"找不到草稿：\s*(\S+)", output)
        detail = "、".join(missing[:5]) if missing else "（草稿名可能写错）"
        return fail(
            f"找不到草稿：{detail}。分集工具只认剪映草稿目录里真实存在的文件夹名。",
            output=output[-4000:],
        )

    info = _summary(output)
    mode = "已写入副本草稿" if apply_mode else "只算了切点，没动草稿"
    return ok(
        stage="video_split",
        apply=apply_mode,
        **info,
        output=output[-6000:],
        message=f"分集脚本执行完成（{mode}）。",
    )
