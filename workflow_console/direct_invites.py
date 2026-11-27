"""按项目查「等回复」的定向邀请。

独立小模块的原因：`accounts.py` 是登录/会话的存储层，`server.py` 只负责路由——
按 CodeBuddy 的分工表，accounts 归我、server 归它。这条查询两边都要用，
放独立模块里谁 import 谁都不会踩到对方的文件边界。

只读，不写盘；沙盒路径跟随 accounts 模块级变量，测试里重定向过就跟着走。
"""
from __future__ import annotations

import time

import accounts


def project_pending_invites(project_id: str) -> list[dict]:
    """某部剧还没被回复的定向邀请（含刚过期但还没标 expired 的）。

    给 /api/project/members 用：头像墙按这个字段渲染「待回复」状态，
    刷新后也不丢。字段口径跟 pending_direct_invites / 前端契约一致。
    """
    pid = str(project_id or "").strip()
    if not pid:
        return []
    now = time.time()
    with accounts._LOCK:
        store = accounts._load_store()
        out = []
        for item in store.get("direct_invites") or []:
            if str(item.get("project_id") or "") != pid:
                continue
            if str(item.get("status") or "pending") != "pending":
                continue
            if float(item.get("expires_ts") or 0) <= now:
                continue
            out.append(
                {
                    "invite_id": str(item.get("invite_id") or ""),
                    "user_id": str(item.get("target_user_id") or ""),
                    "target_name": str(item.get("target_name") or ""),
                    "role": str(item.get("role") or ""),
                    "created_at": str(item.get("created_at") or ""),
                    "expires_at": str(item.get("expires_at") or ""),
                }
            )
        return out
