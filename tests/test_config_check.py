#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""环境自检的「必需 / 可选」语义测试。

背景
----
团队里每人装一份独立工作台（路线 B）。新机器上天然没有 magpie、寒霜库、
剪映草稿这些本机专属依赖，环境自检会一片红——但主流程其实完全能用。

所以自检项分了两类，并且**总状态只看必需项**：可选依赖缺失只该显示成灰色
「未配置」，不该让整个工作台报异常。这条语义如果被改回去，同事一装上就会
以为装坏了。

运行：

    py -3.12 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

# 模拟「同事刚装好的机器」：可选依赖全部缺失
PROBE = r'''
import json
from pathlib import Path
from unittest import mock
import config
import server

with mock.patch.object(config, "HANSHUANG_DB", Path("Z:/nonexistent/hs.db")), \
     mock.patch.object(config, "JIANYING_DRAFTS", Path("Z:/nonexistent/drafts")), \
     mock.patch.object(server, "port_open", return_value=False):
    result = server.build_config_check()

print(json.dumps({
    "ok": result["ok"],
    "required_total": result["required_total"],
    "required_failed": result["required_failed"],
    "optional_failed": result["optional_failed"],
    "all_have_optional_field": all("optional" in item for item in result["checks"]),
}, ensure_ascii=False))
'''


class ConfigCheckSemanticsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=str(CONSOLE),
            env=env,
            capture_output=True,
            timeout=180,
        )
        if proc.returncode != 0:
            raise AssertionError(
                "导入 server 失败:\n" + proc.stderr.decode("utf-8", "replace")
            )
        cls.data = json.loads(proc.stdout.decode("utf-8"))

    def test_every_item_declares_optional(self) -> None:
        """每一项都要明确标出是不是可选，界面才能决定标红还是标灰。"""
        self.assertTrue(self.data["all_have_optional_field"])

    def test_missing_optional_deps_do_not_fail_overall(self) -> None:
        """可选依赖全缺失时，总状态仍必须是 OK。"""
        self.assertGreaterEqual(self.data["required_total"], 3, "必需项少于 3 项，分类可能错了")
        self.assertGreater(
            self.data["optional_failed"], 0, "模拟的缺失没被识别成可选失败，用例没生效"
        )
        self.assertEqual(self.data["required_failed"], 0, "必需项不该在这个用例里失败")
        self.assertTrue(
            self.data["ok"],
            "可选依赖缺失把整个自检判成了异常——同事新装的机器会一片红",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
