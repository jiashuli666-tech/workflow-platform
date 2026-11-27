"""内心 OS 镜的口径统一（v6.4 时序绑定版）。

两条规则来自实跑踩到的坑：

1. 唇部闭合写法必须统一。质检器 OS_CLOSE 只认「嘴唇自然闭合」，
   模型实际会写「唇部自然闭合」「唇部闭合」，写法一变就被判成缺约束，
   可语义完全一样——这是纯写法问题，应该在后处理收敛，不该报给人。
2. 时序标记不得混标。模型会把 ⑤ 和 ① 一起写（⑤内心独白·①），
   但 ① 以现场发声为前提，OS 没有口型，混标自相矛盾（提示词 §5-A）。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "workflow_console"))

import pipeline


class OsShotNormalizeTest(unittest.TestCase):
    def test_lip_variants_unified(self):
        text = (
            "分镜1\n\n"
            "镜头1，中景，固定+35mm，她站住，唇部自然闭合、无口型变化，"
            "@某 心想（震惊·⑤）{这是哪}\n"
            "镜头2，近景，固定+35mm，她垂眼，唇部闭合，不做说话口型，"
            "@某 心想（冷醒·⑤）{原来如此}\n"
        )
        out = pipeline._normalize_os_shots(text)
        self.assertNotIn("唇部自然闭合", out)
        self.assertNotIn("唇部闭合", out)
        self.assertEqual(out.count("嘴唇自然闭合"), 2)

    def test_mixed_marks_collapsed_to_5(self):
        text = "分镜1\n\n镜头1，中景，固定+35mm，她站住，@某 心想（震惊恍惚·⑤内心独白·①）{这是哪}\n"
        out = pipeline._normalize_os_shots(text)
        self.assertIn("心想（震惊恍惚·⑤内心独白）", out)
        self.assertNotIn("①", out)

    def test_spoken_line_untouched(self):
        """说道镜不该被 OS 规则碰到。"""
        text = "分镜1\n\n镜头1，中景，固定+35mm，她说，@某 某说道（冷硬·②话音刚落即做）{你错了}\n"
        out = pipeline._normalize_os_shots(text)
        self.assertEqual(out, text)

    def test_os_missing_mark_gets_5_not_1(self):
        text = "分镜1\n\n镜头1，中景，固定+35mm，她站住，@某 心想（震惊）{这是哪}\n"
        out = pipeline._ensure_timing_marks(text)
        self.assertIn("心想（震惊·⑤）", out)
        self.assertNotIn("①", out)

    def test_spoken_missing_mark_gets_1_not_5(self):
        text = "分镜1\n\n镜头1，中景，固定+35mm，她说，@某 某说道（冷硬）{你错了}\n"
        out = pipeline._ensure_timing_marks(text)
        self.assertIn("说道（冷硬·①）", out)
        self.assertNotIn("⑤", out)


if __name__ == "__main__":
    unittest.main()
