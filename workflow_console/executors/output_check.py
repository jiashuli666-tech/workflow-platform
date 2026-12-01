# -*- coding: utf-8 -*-
"""「出片质检」工序执行器。

包的是 `video_qc.scan()`——按寒霜里的成片逐集查技术参数
（分辨率、帧率、黑帧/静音这类问题），出报告。

只读，不改成片、不写寒霜库。跑完不自动完成工序。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail

import video_qc


@register("output_check", "出片质检")
def run(ctx: RunContext) -> dict:
    result = video_qc.scan(ctx.run_id)
    if not isinstance(result, dict):
        return fail("出片质检没有返回结果")
    if not result.get("ok"):
        return fail(str(result.get("error") or "出片质检失败"), raw=result)
    checked = result.get("checked") or result.get("files_checked")
    issues = result.get("issues") or result.get("error_count")
    detail = []
    if checked is not None:
        detail.append(f"检查 {checked} 条")
    if issues is not None:
        detail.append(f"异常 {issues} 条")
    return {
        **result,
        "message": "出片质检完成" + ("：" + "，".join(detail) if detail else ""),
    }
