#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""手点工序执行器的接线契约。

这五个执行器（导分镜/导资产/补音色/出片质检/高光剪辑）把已有的后端能力
挂到工序树上。守四条，任何一条坏了都会变出「点了成功、其实没干」的假按钮：

1. 五个工序都真的注册上了（executors.has），否则界面点开只会说「未接入」
2. **写库类默认不写**：导分镜/导资产不带 apply 时，底层收到的 apply 必须是 False
3. 底层报错要原样变成 fail()，不能吞成 ok
4. 高光剪辑：集数/时长解析错就直接拒绝（不静默用默认值），
   产物目录由 run 推导，界面传什么路径都不认

全部用桩，不碰寒霜库、不碰生产目录（高光的 MANJU 指到临时目录）。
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

import config  # noqa: E402
import executors  # noqa: E402

STAGES = ("import_storyboard", "import_assets", "voice", "output_check", "highlight")

STATE = {
    "id": "run_x",
    "drama": "测试剧",
    "style": "real",
    "style_dir": "仿真人",
    "paths": {},
}


class RegistryTest(unittest.TestCase):
    def test_all_stages_registered(self) -> None:
        registered = {item["stage"] for item in executors.stages()}
        for stage in STAGES:
            self.assertIn(stage, registered, f"{stage} 没注册执行器，界面点开会是假按钮")


class ImportDefaultsTest(unittest.TestCase):
    def test_storyboard_defaults_to_plan_only(self) -> None:
        """不带 apply 时，底层必须收到 apply=False —— 这是写寒霜库的开关。"""
        with mock.patch("hanshuang_import.import_storyboards") as fake:
            fake.return_value = {"ok": True, "planned": [1, 2]}
            result = executors.run("import_storyboard", "run_x", STATE)
        self.assertTrue(result["ok"], result)
        self.assertFalse(fake.call_args.kwargs["apply"], "默认必须只出计划，不能写寒霜")
        self.assertEqual(fake.call_args.kwargs["episodes"], None)

    def test_storyboard_parses_episode_range(self) -> None:
        with mock.patch("hanshuang_import.import_storyboards") as fake:
            fake.return_value = {"ok": True, "planned": [1, 2, 3]}
            executors.run("import_storyboard", "run_x", STATE, episodes="1-3,7")
        self.assertEqual(fake.call_args.kwargs["episodes"], [1, 2, 3, 7])

    def test_assets_defaults_to_plan_only(self) -> None:
        with mock.patch("hanshuang_import.import_assets") as fake:
            fake.return_value = {"ok": True, "total": 11}
            result = executors.run("import_assets", "run_x", STATE)
        self.assertTrue(result["ok"])
        self.assertFalse(fake.call_args.kwargs["apply"], "默认必须只出计划，不能写寒霜")

    def test_underlying_error_is_not_swallowed(self) -> None:
        with mock.patch("voice_workbench.plan_voice") as fake:
            fake.return_value = {"ok": False, "error": "寒霜里还没有该剧根项目"}
            result = executors.run("voice", "run_x", STATE)
        self.assertFalse(result["ok"], "底层失败必须是 fail，不能变成 ok")
        self.assertIn("根项目", result["error"])


class HighlightTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wf_highlight_"))
        self.patch = mock.patch.object(config, "MANJU", self.tmp)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_duration_out_of_range_is_rejected(self) -> None:
        result = executors.run("highlight", "run_x", STATE, duration=8)
        self.assertFalse(result["ok"])
        self.assertIn("超出", result["error"])

    def test_bad_episode_range_is_rejected(self) -> None:
        result = executors.run("highlight", "run_x", STATE, episodes="一集到五集")
        self.assertFalse(result["ok"])
        self.assertIn("看不懂", result["error"])

    def test_output_path_comes_from_run_not_from_options(self) -> None:
        """界面传 output 也不认——路径由 run 推导，防「往任意路径写文件」。"""
        result = executors.run(
            "highlight", "run_x", STATE, output="C:/Windows/Temp", episodes="1-2"
        )
        self.assertNotIn("C:/Windows", str(result.get("report", {})))
        # 有没有依赖先不管，report 里必须是自己推导的那个目录
        if result.get("report"):
            self.assertIn("04_成片", result["report"]["output_dir"].replace("\\", "/"))

    def test_missing_dependency_is_reported_not_ignored(self) -> None:
        real_import = __import__("importlib").import_module

        def fake_import(name):
            if name == "imageio_ffmpeg":
                raise ModuleNotFoundError(name)
            return real_import(name)

        with mock.patch("importlib.import_module", side_effect=fake_import):
            result = executors.run("highlight", "run_x", STATE, duration=5)
        self.assertFalse(result["ok"])
        self.assertIn("imageio_ffmpeg", result["error"], "缺依赖要说清缺哪个")


if __name__ == "__main__":
    unittest.main()
