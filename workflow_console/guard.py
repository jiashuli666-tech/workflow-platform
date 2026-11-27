#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""写入前的塌方熔断：数据量骤减时拒绝落盘，并留下是谁写的证据。

为什么需要它
------------
2026-11-27 一天之内生产数据被写了三次：
  上午  accounts.json 被测试夹具覆盖（3 个账号 -> 1 个测试用户）
  下午  projects.json 被追加了两个测试项目
  17:00 accounts.json + sessions.json 同时被覆盖成 u_boss 夹具

三次都不是通过测试套件发生的，而是有人手写脚本直接调了写函数。
已有的两道防线都管不住这种：
  - tests/test_data_isolation_guard.py   检查测试源码，手写脚本不在 tests/ 里
  - tools/check_test_isolation.py        只在跑测试时对比指纹，脚本不经过它

所以缺的是**写入这一瞬间**的判断：这次写会不会把数据打塌？会就打住。

规则（宁可误拦，也不让生产数据静默归零）
----------------------------------------
  old > 0 且 new == 0        → 拦截（被清空）
  old >= 2 且 new < 2 且减少  → 拦截（从多个塌到 1 个，夹具覆盖的典型形状）
  其他减少（3->2）            → 放行（正常删成员）
  不减少                      → 放行

Claude 最初的阈值是 `old >= 2 and new < old * 0.5`，3->1 能拦、2->1 拦不住，
而且 1->0（把唯一的账号删掉）会整个跳过——那比塌到 1 个更严重。

豁免：设置环境变量 WORKFLOW_ALLOW_STORE_SHRINK=1（紧急人工放行，仍会记日志）。
证据：每次判断都写 logs/store_guard.jsonl，带调用栈，事后能查到是谁写的。
"""
from __future__ import annotations

import json
import os
import traceback
from datetime import datetime
from pathlib import Path

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "store_guard.jsonl"
_ENV_ALLOW = "WORKFLOW_ALLOW_STORE_SHRINK"


def _record(store: str, old: int, new: int, action: str) -> None:
    """写一条证据。日志失败不影响主流程——不能因为日志写不了就放行或被拦。"""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "store": store,
            "old": old,
            "new": new,
            "action": action,
            "stack": [line.strip() for line in traceback.format_stack()[-8:]],
        }
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def guard_shrink(store: str, old: int, new: int) -> None:
    """落盘前调用。数据塌方时抛 RuntimeError，调用方不要吞掉。"""
    old = int(old)
    new = int(new)
    if old >= 0 and new >= old:
        return  # 没变或变多，没事

    if str(os.environ.get(_ENV_ALLOW, "")).strip().lower() in {"1", "true", "yes", "on"}:
        _record(store, old, new, "allowed-by-env")
        return

    if old > 0 and new == 0:
        _record(store, old, new, "blocked-empty")
        raise RuntimeError(
            f"{store} 要被清空（{old} -> 0）。这通常不是正常操作，已拦截。"
            f"确实需要清空的话，设 {_ENV_ALLOW}=1 再执行一次。"
        )

    if old >= 2 and new < 2:
        _record(store, old, new, "blocked-collapse")
        raise RuntimeError(
            f"{store} 从 {old} 掉到 {new}，疑似被测试夹具或临时脚本覆盖，已拦截。"
            f"确实需要的话，设 {_ENV_ALLOW}=1 再执行一次。"
        )

    # 正常减少（比如 5 -> 4，删掉一个成员）
    _record(store, old, new, "allowed-shrink")
