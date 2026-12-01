# -*- coding: utf-8 -*-
"""数据导出的 HTTP 接口（只读，纯读 run state + 产物目录）。

模块在 `data_export.py`（Grok 写的，零写盘），这里只负责把结果装成接口形状，
路由挂一行在 server.py（和 prompt_versions / subtitles_api 同一个套路）。

    GET /api/data/export?project=<run_id>[&kind=cost]

    kind=cost   单剧成本台账（明细 13 列，字段口径见 docs/数据导出字段口径.md）
    kind=json   只要结构化数据，不带 csv 文本（前端表格用）

返回：

    {ok, kind, run_id, drama, fields[], rows[], csv, episodes[],
     sources:{rule_version, generated_at, sample_note, unavailable, warnings}}

为什么 csv 和 rows 一起给：前端要渲染表格用 rows，用户点「下载」要 csv 文本。
拆两个接口反而要算两遍（ffmpeg 量时长是最贵的一步）。

边界：
- 只读。落盘归调用方，接口不写任何文件（Grok 的模块本身也不写）。
- run_id 为空 / 流水线不存在 → 400，跟手工工序入口一个口径。
- 聚合表（多月多剧）还没做，`kind=cost_month` 明确报「未实现」，不假装成功。
"""
from __future__ import annotations

from urllib.parse import parse_qs

import data_export

# 已实现的导出类型。加了新类型在这里登记（值写成给用户看的说明）
KINDS = {
    "cost": "单剧成本台账（明细 13 列）",
}

# 还没实现、但已经定好名字的类型：明确报「未实现」而不是「不认识」。
# 豆包做汇总层时，把 cost_month 从这里删掉、加进 KINDS 再补一个分支就行，
# 不用改 handle_get，也不用改前端的错误处理。
PENDING_KINDS = {
    "cost_month": "聚合表（多月多剧）由汇总层提供，等豆包落地",
}


def export_payload(project: str, kind: str = "cost") -> dict:
    """纯函数：给定 run_id 和 kind，返回接口该返回的 dict。便于直接单测。"""
    project = (project or "").strip()
    kind = (kind or "cost").strip() or "cost"

    if not project:
        return {"ok": False, "error": "缺少流水线 id", "status": 400}

    if kind in PENDING_KINDS:
        return {
            "ok": False,
            "status": 400,
            "error": f"{PENDING_KINDS[kind]}；目前可用：kind=cost",
        }
    if kind not in KINDS:
        return {
            "ok": False,
            "status": 400,
            "error": f"不认识的导出类型：{kind}。可用：" + "、".join(sorted(KINDS)),
        }

    report = data_export.build(project)
    if not report.get("ok"):
        return {
            "ok": False,
            "status": 400,
            "error": str(report.get("error") or "导出失败"),
        }

    return {
        "ok": True,
        "kind": kind,
        "run_id": report.get("run_id") or project,
        "drama": report.get("drama") or "",
        "fields": report.get("columns") or data_export.COLUMNS,
        "rows": report.get("cost_rows") or [],
        "episodes": report.get("episodes") or [],
        "stages": report.get("stages") or [],
        "assets": report.get("assets") or {},
        "storyboard": report.get("storyboard") or {},
        # 表格那几列「系统没有来源」的，值必须带理由一起回来，前端才好显示「—（为什么）」
        "unavailable": report.get("unavailable") or {},
        "warnings": report.get("warnings") or [],
        "csv": data_export.to_csv(report),
        "sources": {
            "rule_version": report.get("rule_version") or "",
            "generated_at": report.get("generated_at") or "",
            "sample_note": report.get("sample_note") or "",
        },
    }


def handle_get(handler, parsed) -> bool:
    if not parsed.path.startswith("/api/data/"):
        return False

    if parsed.path != "/api/data/export":
        handler.send_json({"ok": False, "error": "数据接口不存在"}, 404)
        return True

    params = parse_qs(parsed.query)
    project = (params.get("project") or [""])[0]
    kind = (params.get("kind") or ["cost"])[0]

    # 项目闸必须在这里单独判一次：本模块挂在 gate_run_by_query 之前，
    # 而那个闸只认 query 里的 `id=`，不认 `project=`。不判的话，
    # 任何登录用户猜到别人的 run_id 就能导出别人的成本数据。
    if project and not handler.check_any_access(project):
        return True  # check_any_access 已经发出 403/404

    try:
        result = export_payload(project, kind)
    except Exception as exc:  # 只读接口，报错也要是可读的中文
        handler.send_json({"ok": False, "error": f"导出失败：{exc}"}, 500)
        return True

    status = int(result.pop("status", 200) or 200)
    handler.send_json(result, status)
    return True
