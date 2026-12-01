#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""subtitles_api 的定位与接口用例。

只测「找文件 + 交给 subtitle_tools」这一层，判定逻辑本身在 test_subtitle_tools.py。
全部在临时目录里跑：`WORKFLOW_SUBTITLE_ROOTS` 设了就只认它，不会碰到真实的
漫剧流水线台账，也不会读生产 projects.json。

运行：
    py -3.12 -m unittest tests.test_subtitles_api -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow_console"))

import config  # noqa: E402
import subtitles_api  # noqa: E402

_ORIGINAL_ROOTS_ENV = os.environ.get("WORKFLOW_SUBTITLE_ROOTS")
_ORIGINAL_PROJECTS_FILE = config.PROJECTS_FILE
_ORIGINAL_API_PROJECTS_FILE = subtitles_api.PROJECTS_FILE


def setUpModule():
    """沙盒：根目录钉到临时目录，projects.json 也换成空的临时文件。

    这段必须在任何用例之前执行——第一行就隔离，不许「先写逻辑后补」。
    """
    global _TMP
    _TMP = tempfile.TemporaryDirectory()
    root = Path(_TMP.name) / "漫剧流水线"
    (root / "07_数据表格").mkdir(parents=True)
    (root / "_备份").mkdir(parents=True)
    (root / "04_成片").mkdir(parents=True)

    os.environ["WORKFLOW_SUBTITLE_ROOTS"] = str(root)
    fake_projects = Path(_TMP.name) / "projects.json"
    fake_projects.write_text("[]", encoding="utf-8")
    config.PROJECTS_FILE = str(fake_projects)
    # 使用方模块的变量也要改：只改 config 常量是无效重定向（守卫会拦）
    subtitles_api.PROJECTS_FILE = fake_projects

    # 当场断言：隔离没生效就直接炸，而不是悄悄写到生产
    roots = subtitles_api.data_roots()
    assert roots == [root.resolve()], f"字幕接口根目录没有隔离到临时目录：{roots}"
    assert str(config.PROJECTS_FILE).startswith(_TMP.name), "projects.json 没换到临时目录"
    assert str(subtitles_api.PROJECTS_FILE).startswith(_TMP.name),         "subtitles_api 读的 projects.json 没换到临时目录"


def tearDownModule():
    if _ORIGINAL_ROOTS_ENV is None:
        os.environ.pop("WORKFLOW_SUBTITLE_ROOTS", None)
    else:
        os.environ["WORKFLOW_SUBTITLE_ROOTS"] = _ORIGINAL_ROOTS_ENV
    config.PROJECTS_FILE = _ORIGINAL_PROJECTS_FILE
    subtitles_api.PROJECTS_FILE = _ORIGINAL_API_PROJECTS_FILE
    _TMP.cleanup()


