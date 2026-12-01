# -*- coding: utf-8 -*-
"""「导资产」工序执行器。

包的是 `hanshuang_import.import_assets()`——把资产清单导入寒霜。

和导分镜同一个安全口径：**默认只出计划**，真写库要显式 apply=True；
跑完不自动完成工序。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail

import hanshuang_import


@register("import_assets", "导资产")
def run(ctx: RunContext) -> dict:
    apply = bool(ctx.options.get("apply"))
    result = hanshuang_import.import_assets(ctx.run_id, apply=apply)
    if not isinstance(result, dict):
        return fail("导资产没有返回结果")
    if not result.get("ok"):
        return fail(str(result.get("error") or "导资产失败"), raw=result)
    mode = "已写入寒霜" if apply else "只出了计划，未写寒霜"
    count = result.get("total") or result.get("count")
    return {
        **result,
        "message": f"导资产：{mode}" + (f"，{count} 项" if count else ""),
    }
