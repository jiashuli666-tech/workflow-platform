#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""subtitle_tools 的判据与解析用例。

覆盖三件事：
1. judge() 的阈值判据（纯函数，不依赖 ffmpeg）
2. 台账 JSON / 对账 CSV 的解析（用的是临时文件，不碰生产数据）
3. ffmpeg 真在时，用合成视频跑一次端到端（白条 = 有字幕，纯黑 = 无字幕）

第 3 条故意不 mock：这个模块的价值就在于「真的从画面里数白像素」，
只测 judge() 证明不了 ffmpeg 调用是对的。

运行：
    py -3.12 -m unittest tests.test_subtitle_tools -v
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow_console"))

import subtitle_tools as st  # noqa: E402


class JudgeTests(unittest.TestCase):
    def test_no_subtitle(self):
        r = st.judge([0] * 100)
        self.assertTrue(r["ok"])
        self.assertFalse(r["has_subtitle"])
        self.assertEqual(r["hits"], 0)

    def test_full_subtitle(self):
        r = st.judge([st.WHITE_TH + 1] * 100)
        self.assertTrue(r["has_subtitle"])
        self.assertEqual(r["hits"], 100)

    def test_threshold_border(self):
        # 20 帧里 2 帧命中 = 10%，正好到 HIT_RATIO，判有
        vals = [st.WHITE_TH + 1] * 2 + [0] * 18
        r = st.judge(vals)
        self.assertTrue(r["has_subtitle"])
        # 1 帧命中 = 5%，也不足 max(2, ...) 的硬下限，判无
        r2 = st.judge([st.WHITE_TH + 1] + [0] * 19)
        self.assertFalse(r2["has_subtitle"])

    def test_empty(self):
        r = st.judge([])
        self.assertFalse(r["ok"])
        self.assertIsNone(r["has_subtitle"])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_ledger(self):
        path = self.dir / "ledger.json"
        path.write_text(json.dumps({
            "items": {
                "1": {"status": "pulled"},
                "2": {"status": "submitted"},
                "3": {"status": "failed"},
                "bad": {"status": "pulled"},
            }
        }, ensure_ascii=False), encoding="utf-8")
        got = st.read_ledger(str(path))
        self.assertEqual(got[1], "pulled")
        self.assertEqual(got[2], "submitted")
        self.assertEqual(got[3], "failed")
        self.assertNotIn("bad", got)

    def test_ledger_missing(self):
        self.assertEqual(st.read_ledger(str(self.dir / "nope.json")), {})

    def test_read_reconcile_csv(self):
        path = self.dir / "rc.csv"
        path.write_text(
            "集,idx,分镜,源task_id,去字幕task_id,提交时间,状态,原片MB,去字幕MB,是否真的抹了字\n"
            "21,1,1,a,b,2026-11-19 16:42:37,pulled,2.98,8.69,是\n"
            "21,2,2,a,b,2026-11-19 16:42:39,failed,2.91,0,否\n",
            encoding="utf-8-sig",
        )
        rows = st.read_reconcile_csv(str(path))
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["erased"])
        self.assertEqual(rows[0]["idx"], 1)
        self.assertFalse(rows[1]["erased"])


class EpisodeStatusTests(unittest.TestCase):
    def test_three_states(self):
        episodes = [
            {"idx": 1, "video": "a.mp4", "has_subtitle": True},
            {"idx": 2, "video": "b.mp4", "has_subtitle": True},
            {"idx": 3, "video": "c.mp4", "has_subtitle": False},
            {"idx": 4, "video": "", "has_subtitle": None},
        ]
        ledger = {2: "pulled"}
        data = st.episode_status(episodes, ledger, [])
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["done"], 1)           # idx2
        self.assertEqual(data["pending_removal"], 1)  # idx1
        self.assertEqual(data["no_subtitle"], 1)    # idx3
        self.assertEqual(data["unknown"], 1)        # idx4
        states = {i["idx"]: i["state"] for i in data["items"]}
        self.assertEqual(states[2], "done")
        self.assertEqual(states[1], "pending_removal")

    def test_erased_overrides_detection(self):
        # 视频虽然还检测到字幕，但对账表说已抹掉 → 记 done（以台账为准）
        data = st.episode_status(
            [{"idx": 5, "has_subtitle": True}], {},
            [{"idx": 5, "status": "pulled", "erased": True}])
        self.assertEqual(data["done"], 1)

    def test_summarize_does_not_need_videos(self):
        data = st.summarize({1: "succeeded", 2: "running"}, [])
        self.assertEqual(data["done"], 1)
        self.assertEqual(data["pending_removal"], 1)


@unittest.skipUnless(st.find_ffmpeg(), "本机没有 ffmpeg，跳过端到端")
class FfmpegEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.ff = st.find_ffmpeg()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _make(self, name, drawbox):
        out = self.dir / name
        cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "lavfi", "-i", "color=c=black:s=640x360:d=2"]
        if drawbox:
            # 30% 高度的白条，完整覆盖 70%~80% 那条带
            cmd += ["-vf", "drawbox=x=0:y=252:w=640:h=36:color=white:t=fill"]
        cmd += [str(out)]
        subprocess.run(cmd, check=True)
        return str(out)

    def test_white_band_detected(self):
        video = self._make("with_sub.mp4", True)
        r = st.analyze_video(video)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertTrue(r["has_subtitle"])

    def test_black_frame_clean(self):
        video = self._make("no_sub.mp4", False)
        r = st.analyze_video(video)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertFalse(r["has_subtitle"])


if __name__ == "__main__":
    unittest.main()
