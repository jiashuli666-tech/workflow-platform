#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""skill_bridge 的实跑用例。

重点不是「函数能返回 ok」，而是三条今天定下的硬约束真的成立：
  1. 副本执行：业务目录里的原文件一个字节都不能变
  2. 输出重定向：哪怕脚本自己默认往「分镜同目录」写文件，也只能落在临时目录
  3. 白名单：注册表外的名字直接拒

用假的 skill 脚本（临时目录里现造）来验，不依赖本机 76 个真实技能，
这样谁 clone 下来都能跑。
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
# 故意模拟真实技能的行为：默认往「分镜同目录」写一个 .repaired.txt
(sb.parent / (sb.stem + ".repaired.txt")).write_text("repaired", encoding="utf-8")
# 再模拟明确指定的 --out
Path(args.out).write_text("explicit out", encoding="utf-8")
report = Path(args.report)
report.mkdir(parents=True, exist_ok=True)
(report / "体检.md").write_text("# 体检\\nover=0 missing=0\\n", encoding="utf-8")
print("over=0 missing=0 costume=0")
'''


class SkillBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wf_skill_test_"))
        root = self.tmp / "skill库"
        script = (
            root
            / "01_寒霜AI"
            / "hanshuang-storyboard-repair"
            / "scripts"
            / "audit_repair.py"
        )
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(FAKE_SCRIPT, encoding="utf-8")

        self.business = self.tmp / "剧目录" / "03_分镜脚本"
        self.business.mkdir(parents=True, exist_ok=True)
        self.storyboard = self.business / "被逼下乡-01-分镜.txt"
        self.storyboard.write_text("E01:1 @张三 @场景A\n", encoding="utf-8")
        self.assets = self.business / "资产清单.json"
        self.assets.write_text('{"角色": {}}', encoding="utf-8")

        self._old_env = os.environ.get("WORKFLOW_SKILL_LIB")
        os.environ["WORKFLOW_SKILL_LIB"] = str(root)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("WORKFLOW_SKILL_LIB", None)
        else:
            os.environ["WORKFLOW_SKILL_LIB"] = self._old_env
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_run_does_not_touch_business_dir(self) -> None:
        before = skill_bridge.dir_fingerprint(self.business)
        result = skill_bridge.run_skill(
            "hanshuang-storyboard-repair",
            storyboard=self.storyboard,
            assets=self.assets,
            episode=1,
        )
        after = skill_bridge.dir_fingerprint(self.business)

        self.assertTrue(result.get("ok"), result)
        # 脚本确实往「输入文件同目录」写了东西 —— 但它拿到的是副本
        self.assertEqual(before, after, "业务目录被改动了，副本隔离失效")
        self.assertEqual(result.get("business_dir_changed"), [])
        # 原文件内容没变
        self.assertEqual(
            self.storyboard.read_text(encoding="utf-8"), "E01:1 @张三 @场景A\n"
        )

    def test_report_is_collected_from_temp_dir(self) -> None:
        result = skill_bridge.run_skill(
            "hanshuang-storyboard-repair",
            storyboard=self.storyboard,
            assets=self.assets,
        )
        self.assertTrue(result.get("ok"), result)
        self.assertIn("体检.md", result.get("report_files") or [])
        self.assertIn("over=0", result.get("summary") or "")

    def test_unknown_skill_is_rejected(self) -> None:
        result = skill_bridge.run_skill(
            "rm-rf-everything", storyboard=self.storyboard, assets=self.assets
        )
        self.assertFalse(result.get("ok"))
        self.assertIn("未授权", result.get("error") or "")

    def test_missing_storyboard_is_reported(self) -> None:
        missing = self.business / "不存在-02-分镜.txt"
        result = skill_bridge.run_skill(
            "hanshuang-storyboard-repair", storyboard=missing, assets=self.assets
        )
        self.assertFalse(result.get("ok"))
        self.assertIn("分镜", result.get("error") or "")

    def test_fingerprint_diff_lists_added_and_changed(self) -> None:
        before = {"a.txt": (10, 1), "b.txt": (20, 2)}
        after = {"a.txt": (10, 1), "b.txt": (21, 2), "c.txt": (1, 1)}
        lines = skill_bridge.diff_fingerprint(before, after)
        joined = " ".join(lines)
        self.assertIn("c.txt", joined)
        self.assertIn("b.txt", joined)
        self.assertEqual(skill_bridge.diff_fingerprint(before, before), [])

    def test_list_skills_only_when_root_exists(self) -> None:
        names = {item["name"] for item in skill_bridge.list_skills()}
        self.assertIn("hanshuang-storyboard-repair", names)
        os.environ["WORKFLOW_SKILL_LIB"] = str(self.tmp / "不存在的库")
        self.assertEqual(skill_bridge.list_skills(), [])
        self.assertFalse(skill_bridge.available())


if __name__ == "__main__":
    unittest.main()
