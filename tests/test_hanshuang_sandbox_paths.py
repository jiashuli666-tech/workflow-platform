#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""寒霜沙箱闸门的下半截：工程目录 / 备份 / 日志也必须跟着挪走。

为什么单独一个文件
------------------
`test_sandbox_gate.py` 锁的是 config 层的库路径（HANSHUANG_DB / HANSHUANG_APP）。
但寒霜真正写盘的位置还有三个，在 `hanshuang_import.py` 里：
工程目录（每部剧的分镜/素材/导出）、备份目录、日志。

2026-11-27 实测发现的洞：`WORKFLOW_SANDBOX=1` 时库被挡住了，但

    works_root  = D:\\我的文件\\寒霜\\Works          ← 真实目录，存在
    backup_root = ...\\工作区\\_备份\\寒霜           ← 真实目录
    log_path    = ...\\工作区\\_日志\\hanshuang_import.jsonl

也就是说沙箱里跑一次 apply，库写不进去、**工程目录照样被写**。
半个闸门比没有闸门更危险，因为它让人以为已经隔离了。

这里锁死：沙箱模式下这三个位置都不许落在真实寒霜目录下，且都不存在；
非沙箱时保持 config.json 的原值（生产行为零变化）。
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

PROBE = r"""
import json, sys
sys.path.insert(0, %r)
import config, hanshuang_import as hi
print("RESULT " + json.dumps({
    "sandbox": bool(getattr(config, "_SANDBOX_MODE", False)),
    "db": str(config.HANSHUANG_DB),
    "works": str(hi.WORKS_ROOT),
    "backup": str(hi.BACKUP_ROOT),
    "log": str(hi.LOG_PATH),
    "works_exists": hi.WORKS_ROOT.exists(),
}, ensure_ascii=False))
""" % (str(CONSOLE),)


def run_probe(env_extra: dict) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("WORKFLOW_SANDBOX", None)
    env.pop("WORKFLOW_HANSHUANG_WORKS", None)
    env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=str(CONSOLE), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        raise AssertionError(
            "探针无输出\n" + proc.stdout[-1200:] + proc.stderr[-1200:]
        )
    return json.loads(lines[-1][len("RESULT "):])


class HanshuangSandboxPathsTest(unittest.TestCase):

    def test_sandbox_moves_works_backup_log(self) -> None:
        item = run_probe({"WORKFLOW_SANDBOX": "1"})
        self.assertTrue(item["sandbox"])
        sandbox_root = str(Path(item["db"]).parent)
        for key in ("works", "backup", "log"):
            value = item[key]
            self.assertTrue(
                value.startswith(sandbox_root),
                f"沙箱模式下 {key} 没被挪走：{value}",
            )
        self.assertFalse(
            item["works_exists"],
            "沙箱里的工程目录居然存在——占位必须不存在，写入才会立刻失败",
        )

    def test_no_sandbox_keeps_real_works(self) -> None:
        item = run_probe({})
        self.assertFalse(item["sandbox"])
        self.assertIn("寒霜", item["works"], "非沙箱时工程目录被意外改掉了")
        self.assertIn("_备份", item["backup"])
        self.assertIn("_日志", item["log"])

    def test_env_override_still_wins_in_normal_mode(self) -> None:
        with __import__("tempfile").TemporaryDirectory() as tmp:
            item = run_probe({"WORKFLOW_HANSHUANG_WORKS": tmp})
            self.assertFalse(item["sandbox"])
            self.assertEqual(Path(item["works"]), Path(tmp))


if __name__ == "__main__":
    unittest.main(verbosity=2)
