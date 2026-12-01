# -*- coding: utf-8 -*-
"""「白膜预演」工序执行器。

包的是 `pipeline.start_previz_batch()`——按集批量出白膜候选图。

**这是异步工序**：`start_previz_batch` 只负责把任务交给后台 worker 就返回，
进度要去看「白膜预演」面板，执行器不等它跑完（几十集要好几十分钟，
边跑边等只会把请求拖超时）。所以成功时的文案是「已启动」，不是「已完成」。

参数口径与高光一致（`episodes` 已在 server 的白名单里，共用同一个解析器）：
    episodes   集数范围，如 "1-10,15"；缺省为本剧全部可预演集
    输出目录    由 run 推导，不接受界面传路径

不勾「写入」（apply）时只报计划，不启动批量。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail, ok

import zizi
# 集数范围的解析口径只留一份：高光和白膜共用，避免两处对 "1-3,7" 理解不一致
from .highlight import _ranges as parse_episodes


@register("previz", "白膜预演")
def run(ctx: RunContext) -> dict:
    health = zizi.probe()
    if not health.get("ok"):
        return fail(health.get("error") or "字字动画服务不可用", reason=health.get("reason"))

    episodes, error = parse_episodes(ctx.options.get("episodes"))
    if error:
        return fail(error)

    import pipeline

    try:
        available = pipeline._episode_numbers(ctx.state)
    except Exception as exc:
        # 分集目录没配或读不了：报清楚是「读不到分集」，别让它变成内部错误
        return fail(f"读不出本剧的分集目录（{type(exc).__name__}: {exc}）")
    selected = [ep for ep in episodes if ep in available] if episodes else available
    if not selected:
        return fail(
            "没有可预演的分集"
            + (f"（本剧已出分镜：{available[:5]}…）" if available else "（还没有已出分镜的集）")
        )

    plan = {"episodes": selected, "total": len(selected)}

    if not ctx.options.get("apply"):
        return ok(
            message=(
                f"白膜预演前置检查通过（字字在线）。计划 {len(selected)} 集："
                f"{selected[0]}–{selected[-1]}；未勾选「写入」，不启动批量。"
            ),
            plan=plan,
        )

    out = pipeline.start_previz_batch(ctx.run_id, selected)
    if not out.get("ok"):
        return fail(str(out.get("error") or "启动批量白膜预演失败"), raw=out, plan=plan)

    return {
        **out,
        "plan": plan,
        "message": (
            f"已启动批量白膜预演：{len(selected)} 集。"
            "这是异步任务，进度在「白膜预演」面板里看；跑完仍需人工确认。"
        ),
    }
