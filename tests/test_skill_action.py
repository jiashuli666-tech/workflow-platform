#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""聊天框「调用技能」这一段的实跑用例（pipeline._run_skill_action）。

锁三件事：
  1. 路径全部由后端从 state 推导，动作里塞路径字段也不生效
  2. 集号必须落在当前剧本范围内，越界直接拒（不跑脚本）
  3. 真跑一次以后，业务目录的文件指纹一个都不能变

用临时目录里现造的假技能库，不依赖本机 76 个真实技能。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import pipeline  # noqa: E402
import skill_bridge  # noqa: E402

FAKE_SCRIPT = '''\
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--storyboard", required=True)
parser.add_argument("--assets", required=True)
parser.add_argument("--report", default="")
parser.add_argument("--out", default="")
parser.add_argument("--episode", type=int, default=0)
args = parser.parse_args()

sb = Path(args.storyboard)
# 真实脚本的默认行为：往「输入文件同目录」写 .repaired.txt
(sb.parent / (sb.stem + ".repaired.txt")).write_text("x", encoding="utf-8")
Path(args.out).write_text("x", encoding="utf-8")
Path(args.report).mkdir(parents=True, exist_ok=True)
(Path(args.report) / "分镜体检.md").write_text("# 体检\\nover=0 missing=0\\n", encoding="utf-8")
print("over=0 missing=0 costume=0")
'''


class SkillActionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wf_skill_action_"))
        script = (
            self.tmp
            / "skill库"
            / "01_寒霜AI"
            / "hanshuang-storyboard-repair"
            / "scripts"
            / "audit_repair.py"
        )
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(FAKE_SCRIPT, encoding="utf-8")

        self.script_dir = self.tmp / "run" / "剧本"
        self.storyboard_dir = self.tmp / "run" / "分镜"
        self.asset_dir = self.tmp / "run" / "资产"
        for path in (self.script_dir, self.storyboard_dir, self.asset_dir):
            path.mkdir(parents=True, exist_ok=True)
        (self.script_dir / "测试剧-01.txt").write_text("第一集", encoding="utf-8")
        (self.script_dir / "测试剧-02.txt").write_text("第二集", encoding="utf-8")
        (self.storyboard_dir / "测试剧-01-分镜.txt").write_text(
            "E01:1 @张三\n", encoding="utf-8"
        )
        (self.asset_dir / "资产清单.json").write_text("{}", encoding="utf-8")

        self.state = {
            "drama": "测试剧",
            "selected_episode": "01",
            "paths": {
                "script_dir": str(self.script_dir),
                "storyboard_dir": str(self.storyboard_dir),
                "asset_manifest_dir": str(self.asset_dir),
            },
        }
        self._old_env = os.environ.get("WORKFLOW_SKILL_LIB")
        os.environ["WORKFLOW_SKILL_LIB"] = str(self.tmp / "skill库")

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("WORKFLOW_SKILL_LIB", None)
        else:
            os.environ["WORKFLOW_SKILL_LIB"] = self._old_env
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_run_skill_action_keeps_business_dir(self) -> None:
        before = skill_bridge.dir_fingerprint(self.storyboard_dir)
        result = pipeline._run_skill_action(
            self.state,
            {"type": "skill", "name": "hanshuang-storyboard-repair", "episode": "1"},
        )
        after = skill_bridge.dir_fingerprint(self.storyboard_dir)

        self.assertTrue(result.get("ok"), result)
        self.assertIn("体检", result.get("summary") or "")
        self.assertEqual(before, after, "业务目录被写入了文件，副本隔离失效")

    def test_action_path_field_is_ignored(self) -> None:
        """动作里塞 path 不该生效——后端只用 state 推导出来的路径。"""
        before = skill_bridge.dir_fingerprint(self.storyboard_dir)
        result = pipeline._run_skill_action(
            self.state,
            {
                "type": "skill",
                "name": "hanshuang-storyboard-repair",
                "episode": "1",
                "storyboard": str(Path(os.environ.get("WINDIR", "C:/")) / "win.ini"),
                "path": "D:/随便写的.txt",
            },
        )
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(before, skill_bridge.dir_fingerprint(self.storyboard_dir))

    def test_episode_out_of_range_is_rejected(self) -> None:
        result = pipeline._run_skill_action(
            self.state,
            {"type": "skill", "name": "hanshuang-storyboard-repair", "episode": "09"},
        )
        self.assertFalse(result.get("ok"))
        self.assertIn("不在当前剧本范围", result.get("error") or "")

    def test_unknown_skill_name_is_rejected(self) -> None:
        result = pipeline._run_skill_action(
            self.state, {"type": "skill", "name": "随便编一个", "episode": "1"}
        )
        self.assertFalse(result.get("ok"))
        self.assertIn("未授权", result.get("error") or "")

    def test_label_and_registry_are_consistent(self) -> None:
        label = pipeline._chat_action_label(
            {"type": "skill", "name": "hanshuang-storyboard-repair"}
        )
        self.assertIn("分镜体检", label)

    def test_planner_sees_skills_and_drops_unknown_names(self) -> None:
        """规划器拿到的 prompt 里要有技能清单；白名单外的名字必须被丢掉。"""
        from unittest import mock

        captured = {}

        def fake_magpie(system, user, model_id, **kwargs):
            captured["system"] = system
            return (
                '{"reply":"好的","actions":['
                '{"type":"skill","name":"hanshuang-storyboard-repair","episode":"01"},'
                '{"type":"skill","name":"随手编的名字"}]}'
            )

        with mock.patch.object(pipeline, "_magpie_text", fake_magpie):
            actions, _ = pipeline._chat_model_plan(
                self.state, "第一集分镜体检一下", "test-model"
            )

        self.assertIn("hanshuang-storyboard-repair", captured.get("system", ""))
        self.assertEqual(len(actions), 1, actions)
        self.assertEqual(actions[0]["name"], "hanshuang-storyboard-repair")


if __name__ == "__main__":
    unittest.main()
