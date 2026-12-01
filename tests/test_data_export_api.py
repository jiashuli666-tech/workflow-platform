#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""data_export_api 的接口形状用例。

模块本身（取值逻辑）由 Grok 的 tests/test_data_export.py 覆盖，这里只守接口层：

1. 空 project / 未知 kind / 未实现的聚合表 → 400，不假装成功
2. 正常路径把 report 装成 {fields, rows, csv, sources}，字段名不能漂
3. 表格里「系统没有来源」的列必须带着理由回来（前端要显示「—（为什么）」）
4. 路由只认 /api/data/，别截胡别人的请求

http 层用假 handler，不启服务、不读真实流水线。
运行：py -3.12 -m unittest tests.test_data_export_api -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import data_export  # noqa: E402
import data_export_api  # noqa: E402


class FakeHandler:
    """假 handler：send_json 记账，check_any_access 默认放行。"""

    def __init__(self, allow=True):
        self.calls = []
        self.allow = allow
        self.gated = []

    def send_json(self, payload, status=200):
        self.calls.append((status, payload))

    def check_any_access(self, ident, write=False):
        self.gated.append((ident, write))
        if self.allow:
            return True
        self.send_json({"ok": False, "error": "无权访问该项目"}, 403)
        return False


def _report(**overrides) -> dict:
    base = {
        "ok": True,
        "run_id": "run_1",
        "drama": "测试剧",
        "project_id": "p1",
        "columns": list(data_export.COLUMNS),
        "cost_rows": [{
            "月份": "2026-11",
            "序号": 1,
            "制作周期": None,
            "剧名": "测试剧",
            "集数区间": "1-2",
            "剪辑": None,
            "时长(分.秒)": "15.30",
            "换算(分钟)": 15.5,
            "消费金额(元)": None,
            "单位成本(元/分)": None,
            "天数": None,
            "平均日产量(分/天)": None,
            "备注": None,
        }],
        "episodes": [{"集号": 1, "文件": "1.mp4", "时长(分.秒)": "15.30", "换算(分钟)": 15.5, "大小(MB)": 12.0}],
        "stages": [],
        "assets": {"character": 2},
        "storyboard": {"total": 10, "completed": 10, "failed": 0},
        "sample_note": "",
        "rule_version": "duration-rule-v1",
        "unavailable": dict(data_export.SYSTEM_UNAVAILABLE),
        "warnings": [],
        "generated_at": "2026-12-01T13:00:00+08:00",
    }
    base.update(overrides)
    return base


class PayloadTests(unittest.TestCase):
    def test_missing_project_is_400(self):
        result = data_export_api.export_payload("")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 400)
        self.assertIn("缺少流水线 id", result["error"])

    def test_unknown_kind_is_400_and_lists_kinds(self):
        result = data_export_api.export_payload("run_1", "whatever")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 400)
        self.assertIn("cost", result["error"])

    def test_cost_month_is_explicitly_unimplemented(self):
        result = data_export_api.export_payload("run_1", "cost_month")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 400)
        self.assertIn("汇总层", result["error"])
        self.assertIn("kind=cost", result["error"])

    def test_success_shape(self):
        with mock.patch("data_export.build", return_value=_report()) as build, \
             mock.patch("data_export.to_csv", return_value="\ufeff月份\n"):
            result = data_export_api.export_payload("run_1")
        build.assert_called_once_with("run_1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"], "cost")
        self.assertEqual(result["fields"], list(data_export.COLUMNS))
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["csv"].startswith("\ufeff"))
        self.assertEqual(result["sources"]["rule_version"], "duration-rule-v1")
        self.assertEqual(result["sources"]["generated_at"], "2026-12-01T13:00:00+08:00")
        # 「系统没有来源」的三列必须带理由
        self.assertIn("剪辑", result["unavailable"])
        self.assertTrue(result["unavailable"]["消费金额(元)"])

    def test_build_failure_becomes_400(self):
        with mock.patch("data_export.build", return_value={"ok": False, "error": "流水线不存在：x"}):
            result = data_export_api.export_payload("x")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 400)
        self.assertIn("流水线不存在", result["error"])


class RouteTests(unittest.TestCase):
    def test_other_paths_not_handled(self):
        handler = FakeHandler()
        self.assertFalse(data_export_api.handle_get(handler, urlparse("/api/health")))
        self.assertEqual(handler.calls, [])

    def test_unknown_data_path_is_404(self):
        handler = FakeHandler()
        self.assertTrue(data_export_api.handle_get(handler, urlparse("/api/data/nope")))
        self.assertEqual(handler.calls[0][0], 404)

    def test_export_route_ok(self):
        handler = FakeHandler()
        with mock.patch("data_export.build", return_value=_report()), \
             mock.patch("data_export.to_csv", return_value="csv"):
            handled = data_export_api.handle_get(
                handler, urlparse("/api/data/export?project=run_1&kind=cost")
            )
        self.assertTrue(handled)
        status, payload = handler.calls[0]
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["drama"], "测试剧")
        self.assertNotIn("status", payload)

    def test_export_route_is_gated_by_project(self):
        """项目闸：不允许时直接 403，且**不调用** build（不能先算再拦）。"""
        handler = FakeHandler(allow=False)
        with mock.patch("data_export.build") as build:
            data_export_api.handle_get(
                handler, urlparse("/api/data/export?project=别人家的run")
            )
        build.assert_not_called()
        self.assertEqual(handler.gated, [("别人家的run", False)])
        self.assertEqual(handler.calls[0][0], 403)

    def test_export_route_missing_project_is_400(self):
        handler = FakeHandler()
        data_export_api.handle_get(handler, urlparse("/api/data/export"))
        status, payload = handler.calls[0]
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main()
