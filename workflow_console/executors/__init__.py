# -*- coding: utf-8 -*-
"""执行器注册表。

用法（未来接进 pipeline.py 只需要三行）：

    import executors
    if executors.has(stage):
        return executors.run(stage, run_id, state)

新增一个执行器只要写一个模块，然后在这里 `register` 一次。
"""
from __future__ import annotations

from typing import Callable

from .base import RunContext, fail, ok, run_tool, write_file_safely

# stage_id -> (中文名, 执行函数)
_REGISTRY: dict[str, tuple[str, Callable[[RunContext], dict]]] = {}


def register(stage: str, label: str):
    """把执行函数登记到某个工序上。"""

    def deco(fn: Callable[[RunContext], dict]):
        _REGISTRY[stage] = (label, fn)
        return fn

    return deco


def has(stage: str) -> bool:
    return stage in _REGISTRY


def stages() -> list[dict]:
    return [
        {"stage": stage, "label": label}
        for stage, (label, _) in sorted(_REGISTRY.items())
    ]


def run(stage: str, run_id: str, state: dict, **options) -> dict:
    if stage not in _REGISTRY:
        return fail(f"工序「{stage}」还没有接入执行器")
    label, fn = _REGISTRY[stage]
    ctx = RunContext(run_id=run_id, state=state, options=options)
    try:
        result = fn(ctx)
    except Exception as exc:  # 执行器内部异常不许冒到服务层
        return fail(f"「{label}」执行器内部错误：{type(exc).__name__}: {exc}")
    if not isinstance(result, dict):
        return fail(f"「{label}」执行器返回值不合法：{type(result).__name__}")
    return result


# 导入即注册。新增执行器时在下面加一行 import。
from . import srt_check as _srt_check  # noqa: E402,F401
from . import bgm as _bgm  # noqa: E402,F401
from . import delivery_pack as _delivery_pack  # noqa: E402,F401
from . import release as _release  # noqa: E402,F401
from . import video_split as _video_split  # noqa: E402,F401
from . import import_storyboard as _import_storyboard  # noqa: E402,F401
from . import import_assets as _import_assets  # noqa: E402,F401
from . import voice as _voice  # noqa: E402,F401
from . import output_check as _output_check  # noqa: E402,F401
from . import highlight as _highlight  # noqa: E402,F401
from . import asset_gen as _asset_gen  # noqa: E402,F401
from . import previz as _previz  # noqa: E402,F401

__all__ = [
    "register", "has", "stages", "run", "RunContext",
    "ok", "fail", "run_tool", "write_file_safely",
]