class Base(unittest.TestCase):
    def setUp(self):
        # 每个用例一棵独立的树：否则前一个用例写的台账会被后一个看见，
        # 「什么都没找到」那条就永远绿不了（第一版就是这么假绿的）。
        self.play = Path(tempfile.mkdtemp(dir=_TMP.name, prefix="case_"))
        self.root = self.play / "漫剧流水线"
        for sub in ("07_数据表格", "_备份", "04_成片", "_总控"):
            (self.root / sub).mkdir(parents=True)
        os.environ["WORKFLOW_SUBTITLE_ROOTS"] = str(self.root)
        self.assertEqual(subtitles_api.data_roots(), [self.root.resolve()])
        # 剧名 → 项目号的证据：台账名只有项目号，没有这张对照就无法判断归属
        self.write_project_doc({"被逼下乡，我闪婚糙汉当后妈": 421})

    def write_project_doc(self, mapping: dict[str, int], name="_总控/剧目状态台账.md"):
        lines = ["# 剧目状态台账", ""]
        for drama, number in mapping.items():
            lines += [
                f"### {drama}（在制）",
                "",
                "| 项 | 实况 |",
                "|---|---|",
                f"| 根项目 | **{number}**（420/422 为子段）；`--project` 一律填 {number} |",
                "",
            ]
        path = self.root / name
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def write_ledger(self, name="去字幕_421_任务台账.json", items=None, project_id=421):
        path = self.root / "07_数据表格" / name
        items = items or {"1": {"status": "pulled"}, "2": {"status": "submitted"}}
        path.write_text(
            json.dumps({"project_id": project_id, "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )
        return path

    def write_csv(self, name="421_去字幕_对账_20261119.csv", rows=None):
        path = self.root / "07_数据表格" / name
        rows = rows or [
            "集,idx,分镜,源task_id,去字幕task_id,提交时间,状态,原片MB,去字幕MB,是否真的抹了字",
            "第1集,1,st1,t1,r1,2026-11-19,succeeded,10,9,是",
            "第3集,3,st3,t3,r3,2026-11-19,submitted,10,10,否",
        ]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8-sig")
        return path


class SummaryTests(Base):
    def test_summary_reads_ledger_and_csv(self):
        self.write_ledger()
        self.write_csv()
        data = subtitles_api.summary("被逼下乡")
        self.assertTrue(data["ok"], data)
        # 台账 2 条 + 对账 2 条 → 1、2、3 三集
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["done"], 1)       # idx1 对账「是」
        self.assertEqual(data["sources"]["ledger_rows"], 2)
        self.assertEqual(data["sources"]["csv_rows"], 2)
        self.assertIn("421", data["sources"]["ledger"])

    def test_summary_without_files_reports_where_it_looked(self):
        # 只有空目录，什么都没写
        data = subtitles_api.summary("不存在的剧")
        self.assertFalse(data["ok"])
        self.assertIn("没找到这部剧的去字幕台账", data["error"])
        self.assertIn(str(self.root), data["error"])

    def test_unknown_drama_never_falls_back_to_other_dramas_ledger(self):
        """API 2026-12-01 实测出来的假成功：任何剧名都返回 481 条。

        这里复现同一形状：树里有 421 的台账，但请求的剧名不是这部剧。
        以前会回退到「全盘唯一那份」并 ok:true，现在必须失败。
        """
        self.write_ledger()
        self.write_csv()
        data = subtitles_api.summary("退婚还想让本小姐当妾_第一季")
        self.assertFalse(data["ok"], data)
        self.assertEqual(data.get("total"), None)
        self.assertIn("没找到这部剧的去字幕台账", data["error"])
        # 候选要列出来，方便人工确认到底是谁的
        self.assertTrue(data["candidates"]["ledger"])

    def test_empty_project_is_rejected(self):
        self.write_ledger()
        data = subtitles_api.summary("")
        self.assertFalse(data["ok"])
        self.assertIn("请指定剧名", data["error"])

    def test_summary_only_ledger_still_works(self):
        self.write_ledger()
        data = subtitles_api.summary("被逼下乡")
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["sources"]["csv"], "")

    def test_explicit_ledger_outside_roots_is_refused(self):
        outside = Path(_TMP.name) / "别处" / "去字幕_9_任务台账.json"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text('{"items":{}}', encoding="utf-8")
        data = subtitles_api.summary("被逼下乡", ledger_path=str(outside))
        self.assertFalse(data["ok"])
        self.assertIn("不在允许的目录里", data["error"])

    def test_candidates_listed_when_multiple(self):
        self.write_ledger("去字幕_421_任务台账.json")
        self.write_ledger("去字幕_520_任务台账.json")
        data = subtitles_api.summary("被逼下乡")
        self.assertTrue(data["ok"], data)
        self.assertEqual(len(data["candidates"]["ledger"]), 2)


class CheckTests(Base):
    def test_bad_idx(self):
        data = subtitles_api.check("被逼下乡", 0)
        self.assertFalse(data["ok"])
        self.assertIn("集号", data["error"])

    def test_video_not_found_names_the_convention(self):
        data = subtitles_api.check("没有这部剧", 7)
        self.assertFalse(data["ok"])
        self.assertIn("<集号>.mp4", data["error"])

    def test_find_video_by_episode_number(self):
        drama = "退婚还想让本小姐当妾_第一季"
        base = self.root / "04_成片" / drama / "成片"
        base.mkdir(parents=True, exist_ok=True)
        video = base / "12.mp4"
        video.write_bytes(b"\x00" * 16)
        found = subtitles_api.find_video(drama, 12)
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "12.mp4")

    def test_explicit_video_outside_roots_refused(self):
        outside = Path(_TMP.name) / "别处.mp4"
        outside.write_bytes(b"\x00")
        data = subtitles_api.check("被逼下乡", 1, video_path=str(outside))
        self.assertFalse(data["ok"])
        self.assertIn("不在允许的目录里", data["error"])

    def test_check_states_video_missing_clearly(self):
        outside_missing = self.root / "04_成片" / "被逼下乡" / "成片" / "99.mp4"
        data = subtitles_api.check("被逼下乡", 99, video_path=str(outside_missing))
        self.assertFalse(data["ok"])
        self.assertIn("视频不存在", data["error"])


