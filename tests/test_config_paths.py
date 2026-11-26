#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""配置路径隔离测试。

背景：config.json 里曾经把「仓库自己的路径」（日志、线程、项目清单、safe_write）
写成了本机绝对路径 D:\\我的文件\\...。后果是任何人把仓库 clone 到别处，
起起来的服务读写的仍是原开发机的生产目录 —— 多人并行开发会互相覆盖。

这里守两件事：
  1. 默认情况下，这些路径必须落在「当前这份仓库」里；
  2. 设了环境变量时，必须听环境变量的。

运行：

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

REPO_SCOPED = (
    "SAFE_WRITE",
    "WORKFLOWS_FILE",
    "PROJECTS_FILE",
    "THREADS_DIR",
    "LOG_PATH",
    "ACTION_LOG",
    "MODELS_FILE",
)


def resolve_in(console: Path, env: dict[str, str] | None = None) -> dict[str, str]:
    """在一个干净的子进程里导入 config，返回各路径的解析结果。

    用子进程而不是直接 import：config 是模块级单例，环境变量在导入时就读掉了，
    同进程里改 os.environ 测不出真实行为。
    """
    code = (
        "import json, config\n"
        f"keys = {list(REPO_SCOPED)!r}\n"
        "print(json.dumps({k: str(getattr(config, k)) for k in keys}, ensure_ascii=False))\n"
    )
    full_env = dict(os.environ)
    full_env.pop("PYTHONPATH", None)
    for name in REPO_SCOPED:
        full_env.pop(f"WORKFLOW_{name}", None)
    full_env.update(env or {})
    # Windows 子进程默认按 GBK 写 stdout，路径里有中文会解码失败
    full_env["PYTHONIOENCODING"] = "utf-8"
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(console),
        env=full_env,
        capture_output=True,
        timeout=60,
    )
    if out.returncode != 0:
        raise AssertionError(
            "导入 config 失败:\n" + out.stderr.decode("utf-8", "replace")
        )
    import json

    return json.loads(out.stdout.decode("utf-8"))


class RepoScopedPathsTest(unittest.TestCase):
    def test_defaults_live_inside_this_repo(self) -> None:
        """不设环境变量时，仓库自己的路径必须指向当前仓库。"""
        resolved = resolve_in(CONSOLE)
        repo = str(REPO_ROOT.resolve())
        for name, value in resolved.items():
            with self.subTest(path=name):
                self.assertTrue(
                    Path(value).is_relative_to(REPO_ROOT.resolve()),
                    f"{name} 解析到了仓库之外: {value}",
                )
        self.assertTrue(repo)

    def test_no_hardcoded_drive_path_leaks_in(self) -> None:
        """不能出现「仓库在自己家，路径却指向别的盘/别的目录」的情况。"""
        resolved = resolve_in(CONSOLE)
        other_roots = {"D:/我的文件/AI模型工作区/workflow_platform"}
        for name, value in resolved.items():
            with self.subTest(path=name):
                normalised = value.replace("\\", "/")
                for bad in other_roots:
                    self.assertNotIn(
                        bad,
                        normalised,
                        f"{name} 仍指向已废弃的旧目录: {value}",
                    )

    def test_env_override_wins(self) -> None:
        """设了环境变量就必须听环境变量的。"""
        target = REPO_ROOT / "_tmp_path_override_test"
        resolved = resolve_in(
            CONSOLE,
            {
                "WORKFLOW_LOG_FILE": str(target / "x.log"),
                "WORKFLOW_THREADS_DIR": str(target / "threads"),
            },
        )
        self.assertEqual(
            Path(resolved["LOG_PATH"]).resolve(),
            (target / "x.log").resolve(),
        )
        self.assertEqual(
            Path(resolved["THREADS_DIR"]).resolve(),
            (target / "threads").resolve(),
        )

    def test_cloned_copy_does_not_touch_production(self) -> None:
        """把 console 复制到别处后，解析出来的路径必须跟着副本走。

        这是本文件存在的核心理由：多人各 clone 一份并行开发，
        不能读写同一个生产目录。
        """
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp) / "workflow_platform"
            # data/ 里混着运行期状态（账号、会话、设备），不是每个都该跟着仓库走；
            # 这里只保留入库的 models.json，模拟一次干净 clone 的样子。
            shutil.copytree(
                CONSOLE,
                clone / "workflow_console",
                ignore=shutil.ignore_patterns("__pycache__", "data", "_ui_backup_*"),
            )
            (clone / "shared").mkdir(exist_ok=True)
            (clone / "logs").mkdir(exist_ok=True)
            data_dir = clone / "workflow_console" / "data"
            data_dir.mkdir(exist_ok=True)
            shutil.copy2(CONSOLE / "data" / "models.json", data_dir / "models.json")

            resolved = resolve_in(clone / "workflow_console")
            for name, value in resolved.items():
                with self.subTest(path=name):
                    self.assertTrue(
                        Path(value).is_relative_to(clone.resolve()),
                        f"{name} 跑到了副本之外（会污染生产数据）: {value}",
                    )
                    self.assertNotEqual(
                        Path(value).resolve(),
                        (REPO_ROOT / "logs").resolve(),
                        f"{name} 指向了生产日志目录",
                    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
