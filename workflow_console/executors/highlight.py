# -*- coding: utf-8 -*-
"""「高光剪辑」工序执行器（v1：前置体检 + 产物目录，不代出片）。

为什么 v1 不直接出片
--------------------
《漫剧高光剪辑手册》那套是九步手工流水线（s1 字幕索引 → s2 OCR → s3 选段 →
s4/s5 BGM → s6 气口 → s7 渲染 → s8 落草稿 → s9 校验），而且**每部剧都必须
重写 `project_xxx.py` 里的 THEMES**（32 个主题是创作判断，不是参数）。
把它做成「点一下出 32 条成片」等于假装这件事能被自动决定——那正是我们
这轮一直在清掉的那类假成功。

所以这一版只做两件确定的事：
1. 把前置条件查清楚（工具包在不在、依赖缺哪些、源成片有几集、主题配置有没有）；
2. 把产物目录准备好（`04_成片/<风格>/<剧名>/高光成片/`，按需创建）。

出片仍然在工具包侧跑，跑完把产物放进这个目录，再回工作台点「标记完成」。

参数口径（Claude 定，别自己加）：
    episodes   集数范围，缺省为本剧已出分镜的全部集
    duration   单条时长，4–6 分钟；超出范围直接拒绝，不做静默截断
    输出目录    执行器自己从 run 推导，**不接受界面传路径**
"""
from __future__ import annotations

import importlib
from pathlib import Path

from . import register
from .base import RunContext, fail, ok

import config

# 工具包（workbuddy 那边的九步脚本），本机存在才谈得上跑
TOOL_DIR = Path(
    r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据"
    r"\漫剧流水线\08_素材与工具包\高光流水线工作包_v1"
)

# 依赖 → 缺了会影响哪一步
DEPS = (
    ("imageio_ffmpeg", "抽帧 / 渲染（全流程必需）"),
    ("numpy", "选段与气口计算"),
    ("PIL", "联系表出图"),
    ("rapidocr_onnxruntime", "s2 字幕 OCR（缺了只能人工给字幕索引）"),
)

DURATION_RANGE = (4.0, 6.0)


def _ranges(value) -> tuple[list[int], str | None]:
    """解析 "1-10,15" 这类集数范围。解析不了就报错，不猜。"""
    if value in (None, "", []):
        return [], None
    picked: list[int] = []
    for chunk in str(value).replace("，", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start, _, end = chunk.partition("-")
            try:
                picked.extend(range(int(start), int(end) + 1))
            except ValueError:
                return [], f"集数范围看不懂：{chunk}"
        else:
            try:
                picked.append(int(chunk))
            except ValueError:
                return [], f"集数范围看不懂：{chunk}"
    ordered = sorted(set(picked))
    if len(ordered) > 300:
        return [], "集数超过 300，请分批"
    return ordered, None


def output_dir(ctx: RunContext) -> Path:
    """产物目录：04_成片/<风格>/<剧名>/高光成片。路径由 run 推导，不收界面参数。"""
    return config.MANJU / "04_成片" / ctx.style_dir / ctx.drama / "高光成片"


@register("highlight", "高光剪辑")
def run(ctx: RunContext) -> dict:
    episodes, error = _ranges(ctx.options.get("episodes"))
    if error:
        return fail(error)

    raw_duration = ctx.options.get("duration")
    duration = None
    if raw_duration not in (None, ""):
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError):
            return fail(f"单条时长看不懂：{raw_duration}")
        low, high = DURATION_RANGE
        if not (low <= duration <= high):
            return fail(
                f"单条时长 {duration} 分钟超出 {low:.0f}–{high:.0f} 分钟；"
                "高光成片按这个区间剪，超出的会被平台判成普通混剪"
            )

    target = output_dir(ctx)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(f"产物目录建不出来：{target}（{exc}）")

    missing_deps = []
    for module, purpose in DEPS:
        try:
            importlib.import_module(module)
        except Exception:
            missing_deps.append(f"{module}（{purpose}）")

    project_cfg = TOOL_DIR / f"project_{ctx.drama}.py"
    if not project_cfg.exists():
        # 每剧必须重写 THEMES：32 个主题是创作判断，不能自动生成
        project_cfg = TOOL_DIR / "project.py"

    if not TOOL_DIR.exists():
        return fail(f"找不到高光工具包：{TOOL_DIR}")

    blockers = []
    if missing_deps:
        blockers.append("缺依赖：" + "；".join(missing_deps))
    if not project_cfg.exists():
        blockers.append("没有本剧的主题配置（project_<剧名>.py 或 project.py）")

    report = {
        "tool_dir": str(TOOL_DIR),
        "project_config": str(project_cfg) if project_cfg.exists() else "",
        "episodes": episodes or "本剧已出分镜的全部集",
        "duration": duration or "默认（4–6 分钟区间内按素材定）",
        "output_dir": str(target),
    }
    if blockers:
        return {
            "ok": False,
            "error": "高光剪辑前置条件不满足：" + "；".join(blockers),
            "report": report,
        }
    return ok(
        message=(
            f"高光前置检查通过，产物目录已就绪：{target.name}。"
            "出片请在工具包侧跑 s1–s9，跑完把成片放进该目录再回来标记完成。"
        ),
        report=report,
        staging=str(target),
    )
