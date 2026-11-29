#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""模型清单与默认模型必须对得上。

2026-11-29 清清单时暴露的问题：出分镜的默认模型是硬编码的
`gpt5-6-sol/gpt-5.6-sol`，而这条已经下线（magpie 返回 404）。不会崩——
`model_registry.resolve()` 对未知 id 会退回默认地址，拿到 404 再走
`capabilities.py` 的回退分支——但**每次出分镜都要先白打一次死模型**，
界面上还闪一行「不可用，回退到 …」。

这个用例守的是「默认模型必须在清单里」，不是「模型在线」：在线与否要问
magpie，CI 里没有它。清单里的 id 保证可以解析，剩下的交给启动自检。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import capabilities  # noqa: E402
import config  # noqa: E402
import model_registry  # noqa: E402

# 2026-11-29 实测返回 4xx 的模型，别再放回清单当默认值
DEAD_MODELS = {
    "deepseek-web/deepseek-chat",        # 400 INVALID_TOKEN（会话令牌过期）
    "deepseek-web/deepseek-reasoner",    # 400 同上
    "group/gpt5.6-sol",                  # 404 magpie 不认识（GPT API 已撤）
    "gpt5-6-sol/gpt-5.6-sol",            # 404 Magpie 里已关闭
}


class ModelRegistryDefaultsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ids = {row["id"] for row in model_registry.public_records()}

    def test_registry_is_not_empty(self) -> None:
        self.assertTrue(self.ids, "模型清单读不到任何条目")

    def test_dead_models_are_not_listed(self) -> None:
        left = DEAD_MODELS & self.ids
        self.assertFalse(left, f"清单里还留着已下线的模型：{sorted(left)}")

    def test_every_default_points_to_a_listed_model(self) -> None:
        """默认模型 / 工序默认模型 / 出分镜默认模型，都必须能在清单里找到。

        找不到时 resolve() 静默退回 magpie 默认地址，请求会 404，
        表现为「每次出分镜都先失败一次再回退」——不报错，但白烧一轮。
        """
        for label, model_id in (
            ("聊天默认模型", config.DEFAULT_MODEL),
            ("工序默认模型", capabilities.MODEL_TASK_DEFAULT_MODEL),
            ("出分镜默认模型", capabilities.MODEL_STORYBOARD_DEFAULT),
        ):
            self.assertIn(
                model_id,
                self.ids,
                f"{label} {model_id} 不在模型清单里，调用会先拿一次 404 再回退",
            )


if __name__ == "__main__":
    unittest.main()
