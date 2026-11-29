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

    def test_stage_only_in_stages_is_not_dropped(self) -> None:
        """生资产这个 key 不在 STAGE_LABELS 里，只出现在 stages 时会被漏掉。

        2026-11-29 实跑发现的：七零S2 / 端到端测试剧的 manual_stages 是空的，
        staging 里的 asset_gen 整行消失，工序总数少数一个。这里用「只填 stages」
        的 state 把这条钉住。
        """
        state = dict(self.state)
        state["stages"] = dict(self.state["stages"])
        state["stages"]["asset_gen"] = {"status": "needs_confirmation"}
        state["manual_stages"] = {}
        data = self.run_dashboard(state)
        rows = {row["key"]: row for row in data["stages"]}
        self.assertIn("asset_gen", rows, f"stages 里的 asset_gen 被漏掉了：{list(rows)}")
        self.assertEqual(rows["asset_gen"]["status"], "needs_confirmation")
        self.assertEqual(rows["asset_gen"]["label"], "生资产")

    def test_manual_status_wins_over_stages(self) -> None:
        """同一个 key 两边都有时以 manual 为准（人工确认后的状态更真实）。"""
        state = dict(self.state)
        state["stages"] = dict(self.state["stages"])
        state["stages"]["asset_gen"] = {"status": "needs_confirmation"}
        state["manual_stages"] = {"asset_gen": {"status": "done"}}
        data = self.run_dashboard(state)
        rows = {row["key"]: row for row in data["stages"]}
        self.assertEqual(rows["asset_gen"]["status"], "done")
        self.assertEqual([r["key"] for r in data["stages"]].count("asset_gen"), 1)

    def test_problem_count_is_parsed_not_hidden(self) -> None:
        """质检有问题时脚本打「问题 12 条：」，不能当成「没数据」返回 None。"""
        state = dict(self.state)
        state["stages"] = dict(self.state["stages"])
        state["stages"]["storyboard_check"] = {
            "status": "done",
            "result": {
                "episode": 3,
                "stdout": "段数 9 ｜ 镜头 40 ｜ 台词 18 句\n问题 12 条：\n- 第3集第2段 缺资产\n",
            },
        }
        data = self.run_dashboard(state)
        self.assertEqual(data["storyboard_check"]["issues"], 12)
        self.assertEqual(data["storyboard_check"]["episode"], "03")

    def test_activity_is_trimmed(self) -> None:
        """首页只用得到一句话，别把 stdout 和用户对象整条塞给前端。"""
        state = dict(self.state)
        state["events"] = [
            {
                "at": "2026-11-28T10:00:00+08:00",
                "text": "完成第 01 集分镜质检",
                "stage": "storyboard_check",
                "kind": "stage",
                "data": {"stdout": "x" * 5000},
                "actor": {"id": "usr_1", "username": "someone"},
            }
        ]
        data = self.run_dashboard(state)
        self.assertEqual(len(data["activity"]), 1)
        self.assertEqual(set(data["activity"][0]), {"at", "text", "stage", "kind"})

    def test_unknown_run_reports_error(self) -> None:
        with mock.patch.object(pipeline, "_load", lambda rid: None):
            data = pipeline.dashboard("nope")
        self.assertFalse(data["ok"])


if __name__ == "__main__":
    unittest.main()
