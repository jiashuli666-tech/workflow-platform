#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""寒霜沙箱物理闸门：WORKFLOW_SANDBOX=1 时必须接触不到真实寒霜库。

背景
----
寒霜库是外部系统的 SQLite（170MB、不可再生）。此前隔离实例里
config.HANSHUANG_DB 仍指向真实库——任何测试误写都是直接写生产。
老板的硬约束是「寒霜不能走沙箱只能后台」，这句话在代码层落地为：
沙箱模式下寒霜路径指向一个故意不存在的占位目录，一切操作立即失败。

这里锁死四个语义，任何一条被改松测试都会红：

1. 沙箱模式下，HANSHUANG_DB 不指向真实库、且不存在
2. 沙箱模式下，HANSHUANG_APP 同样被替换
3. 非沙箱时，路径保持 config.json 原值（生产行为零变化）
4. 占位目录所在位置可被 WORKFLOW_SANDBOX_PLACEHOLDER 覆盖
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

PROBE = r"""
import json, os, sys
sys.path.insert(0, %r)
import config

out = {
    "db": str(config.HANSHUANG_DB),
    "app": str(config.HANSHUANG_APP),
    "db_exists": config.HANSHUANG_DB.exists(),
    "sandbox": config._SANDBOX_MODE,
}
real = json.load(open(%r, encoding="utf-8"))["paths"]["hanshuang_db"]
out["points_at_real"] = os.path.normcase(os.path.abspath(out["db"])) == os.path.normcase(os.path.abspath(real))
print("RESULT " + json.dumps(out, ensure_ascii=False))
""" % (str(CONSOLE), str(CONSOLE / "config.json"))


def run_config(env_extra: dict) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("WORKFLOW_SANDBOX", None)
        env.pop("WORKFLOW_SANDBOX_PLACEHOLDER", None)
        env.update(env_extra)
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=str(CONSOLE), env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        raise AssertionError("探针无输出\n" + proc.stdout[-1500:] + proc.stderr[-1500:])
    return json.loads(lines[-1][len("RESULT "):])


class SandboxGateTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cfg = json.loads((CONSOLE / "config.json").read_text(encoding="utf-8"))
        cls.real_db = cfg["paths"]["hanshuang_db"]
        cls.real_app = cfg["paths"]["hanshuang_app"]

    def test_sandbox_mode_hides_real_db(self) -> None:
        item = run_config({"WORKFLOW_SANDBOX": "1"})
        self.assertTrue(item["sandbox"])
        self.assertFalse(
            item["points_at_real"],
            "沙箱模式下寒霜库仍指向真实路径：%s" % item["db"],
        )
        self.assertFalse(
            item["db_exists"],
            "沙箱占位居然存在——占位必须保持不存在，操作才会立刻失败",
        )

    def test_sandbox_mode_replaces_app_path(self) -> None:
        """寒霜应用路径也要被替换，且和库落在同一个占位目录。

        原来的写法是 assertNotIn(parent.lower(), app) —— parent 本来就是
        app 的子串，这条本该命中；它没红只是因为 TEMP 路径里带大写字母、
        lower() 之后和原串大小写对不上。换个全小写路径就会假失败，
        而且它根本没验证「路径被替换」。
        """
        item = run_config({"WORKFLOW_SANDBOX": "1"})
        self.assertEqual(
            os.path.normcase(os.path.abspath(Path(item["app"]).parent)),
            os.path.normcase(os.path.abspath(Path(item["db"]).parent)),
            "寒霜应用和库没落在同一个沙箱占位目录",
        )
        self.assertNotEqual(
            os.path.normcase(os.path.abspath(item["app"])),
            os.path.normcase(os.path.abspath(self.real_app)),
            "沙箱模式下寒霜应用仍指向真实路径：%s" % item["app"],
        )

    def test_no_sandbox_keeps_real_paths(self) -> None:
        item = run_config({})
        self.assertFalse(item["sandbox"])
        self.assertTrue(
            item["points_at_real"],
            "非沙箱时寒霜库路径被意外改掉了，生产行为必须零变化",
        )

    def test_placeholder_is_configurable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            item = run_config({
                "WORKFLOW_SANDBOX": "1",
                "WORKFLOW_SANDBOX_PLACEHOLDER": tmp,
            })
            self.assertTrue(item["db"].startswith(tmp), item["db"])

    def test_truthy_variants_enable_sandbox(self) -> None:
        for value in ("1", "true", "yes", "on"):
            item = run_config({"WORKFLOW_SANDBOX": value})
            self.assertTrue(item["sandbox"], value)

    def test_off_variants_disable_sandbox(self) -> None:
        for value in ("0", "false", "", "no", "off"):
            item = run_config({"WORKFLOW_SANDBOX": value})
            self.assertFalse(item["sandbox"], repr(value))


class SandboxWriteRefusalTest(unittest.TestCase):
    """沙箱模式下，寒霜写操作（apply）必须被语义拒绝。

    为什么必须有这条：物理闸门（占位目录不存在）会被 hanshuang_import
    自己的 7 处 mkdir 打开——跑一次写日志占位目录就存在了，之后
    sqlite3.connect 能正常建库。所以沙箱 apply 必须在**入口处**拒绝，
    不能指望路径失败。

    验证方式：这组测试做过变异检测（9d273fb 的工具）——故意删掉
    `if apply and _SANDBOX_MODE` 那两行，这组必须变红。
    """

    PROBE = r"""
import json, os, sys
sys.path.insert(0, %r)
os.environ["WORKFLOW_SANDBOX"] = "1"
# 占位目录故意 mkdir——证明即使物理闸门被打开，语义拒绝仍然生效
sandbox_dir = os.path.join(os.environ["TEMP"], "workflow_sandbox_disabled")
os.makedirs(sandbox_dir, exist_ok=True)
import hanshuang_import as hi
r1 = hi.import_storyboards("run-x", apply=True)
r2 = hi.import_assets("run-x", apply=True)
print("RESULT " + json.dumps({
    "sb_ok": r1.get("ok"),
    "sb_refused": r1.get("sandbox_refused"),
    "sa_ok": r2.get("ok"),
    "sa_refused": r2.get("sandbox_refused"),
}, ensure_ascii=False))
""" % str(CONSOLE)

    def test_apply_refused_in_sandbox(self) -> None:
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["WORKFLOW_SANDBOX"] = "1"
            env["WORKFLOW_SANDBOX_PLACEHOLDER"] = tmp
            proc = subprocess.run(
                [sys.executable, "-c", self.PROBE],
                cwd=str(CONSOLE), env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=90,
            )
        lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
        if not lines:
            self.fail("探针无输出\n" + proc.stdout[-1200:] + proc.stderr[-1200:])
        import json
        item = json.loads(lines[-1][len("RESULT "):])
        self.assertFalse(item["sb_ok"], "沙箱 apply 竟然成功（分镜落库）")
        self.assertTrue(item["sb_refused"], "分镜 apply 不是被语义拒绝的")
        self.assertFalse(item["sa_ok"], "沙箱 apply 竟然成功（资产导入）")
        self.assertTrue(item["sa_refused"], "资产 apply 不是被语义拒绝的")


if __name__ == "__main__":
    unittest.main(verbosity=2)
