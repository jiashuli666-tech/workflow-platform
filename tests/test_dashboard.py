#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""仪表盘聚合接口的用例。

守的三条：
  1. 数字取自工序结果（`stages.*.result`），不是文件条目数——两者不一致
     （资产清单文件里 142 个场景条目、流水线统计口径是 80）
  2. 没做过的工序 → 返回 None，**不返回 0**。「没做过」和「结果是零」
     在界面上是两回事，用 0 冒充会让仪表盘报假数
  3. 手工工序与内置工序同 key 时不重复出行

用假 state 直接喂，不依赖本机任何 run 数据，谁 clone 都能跑。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import pipeline  # noqa: E402


def make_state(script_dir: Path, storyboard_dir: Path) -> dict:
    return {
        "drama": "测试剧",
        "style_dir": "仿真人",
        "project_id": "proj_x",
        "selected_episode": "01",
        "updated_at": "2026-11-28T00:00:00+08:00",
        "paths": {
            "script_dir": str(script_dir),
            "storyboard_dir": str(storyboard_dir),
            "asset_manifest_dir": str(script_dir.parent / "资产"),
        },
        "stages": {
            "split": {"status": "done"},
            "assets": {
                "status": "done",
                "result": {
                    "counts": {"人物": 111, "场景": 80, "道具": 23, "total": 214}
                },
            },
            "storyboard": {
                "status": "done",
                "result": {"total": 60, "completed": 60, "failed": 0, "chars": 1234},
            },
            "storyboard_check": {
                "status": "done",
                "result": {"episode": 1, "stdout": "段数 11 ｜ 镜头 53 ｜ 台词 26 句\n问题: 无\n"},
            },
        },
        "manual_stages": {},
        "events": [{"kind": "chat", "text": "hi"}],
    }


class DashboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wf_dashboard_"))
        self.script_dir = self.tmp / "剧本"
        self.storyboard_dir = self.tmp / "分镜"
        self.script_dir.mkdir()
        self.storyboard_dir.mkdir()
        for n in ("01", "02", "03"):
            (self.script_dir / f"测试剧-{n}.txt").write_text("x", encoding="utf-8")
        self.state = make_state(self.script_dir, self.storyboard_dir)

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_dashboard(self, state: dict | None = None) -> dict:
        with mock.patch.object(pipeline, "_load", lambda rid: state or self.state):
            return pipeline.dashboard("run_x")

    def test_numbers_come_from_stage_results(self) -> None:
        data = self.run_dashboard()
        self.assertTrue(data["ok"])
        self.assertEqual(data["kpis"]["episodes"], 3)  # 剧本目录里 3 个文件
        self.assertEqual(data["assets"]["total"], 214)
        self.assertEqual(data["assets"]["locations"], 80)
        self.assertEqual(data["storyboard"]["completed"], 60)
        self.assertEqual(data["storyboard_check"]["segments"], 11)
        self.assertEqual(data["storyboard_check"]["issues"], 0)

    def test_missing_stages_are_none_not_zero(self) -> None:
        state = dict(self.state)
        state["stages"] = {"split": {"status": "done"}}
        data = self.run_dashboard(state)
        self.assertIsNone(data["assets"], "没做提资产时不能返回 0")
        self.assertIsNone(data["storyboard"])
        self.assertIsNone(data["storyboard_check"])

    def test_stage_rows_are_not_duplicated(self) -> None:
        state = dict(self.state)
        state["manual_stages"] = {"asset_gen": {"status": "done"}}
        data = self.run_dashboard(state)
        keys = [row["key"] for row in data["stages"]]
        self.assertEqual(len(keys), len(set(keys)), f"出现重复工序行：{keys}")

    def test_unknown_run_reports_error(self) -> None:
        with mock.patch.object(pipeline, "_load", lambda rid: None):
            data = pipeline.dashboard("nope")
        self.assertFalse(data["ok"])


if __name__ == "__main__":
    unittest.main()
