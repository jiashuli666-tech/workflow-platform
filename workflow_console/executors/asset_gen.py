# -*- coding: utf-8 -*-
"""「生图」工序执行器。

包的是 `pipeline.asset_gen_generate()`——把资产清单里的角色/场景/道具
逐张提交给字字动画出图。8766 端口 2026-12-01 已腾出来（剪映 gateway 挪到 8767），
但字字动画要开着才有用，所以第一步永远是 `zizi.probe()`。

两类失败要分开报，不合并成「字字未启动」：

    reason=down        字字没开 → 让人去打开
    reason=occupied    8766 被别的程序占了 → 让人去查端口
    reason=bad-response  接口返回不对 → 把原文贴出来

安全口径：
- 不勾「写入」（apply）时只出计划：报清楚有多少实体、队列多长，不提交任务；
- 提交由 `asset_gen_generate` 自己做，这个执行器不加参数、不改它的行为；
- 跑完不自动完成工序。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail, ok

import zizi


@register("asset_gen", "生资产")
def run(ctx: RunContext) -> dict:
    health = zizi.probe()
    if not health.get("ok"):
        # probe 的 error 已经分清了「没启动 / 端口被占 / 返回不对」，原样透传
        return fail(health.get("error") or "字字动画服务不可用", reason=health.get("reason"))

    import pipeline

    state = pipeline.asset_gen_state(ctx.run_id)
    if not state.get("ok"):
        return fail(str(state.get("error") or "读不到生图状态"))

    result = state.get("result") or {}
    counts = result.get("entity_counts") or {}
    queue = result.get("queue") or []
    plan = {
        "entity_counts": counts,
        "queue": len(queue),
        "stage": state.get("stage") or "",
    }

    if not ctx.options.get("apply"):
        total = sum(int(v) for v in counts.values()) if counts else 0
        return ok(
            message=(
                f"生图前置检查通过（字字在线）。待生成实体 {total} 个、队列 {len(queue)} 条；"
                "未勾选「写入」，不提交任务。"
            ),
            plan=plan,
        )

    out = pipeline.asset_gen_generate(ctx.run_id)
    if not out.get("ok"):
        return fail(str(out.get("error") or "提交生图任务失败"), raw=out, plan=plan)
    submitted = out.get("submitted") or out.get("jobs") or out.get("count")
    return {
        **out,
        "plan": plan,
        "message": "已提交生图任务"
        + (f"（{submitted} 张）" if submitted else "")
        + "。出图进度在「生图」面板里看。",
    }
