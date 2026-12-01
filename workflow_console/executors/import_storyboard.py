# -*- coding: utf-8 -*-
"""「导分镜」工序执行器。

包的是 `hanshuang_import.import_storyboards()`——把工作台已确认的分镜文本
导入寒霜（写入寒霜库）。

安全口径（不要动）：
- **默认 apply=False，只出计划**（要导哪些集、多少条、会不会覆盖），
  真写库必须界面显式勾「写入」→ options.apply=True；
- 寒霜正在运行时由底层自己拒绝，这里不重复判断；
- 跑完不自动标记工序完成，由人看过报告点确认。
"""
from __future__ import annotations

from . import register
from .base import RunContext, fail

import hanshuang_import


def _episodes(value) -> list[int] | None:
    """把 "1-10,15" / [1,2,3] 统一成 [1..10, 15]；解析不了就交回 None 让底层按全集。"""
    if value in (None, "", []):
        return None
    if isinstance(value, (list, tuple)):
        try:
            return [int(item) for item in value]
        except (TypeError, ValueError):
            return None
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
                return None
        else:
            try:
                picked.append(int(chunk))
            except ValueError:
                return None
    return sorted(set(picked)) or None


@register("import_storyboard", "导分镜")
def run(ctx: RunContext) -> dict:
    episodes = _episodes(ctx.options.get("episodes"))
    apply = bool(ctx.options.get("apply"))
    result = hanshuang_import.import_storyboards(
        ctx.run_id,
        apply=apply,
        episodes=episodes,
    )
    if not isinstance(result, dict):
        return fail("导分镜没有返回结果")
    if not result.get("ok"):
        return fail(str(result.get("error") or "导分镜失败"), raw=result)
    planned = result.get("planned") or result.get("episodes") or []
    mode = "已写入寒霜" if apply else "只出了计划，未写寒霜"
    return {
        **result,
        "message": f"导分镜：{mode}" + (f"，{len(planned)} 集" if planned else ""),
    }
