#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目卡路径测试：空路径不能数成「当前目录」。

背景（2026-11-27 16:00 实测发现）
--------------------------------
M1 迁移给「退婚」「听懂动物语言」反建了项目卡，但 `paths` 是空的 `{}`。
`projects.project_summary()` 里写的是：

    script_dir = Path(paths.get("script_dir", ""))
    ...
    _count_files(script_dir)

而 `Path("")` 在 Python 里等于 `.`（当前目录），`Path("").exists()` 是 True，
于是 `_count_files` 老老实实数了**当前工作目录**里的文件——2075 个。

结果老板点开「退婚」看到：

    剧本 2075 / 资产 2075 / 分镜 2075 / 成片 2075

四个一模一样的假数字。看着还挺大，不像是错的，所以特别容易混过去。

这和今天反复出现的是同一种病：**代码在动，但动的不是它声称在测的东西。**
空路径本该是「没有数据」，被当成了「当前目录」。

这里锁两件语义：
  1. `_count_files(Path(""))` 必须是 0，不是当前目录的文件数
  2. 项目卡 paths 为空时，summary 的四个计数必须全是 0

不锁「真实数据里有 paths」——那会随老板的操作变化，属于工具查的事
（见 tools/check_project_gate.py 的项目卡健康检查）。

运行：
    py -3.12 -m unittest tests.test_project_card_paths -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow_console"))

import projects  # noqa: E402


class EmptyPathTest(unittest.TestCase):
    def test_path_empty_string_is_cwd(self) -> None:
        """先把这个语言事实钉住：Path('') 就是当前目录。

        这条不是测项目代码，是测我们自己对 Python 行为的理解——
        今天那个 bug 就源于没人意识到这一点。
        """
        self.assertEqual(str(Path("")), ".")
        self.assertTrue(Path("").exists())

    def test_count_files_empty_path_returns_zero(self) -> None:
        """空路径必须当成「没有数据」，不能数当前目录。"""
        got = projects._count_files(Path(""))
        self.assertEqual(
            got, 0,
            f"_count_files(Path('')) 返回 {got}——它数的是当前目录，不是空项目。",
        )

    def test_first_files_empty_path_returns_empty(self) -> None:
        got = projects._first_files(Path(""))
        self.assertEqual(got, [], "空路径不该列出当前目录的文件")

    def test_count_files_missing_path_returns_zero(self) -> None:
        """不存在的路径本来就是 0，别在修空路径时改坏这条。"""
        got = projects._count_files(Path(REPO_ROOT) / "_definitely_not_here_")
        self.assertEqual(got, 0)


class ProjectSummaryTest(unittest.TestCase):
    def test_empty_paths_gives_zero_counts(self) -> None:
        """项目卡 paths 为空（迁移反建的那种），四个计数必须都是 0。"""
        card = {
            "id": "prj_test",
            "name": "测试剧",
            "paths": {},
        }
        summary = projects.project_summary(card)
        counts = summary["counts"]
        self.assertEqual(
            counts,
            {"scripts": 0, "assets": 0, "storyboards": 0, "deliver": 0},
            f"空 paths 的项目卡算出了 {counts}——四个数一模一样就说明都指向了当前目录",
        )
        self.assertEqual(summary["recent"], {"scripts": [], "storyboards": []})

    def test_missing_paths_key_gives_zero_counts(self) -> None:
        """连 paths 字段都没有的老卡，同样不能数当前目录。"""
        card = {"id": "prj_test2", "name": "没有路径"}
        summary = projects.project_summary(card)
        self.assertEqual(summary["counts"]["scripts"], 0)
        self.assertEqual(summary["counts"]["deliver"], 0)

    def test_partial_paths_only_counts_what_exists(self) -> None:
        """只填了一个路径时，其余三个是 0，不能串到当前目录。"""
        card = {
            "id": "prj_test3",
            "name": "半填",
            "paths": {"script_dir": str(REPO_ROOT / "_definitely_not_here_")},
        }
        summary = projects.project_summary(card)
        self.assertEqual(summary["counts"]["scripts"], 0)
        self.assertEqual(summary["counts"]["assets"], 0)
        self.assertEqual(summary["counts"]["storyboards"], 0)
        self.assertEqual(summary["counts"]["deliver"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
