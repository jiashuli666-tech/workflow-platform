# -*- coding: utf-8 -*-
"""「补音色」工序执行器。

包的是 `voice_workbench.plan_voice()`——按寒霜里的角色对一遍音色，
给出「谁缺音色、哪些集受影响」的计划。

只读寒霜库（`_read_db`），不写库、不改草稿。跑完不自动完成工序。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail

import voice_workbench


@register("voice", "补音色")
def run(ctx: RunContext) -> dict:
    result = voice_workbench.plan_voice(ctx.run_id)
    if not isinstance(result, dict):
        return fail("补音色没有返回结果")
    if not result.get("ok"):
        return fail(str(result.get("error") or "补音色计划生成失败"), raw=result)
    missing = result.get("missing") or result.get("missing_count") or []
    total = len(missing) if isinstance(missing, list) else missing
    return {
        **result,
        "message": "补音色：已出音色计划"
        + (f"，{total} 个角色还缺音色" if total else "，暂未发现缺音色的角色"),
    }
