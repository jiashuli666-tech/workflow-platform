# -*- coding: utf-8 -*-
"""data_export 沙盒用例。

关注三件事：
1. 算不出来的列必须是 None（不能是 0，也不能凭空编）
2. ffmpeg 读不到时长时，下游的合计/平均日产量必须是 None，不能算出「像真的」假数
3. 成片文件多的时候只采样前 N 个，并且**明确标注不完整**

沙盒：pipeline / config / projects 三个模块的路径全部重定向到临时目录，
生产 run.json、projects.json 一个字节不碰。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "workflow_console"))

import data_export  # noqa: E402
import pipeline  # noqa: E402
import projects as projects_mod  # noqa: E402


class DataExportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="data_export_")
        self.tmp = Path(self._tmp.name)
        self.runs = self.tmp / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)
        self.projects_file = self.tmp / "projects.json"
        self.deliver = self.tmp / "deliver"
        self.deliver.mkdir(parents=True)

        self._patches = [
            mock.patch.object(pipeline, "RUNS_ROOT", self.runs),
            mock.patch.object(projects_mod, "PROJECTS_FILE", self.projects_file),
            mock.patch.object(data_export, "_DELIVER_LAYERS", ("成片", "高光成片")),
        ]
        for p in self._patches:
            p.start()

        self.projects_file.write_text(
            json.dumps(
                [
                    {
                        "id": "proj_t1",
                        "name": "测试剧",
                        "paths": {"deliver_dir": str(self.deliver)},
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _write_run(self, run_id="20260101_000000_测试剧", **overrides):
        state = {
            "id": run_id,
            "drama": "测试剧",
            "style": "real",
            "created_at": "2026-01-01T10:00:00+08:00",
            "updated_at": "2026-01-05T18:00:00+08:00",
            "project_id": "proj_t1",
            "paths": {
                "script_dir": str(self.tmp / "script"),
                "asset_dir": str(self.tmp / "asset"),
                "storyboard_dir": str(self.tmp / "storyboard"),
            },
            "stages": {
                "split": {"status": "done", "result": {}},
                "assets": {"status": "done", "result": {"counts": {"total": 11}}},
            },
            "manual_stages": {"asset_gen": {"status": "done"}},
            "storyboard_batch": {"total": 2, "completed": 2, "failed": 0},
            "events": [],
        }
        state.update(overrides)
        run_dir = self.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "run.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )
        return run_id, state

    def test_missing_run_returns_error(self):
        report = data_export.build("不存在的run")
        self.assertFalse(report["ok"])
        self.assertIn("流水线不存在", report["error"])

    def test_cost_columns_without_source_are_none_not_zero(self):
        run_id, _ = self._write_run()
        report = data_export.build(run_id)
        self.assertTrue(report["ok"])
        row = report["cost_rows"][0]
        for key in ("剪辑", "消费金额(元)", "单位成本(元/分)"):
            self.assertIsNone(row[key], f"{key} 系统没有来源，必须是 None 而不是 0")
            self.assertIn(key, report["unavailable"])

    def test_no_videos_means_duration_none(self):
        run_id, _ = self._write_run()
        report = data_export.build(run_id)
        row = report["cost_rows"][0]
        self.assertIsNone(row["时长(分.秒)"])
        self.assertIsNone(row["换算(分钟)"])
        self.assertIsNone(row["平均日产量(分/天)"])
        self.assertIn("时长(分.秒)", report["unavailable"])

    def test_ffmpeg_failure_does_not_produce_fake_average(self):
        """成片文件在，但 ffmpeg 读不出时长 —— 平均日产量必须是 None。

        这里 mock 的是外部依赖（_ffmpeg 找到的可执行文件 + subprocess 的输出），
        不是 duration_seconds 本身。mock 掉被测函数等于没测：把 `return None`
        改成 `return 0.0` 时用例照样绿（变异验证抓到过）。
        """
        (self.deliver / "成片").mkdir()
        video = self.deliver / "成片" / "1.mp4"
        video.write_bytes(b"not a real video")
        run_id, _ = self._write_run()

        fake_exe = self.tmp / "ffmpeg.exe"
        fake_exe.write_bytes(b"stub")
        fake_proc = unittest.mock.Mock()
        fake_proc.stderr = "ffmpeg version stub\nInput #0, mov, ... (no duration line)"
        with mock.patch.object(data_export, "_ffmpeg", return_value=fake_exe), \
                mock.patch.object(data_export.subprocess, "run", return_value=fake_proc):
            self.assertIsNone(
                data_export.duration_seconds(video),
                "没有 Duration 行时必须返回 None，不能是 0",
            )
            report = data_export.build(run_id)

        row = report["cost_rows"][0]
        self.assertIsNone(row["换算(分钟)"])
        self.assertIsNone(row["平均日产量(分/天)"])
        self.assertTrue(any("读不出时长" in w for w in report["warnings"]))

    def test_duration_and_minutes_computed_from_real_seconds(self):
        (self.deliver / "成片").mkdir()
        for name in ("1.mp4", "2.mp4"):
            (self.deliver / "成片" / name).write_bytes(b"x")
        run_id, _ = self._write_run()
        # 每集 600 秒 = 10 分钟，两集合计 20 分钟
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            report = data_export.build(run_id)
        row = report["cost_rows"][0]
        self.assertEqual(row["换算(分钟)"], 20.0)
        self.assertEqual(row["时长(分.秒)"], "20.00")   # 20 分 0 秒，秒位补两位
        self.assertEqual(len(report["episodes"]), 2)

    def test_days_and_daily_output_are_never_guessed(self):
        """天数/制作周期/平均日产量没有数据来源，必须一律 None。

        不能拿 created_at→updated_at 推：updated_at 会被聊天和确认工序刷新，
        推出来的是「机器活跃了几天」，不是剪辑工期。
        """
        (self.deliver / "成片").mkdir()
        (self.deliver / "成片" / "1.mp4").write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            report = data_export.build(run_id)
        row = report["cost_rows"][0]
        self.assertIsNone(row["天数"])
        self.assertIsNone(row["制作周期"])
        self.assertIsNone(row["平均日产量(分/天)"])
        for key in ("天数", "制作周期", "平均日产量(分/天)"):
            self.assertIn(key, report["unavailable"])

    def test_updated_at_does_not_change_any_exported_number(self):
        """在剧里聊一句天（updated_at 变），导出的数字一个都不能变。"""
        (self.deliver / "成片").mkdir()
        (self.deliver / "成片" / "1.mp4").write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            before = data_export.build(run_id)["cost_rows"][0]

        # 模拟「后来有人在剧里说了很多话」，updated_at 被推后
        self._write_run(updated_at="2026-02-20T23:59:00+08:00")
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            after = data_export.build(run_id)["cost_rows"][0]

        self.assertEqual(before, after, "updated_at 变了不应该影响任何导出数字")

    def test_deliver_prefers_chengpian_over_gaoguang(self):
        """同时有「成片」和「高光成片」时只能用「成片」，并集会让时长虚高。"""
        (self.deliver / "成片").mkdir()
        (self.deliver / "高光成片").mkdir()
        for name in ("1.mp4", "2.mp4"):
            (self.deliver / "成片" / name).write_bytes(b"x")
        for name in ("1.mp4", "2.mp4", "3.mp4", "4.mp4"):
            (self.deliver / "高光成片" / name).write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            report = data_export.build(run_id)
        # 只有「成片」那 2 个参与计算，不是 6 个
        self.assertEqual(len(report["episodes"]), 2)
        self.assertEqual(report["cost_rows"][0]["换算(分钟)"], 20.0)

    def test_failed_probe_is_declared_in_sample_note(self):
        """采样里有个别读不出时，合计偏小必须写进 sample_note，不能只进 warnings。"""
        (self.deliver / "成片").mkdir()
        for name in ("1.mp4", "2.mp4", "3.mp4"):
            (self.deliver / "成片" / name).write_bytes(b"x")
        run_id, _ = self._write_run()
        # 第 2 个读不出，其余 600 秒
        seq = iter([600.0, None, 600.0])

        def fake(_video):
            return next(seq)

        with mock.patch.object(data_export, "duration_seconds", side_effect=fake):
            report = data_export.build(run_id)
        note = report["sample_note"]
        self.assertIn("读不出时长", note)
        self.assertIn("偏小", note)
        self.assertIn("实际参与合计 2 个", note)
        # 合计只按 2 个算 = 20 分钟
        self.assertEqual(report["cost_rows"][0]["换算(分钟)"], 20.0)

    def test_warnings_have_no_duplicate_sampling_notice(self):
        """同一条采样告警不能出现两遍（上一版 truncated 分支写重了）。"""
        (self.deliver / "成片").mkdir()
        for i in range(1, 6):
            (self.deliver / "成片" / f"{i}.mp4").write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "MAX_PROBE_VIDEOS", 2), mock.patch.object(
            data_export, "duration_seconds", return_value=300.0
        ):
            report = data_export.build(run_id)
        warns = report["warnings"]
        self.assertEqual(
            len(warns), len(set(warns)), f"warnings 有重复条目：{warns}"
        )
        dup = [w for w in warns if "只量了前" in w]
        self.assertEqual(len(dup), 1, f"采样告警应该只有一条，实际 {len(dup)} 条")

    def test_episode_count_mismatch_is_warned(self):
        """七零那种 77 集、76 个成片，必须明确说缺 1 集。"""
        (self.deliver / "成片").mkdir()
        for name in ("1.mp4", "2.mp4"):
            (self.deliver / "成片" / name).write_bytes(b"x")
        run_id, _ = self._write_run()
        # 造 3 集分集产物，但只有 2 个成片
        script_dir = Path(self.tmp / "script")
        script_dir.mkdir(parents=True, exist_ok=True)
        for i in (1, 2, 3):
            (script_dir / f"测试剧-{i:02d}.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(data_export, "duration_seconds", return_value=600.0):
            report = data_export.build(run_id)
        self.assertTrue(
            any("缺 1 集" in w for w in report["warnings"]),
            f"应告警缺 1 集，实际 warnings={report['warnings']}",
        )

    def test_sample_note_explains_two_duration_columns(self):
        """「时长(分.秒)」和「换算(分钟)」并排容易被当成算错，必须说明。"""
        (self.deliver / "成片").mkdir()
        (self.deliver / "成片" / "1.mp4").write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "duration_seconds", return_value=2811.0):
            report = data_export.build(run_id)
        note = report["sample_note"]
        self.assertIn("分秒格式", note)
        self.assertIn("换算(分钟)", note)

    def test_duration_text_pads_seconds_to_two_digits(self):
        """duration-rule-v1：15 分 30 秒必须写 15.30，不能写 15.3。"""
        self.assertEqual(data_export._fmt_mmss(930.0), "15.30")
        self.assertEqual(data_export._fmt_mmss(1404.0), "23.24")
        self.assertEqual(data_export._fmt_mmss(600.0), "10.00")
        # 四舍五入到 60 秒要进位，不能出现 14.60
        self.assertEqual(data_export._fmt_mmss(899.7), "15.00")

    def test_partial_sampling_is_declared_not_silent(self):
        """成片超过上限时只量前 N 个，且必须显式标注「非全剧合计」。"""
        (self.deliver / "成片").mkdir()
        for i in range(1, 6):
            (self.deliver / "成片" / f"{i}.mp4").write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "MAX_PROBE_VIDEOS", 2), mock.patch.object(
            data_export, "duration_seconds", return_value=300.0
        ):
            report = data_export.build(run_id)
        row = report["cost_rows"][0]
        self.assertEqual(len(report["episodes"]), 2)
        self.assertTrue(any("只量了前 2 个" in w for w in report["warnings"]))
        self.assertIn("非全剧合计", report["sample_note"])
        self.assertIsNone(row["备注"], "备注是人工业务字段，不能被采样说明占用")

    def test_sampling_picks_lowest_episodes_not_lexicographic(self):
        """100.mp4 不能排到 2.mp4 前面——采样必须是真正靠前的集。"""
        (self.deliver / "成片").mkdir()
        for name in ("100.mp4", "2.mp4", "11.mp4", "9.mp4"):
            (self.deliver / "成片" / name).write_bytes(b"x")
        run_id, _ = self._write_run()
        with mock.patch.object(data_export, "MAX_PROBE_VIDEOS", 2), mock.patch.object(
            data_export, "duration_seconds", return_value=60.0
        ):
            report = data_export.build(run_id)
        picked = [row["集号"] for row in report["episodes"]]
        self.assertEqual(picked, [2, 9], f"应按集号取最小的两集，实际取到 {picked}")

    def test_stages_union_manual_wins(self):
        run_id, _ = self._write_run()
        report = data_export.build(run_id)
        by_key = {row["key"]: row for row in report["stages"]}
        self.assertIn("asset_gen", by_key)
        self.assertEqual(by_key["asset_gen"]["source"], "manual")
        self.assertEqual(by_key["asset_gen"]["status"], "done")

    def test_csv_none_becomes_empty_cell(self):
        run_id, _ = self._write_run()
        text = data_export.to_csv(data_export.build(run_id))
        self.assertTrue(text.startswith("\ufeff"))
        header = text.lstrip("\ufeff").splitlines()[0]
        self.assertEqual(header.split(","), data_export.COLUMNS)
        # 消费金额是 None -> 空单元格，不能渲染成 0
        line = text.lstrip("\ufeff").splitlines()[1]
        cells = line.split(",")
        self.assertEqual(cells[8], "")

    def test_no_write_to_disk(self):
        """模块只读：跑一次 build + to_csv，临时目录里不能多出任何文件。"""
        run_id, _ = self._write_run()
        before = {p for p in self.tmp.rglob("*")}
        report = data_export.build(run_id)
        data_export.to_csv(report)
        after = {p for p in self.tmp.rglob("*")}
        self.assertEqual(before, after, "data_export 不许往盘上写任何东西")


if __name__ == "__main__":
    unittest.main()
