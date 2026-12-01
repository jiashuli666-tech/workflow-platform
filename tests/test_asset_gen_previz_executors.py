#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生图 / 白膜预演两个执行器的接线契约。

守四件事：

1. 两个字都注册上了（没注册界面点开就是「尚未接入」的假按钮）
2. 字字不在线时**原样透传** probe 的原因（down / occupied / bad-response 不合并）
3. 不勾「写入」不提交、不启动（plan only）
4. 底层报错不吞成成功；白膜是异步工序，文案说「已启动」而不是「已完成」

全部用桩：不碰字字、不碰流水线状态。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import executors  # noqa: E402

STATE = {
    "id": "run_x",
    "drama": "测试剧",
    "style": "real",
    "style_dir": "仿真人",
    "paths": {},
    "episodes": ["1", "2", "3"],
}

OFFLINE = {
    "ok": False,
    "reason": "occupied",
    "error": "127.0.0.1:8766 被别的程序占用了（字字接口返回 HTTP 404）。",
}


class RegistryTest(unittest.TestCase):
    def test_asset_gen_and_previz_registered(self):
        stages = {item["stage"] for item in executors.stages()}
        self.assertIn("asset_gen", stages)
        self.assertIn("previz", stages)


class AssetGenTests(unittest.TestCase):
    def test_offline_error_is_passed_through_verbatim(self):
        with mock.patch("zizi.probe", return_value=OFFLINE):
            result = executors.run("asset_gen", "run_x", STATE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "occupied")
        self.assertIn("被别的程序占用", result["error"])

    def test_plan_only_does_not_submit(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline.asset_gen_state",
                        return_value={"ok": True, "stage": "pending",
                                      "result": {"entity_counts": {"character": 5, "location": 2},
                                                 "queue": []}}), \
             mock.patch("pipeline.asset_gen_generate") as gen:
            result = executors.run("asset_gen", "run_x", STATE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["plan"]["entity_counts"]["character"], 5)
        self.assertIn("未勾选", result["message"])
        gen.assert_not_called()

    def test_apply_submits_and_reports(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline.asset_gen_state",
                        return_value={"ok": True, "stage": "pending",
                                      "result": {"entity_counts": {"character": 1}, "queue": []}}), \
             mock.patch("pipeline.asset_gen_generate",
                        return_value={"ok": True, "submitted": 1}) as gen:
            result = executors.run("asset_gen", "run_x", STATE, apply=True)
        self.assertTrue(result["ok"], result)
        gen.assert_called_once()
        self.assertIn("已提交", result["message"])

    def test_generate_failure_is_not_swallowed(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline.asset_gen_state",
                        return_value={"ok": True, "result": {"entity_counts": {}, "queue": []}}), \
             mock.patch("pipeline.asset_gen_generate",
                        return_value={"ok": False, "error": "先确认资产清单入库"}):
            result = executors.run("asset_gen", "run_x", STATE, apply=True)
        self.assertFalse(result["ok"])
        self.assertIn("先确认资产清单入库", result["error"])


class PrevizTests(unittest.TestCase):
    def test_offline_error_is_passed_through_verbatim(self):
        with mock.patch("zizi.probe", return_value=OFFLINE):
            result = executors.run("previz", "run_x", STATE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "occupied")
        self.assertIn("8766", result["error"])

    def test_plan_only_does_not_start_batch(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline._episode_numbers", return_value=[1, 2, 3]), \
             mock.patch("pipeline.start_previz_batch") as start:
            result = executors.run("previz", "run_x", STATE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["plan"]["total"], 3)
        self.assertIn("未勾选", result["message"])
        start.assert_not_called()

    def test_apply_parses_episode_range(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline._episode_numbers", return_value=[1, 2, 3, 7]), \
             mock.patch("pipeline.start_previz_batch",
                        return_value={"ok": True}) as start:
            result = executors.run("previz", "run_x", STATE, apply=True, episodes="1-3,7")
        self.assertTrue(result["ok"], result)
        self.assertEqual(start.call_args.args[1], [1, 2, 3, 7])
        # 异步工序：说「已启动」，不能说「已完成」
        self.assertIn("已启动", result["message"])
        self.assertNotIn("已完成", result["message"])

    def test_bad_episode_range_is_rejected(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline.start_previz_batch") as start:
            result = executors.run("previz", "run_x", STATE, apply=True, episodes="一集")
        self.assertFalse(result["ok"])
        self.assertIn("看不懂", result["error"])
        start.assert_not_called()

    def test_start_failure_is_not_swallowed(self):
        with mock.patch("zizi.probe", return_value={"ok": True}), \
             mock.patch("pipeline._episode_numbers", return_value=[1]), \
             mock.patch("pipeline.start_previz_batch",
                        return_value={"ok": False, "error": "批量白膜预演已经在运行"}):
            result = executors.run("previz", "run_x", STATE, apply=True)
        self.assertFalse(result["ok"])
        self.assertIn("已经在运行", result["error"])


if __name__ == "__main__":
    unittest.main()
