#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""手动执行器接口的白名单边界测试。

背景
----
`/api/pipeline/manual/executor` 是少数几个"接受用户输入就能干活"的接口，
它会调外部工具（字幕质检、配乐）。安全性完全靠两道白名单：

  1. stage 必须在 `MANUAL_STAGE_LABELS` 里（只认人工确认工序）
  2. 且必须已注册进 `executors`（只认写好的执行器）

这里守住这两道，另外加一条契约：注册表里不许出现不在 `MANUAL_STAGE_LABELS`
里的工序。否则将来有人注册一个新 stage，第一道校验就被绕过了。

测试全部走子进程：pipeline 是万行模块，导入时读配置、扫目录，
放在同一个进程里跑会污染本机状态，也测不准。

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

PROBE = r'''
import json
from unittest import mock
import pipeline
import executors

out = {}

# 契约：注册表里的每个工序都必须同时是「人工确认工序」
out["registry_outsiders"] = [
    item["stage"]
    for item in executors.stages()
    if item["stage"] not in pipeline.MANUAL_STAGE_LABELS
]
out["registry_stages"] = [item["stage"] for item in executors.stages()]

state = {"drama": "测试剧", "paths": {}}
cases = ("split", "storyboard", "assets", "", "nope", "../evil", "subtitle")

with mock.patch.object(pipeline, "_load", return_value=state):
    for stage in cases:
        try:
            result = pipeline.run_manual_stage("fake-run", stage)
        except Exception as exc:  # 抛异常本身就是失败信号
            out[stage or "(empty)"] = {"raised": f"{type(exc).__name__}: {exc}"}
            continue
        out[stage or "(empty)"] = {
            "ok": result.get("ok"),
            "error": str(result.get("error") or ""),
        }

# 流水线不存在时必须是明确报错，而不是抛异常
with mock.patch.object(pipeline, "_load", return_value=None):
    missing = pipeline.run_manual_stage("no-such-run", "subtitle")
out["missing_run"] = {"ok": missing.get("ok"), "error": str(missing.get("error") or "")}

print(json.dumps(out, ensure_ascii=False))
'''


def run_probe() -> dict:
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
            "导入 pipeline 失败:\n" + proc.stderr.decode("utf-8", "replace")
        )
    return json.loads(proc.stdout.decode("utf-8"))


class ExecutorWhitelistTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = run_probe()

    def test_registry_only_contains_manual_stages(self) -> None:
        """注册表里不能有不在人工确认工序表里的 stage。"""
        self.assertEqual(
            self.data["registry_outsiders"],
            [],
            "这些执行器注册在非人工工序上，会绕过第一道白名单校验: "
            + ", ".join(self.data["registry_outsiders"]),
        )

    def test_auto_stages_are_rejected(self) -> None:
        """自动执行链路里的工序（split/storyboard/assets）不能走这个接口。"""
        for stage in ("split", "storyboard", "assets"):
            with self.subTest(stage=stage):
                item = self.data[stage]
                self.assertNotIn("raised", item, f"{stage} 抛异常了: {item}")
                self.assertFalse(item["ok"], f"{stage} 不该被接受")
                self.assertIn("不是人工确认工序", item["error"])

    def test_unknown_or_empty_stage_rejected(self) -> None:
        """空串、随便写的名字、带路径穿越的字符串，一律拒绝且不抛异常。"""
        for stage in ("", "nope", "../evil"):
            key = stage or "(empty)"
            with self.subTest(stage=key):
                item = self.data[key]
                self.assertNotIn("raised", item, f"{key} 抛异常了: {item}")
                self.assertFalse(item["ok"], f"{key} 不该被接受")

    def test_missing_run_reports_error(self) -> None:
        """流水线不存在时给明确错误，不能抛异常。"""
        item = self.data["missing_run"]
        self.assertFalse(item["ok"])
        self.assertIn("流水线不存在", item["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