class FakeHandler:
    """假 handler：send_json 记账，check_any_access 默认放行。"""

    def __init__(self, allow=True):
        self.calls = []
        self.allow = allow
        self.gated = []

    def send_json(self, payload, status=200):
        self.calls.append((status, payload))

    def check_any_access(self, ident, write=False):
        self.gated.append((ident, write))
        if self.allow:
            return True
        self.send_json({"ok": False, "error": "无权访问该项目"}, 403)
        return False


class MultiRootTests(unittest.TestCase):
    """豆包 2026-12-01 挑出的三条，逐条钉住。"""

    def setUp(self):
        self.play = Path(tempfile.mkdtemp(dir=_TMP.name, prefix="multi_"))
        self.a = self.play / "A"
        self.b = self.play / "B"
        for root in (self.a, self.b):
            for sub in ("07_数据表格", "_备份", "04_成片", "_总控"):
                (root / sub).mkdir(parents=True)
            (root / "_总控" / "剧目状态台账.md").write_text(
                "\n".join([
                    "# 剧目状态台账",
                    "",
                    "### 剧A（在制）",
                    "",
                    "| 项 | 实况 |",
                    "|---|---|",
                    "| 根项目 | **421**（420/422 为子段） |",
                    "",
                ]),
                encoding="utf-8",
            )
        os.environ["WORKFLOW_SUBTITLE_ROOTS"] = os.pathsep.join([str(self.a), str(self.b)])
        self.assertEqual(subtitles_api.data_roots(), [self.a.resolve(), self.b.resolve()])

    def _ledger(self, root: Path, name="去字幕_421_任务台账.json", project_id=421):
        path = root / "_备份" / name
        path.write_text(
            json.dumps({"project_id": project_id, "items": {"1": {"status": "pulled"}}}),
            encoding="utf-8",
        )
        return path

    def _csv(self, root: Path, name="421_去字幕_对账_20261119.csv"):
        path = root / "07_数据表格" / name
        path.write_text(
            "集,idx,分镜,源task_id,去字幕task_id,提交时间,状态,原片MB,去字幕MB,是否真的抹了字\n"
            "第1集,1,st1,t1,r1,2026-11-19,succeeded,10,9,是\n",
            encoding="utf-8-sig",
        )
        return path

    def test_same_root_pair_is_preferred(self):
        """A 只有台账、B 两样都有 → 取 B 那一对，不跨根拼。"""
        self._ledger(self.a)
        ledger_b = self._ledger(self.b)
        csv_b = self._csv(self.b)
        pair = subtitles_api.find_pair("剧A")
        self.assertEqual(pair["ledger"], ledger_b)
        self.assertEqual(pair["csv"], csv_b)
        self.assertFalse(pair["mixed_roots"])
        self.assertEqual(Path(pair["root"]), self.b.resolve())

    def test_cross_root_pair_flags_mixed(self):
        """只有 A 的台账 + B 的对账 → 能用，但必须标 mixed_roots。"""
        self._ledger(self.a)
        self._csv(self.b)
        pair = subtitles_api.find_pair("剧A")
        self.assertTrue(pair["mixed_roots"])
        data = subtitles_api.summary("剧A")
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["sources"]["mixed_roots"])
        # root 报的是台账所在的树，mixed_roots=true 表示对账来自另一棵树
        self.assertEqual(Path(data["sources"]["root"]), self.a.resolve())

    def test_style_layer_delivery_dir_is_found(self):
        """新结构 04_成片/<风格>/<剧名>/成片/12.mp4 也要能搜到。"""
        drama = "退婚还想让本小姐当妾_第一季"
        base = self.a / "04_成片" / "仿真人" / drama / "成片"
        base.mkdir(parents=True)
        (base / "12.mp4").write_bytes(b"\x00" * 8)
        found = subtitles_api.find_video(drama, 12)
        self.assertIsNotNone(found, "风格层那一级的成片没被搜到")
        self.assertEqual(found.name, "12.mp4")

    def test_delivery_roots_are_deduplicated(self):
        """项目卡和根目录指到同一个目录时不能返回两份。"""
        drama = "测试去重剧"
        (self.a / "04_成片" / drama).mkdir(parents=True)
        fake_projects = self.play / "projects.json"
        fake_projects.write_text(json.dumps([{
            "id": "x", "name": drama,
            "paths": {"deliver_dir": str(self.a / "04_成片" / drama)},
        }], ensure_ascii=False), encoding="utf-8")
        old_config, old_api = config.PROJECTS_FILE, subtitles_api.PROJECTS_FILE
        config.PROJECTS_FILE = str(fake_projects)
        subtitles_api.PROJECTS_FILE = fake_projects
        try:
            roots = subtitles_api._deliver_roots(drama)
        finally:
            config.PROJECTS_FILE = old_config
            subtitles_api.PROJECTS_FILE = old_api
        self.assertEqual(len(roots), len({str(p).lower() for p in roots}), f"有重复：{roots}")

    def test_prefers_chengpian_over_stray_file(self):
        """同一集在「寒霜原片」和「成片」各有一份时，取成片那一份。"""
        drama = "测试优先剧"
        for layer in ("寒霜原片", "成片"):
            d = self.a / "04_成片" / drama / layer
            d.mkdir(parents=True)
            (d / "5.mp4").write_bytes(b"\x00")
        found = subtitles_api.find_video(drama, 5)
        self.assertEqual(found.parent.name, "成片")



