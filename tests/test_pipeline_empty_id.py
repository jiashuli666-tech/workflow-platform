#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""空 run id 不许变成 500 堆栈。

Grok 2026-12-01 以「新同事」身份验收时点出来的：
`POST /api/pipeline/manual/executor {"id": null, "stage": "highlight"}`
返回 **500** `unsupported operand type(s) for /: 'WindowsPath' and 'NoneType'`。

根因不是没校验，是校验写成了 `payload.get("id", "")` —— 那个默认值只在
**键不存在**时生效；键存在、值是 null 时拿到 None，一路走到 `RUNS_ROOT / None`。

这里钉三层：
1. `server.pipeline_run_id()`：None / 缺键 / 空白 / 非字符串，统一归一成 ""
2. `pipeline._load()`：非字符串或空白直接返回 None，任何调用方都拿不到异常
3. 手工工序入口（`set_manual_stage` / `run_manual_stage`）拿到空 id 是干净的失败

运行：py -3.12 -m unittest tests.test_pipeline_empty_id -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import pipeline  # noqa: E402
import server  # noqa: E402


class RunIdFromPayloadTests(unittest.TestCase):
    def test_null_id_becomes_empty(self):
        self.assertEqual(server.pipeline_run_id({"id": None, "stage": "highlight"}), "")

    def test_missing_key_becomes_empty(self):
        self.assertEqual(server.pipeline_run_id({"stage": "highlight"}), "")

    def test_blank_and_non_string(self):
        self.assertEqual(server.pipeline_run_id({"id": "   "}), "")
        self.assertEqual(server.pipeline_run_id({"id": ""}), "")
        self.assertEqual(server.pipeline_run_id({"id": 12345}), "12345")

    def test_real_id_is_stripped(self):
        self.assertEqual(server.pipeline_run_id({"id": "  run_1  "}), "run_1")


class LoadGuardTests(unittest.TestCase):
    def test_load_rejects_empty_ids(self):
        for bad in (None, "", "   ", 0, [], {}):
            with self.subTest(bad=bad):
                self.assertIsNone(pipeline._load(bad))

    def test_unknown_id_is_none_not_exception(self):
        self.assertIsNone(pipeline._load("根本没有这条流水线"))


class ManualEntriesTests(unittest.TestCase):
    def test_set_manual_stage_with_null_id_fails_cleanly(self):
        result = pipeline.set_manual_stage(None, "highlight", "done", "")
        self.assertFalse(result["ok"])
        self.assertIn("流水线不存在", result["error"])

    def test_run_manual_stage_with_null_id_fails_cleanly(self):
        result = pipeline.run_manual_stage(None, "highlight")
        self.assertFalse(result["ok"])
        self.assertIn("流水线不存在", result["error"])

    def test_run_manual_stage_with_blank_id_fails_cleanly(self):
        result = pipeline.run_manual_stage("   ", "highlight")
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