class RouteTests(Base):
    def test_unknown_subtitles_path_is_404(self):
        handler = FakeHandler()
        handled = subtitles_api.handle_get(handler, urlparse("/api/subtitles/nope"))
        self.assertTrue(handled)
        self.assertEqual(handler.calls[0][0], 404)

    def test_non_subtitles_path_not_handled(self):
        handler = FakeHandler()
        self.assertFalse(subtitles_api.handle_get(handler, urlparse("/api/health")))
        self.assertEqual(handler.calls, [])

    def test_summary_route(self):
        self.write_ledger()
        handler = FakeHandler()
        handled = subtitles_api.handle_get(
            handler, urlparse("/api/subtitles/summary?project=被逼下乡")
        )
        self.assertTrue(handled)
        status, payload = handler.calls[0]
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_subtitle_route_is_gated_by_project(self):
        """字幕台账也要过项目闸：不许靠猜 run_id 读别人的剧。"""
        handler = FakeHandler(allow=False)
        subtitles_api.handle_get(
            handler, urlparse("/api/subtitles/summary?project=别人家的run")
        )
        self.assertEqual(handler.gated, [("别人家的run", False)])
        self.assertEqual(handler.calls[0][0], 403)

    def test_check_route_rejects_non_numeric_idx(self):
        handler = FakeHandler()
        subtitles_api.handle_get(
            handler, urlparse("/api/subtitles/check?project=beibi&idx=abc")
        )
        status, payload = handler.calls[0]
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main()
