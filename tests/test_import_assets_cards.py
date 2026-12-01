#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""import_assets 执行器接 cards.py 导出的用例。

守三件事：

1. 正文版是唯一投喂口径：导出的「绘图提示词」里不能出现摄影术语，
   也不能出现结构版那段分析稿
2. 阻塞卡（缺版式句 / 缺一致性 / 只有结构版）被跳过，且名字要报出来
3. 落盘位置由 run 推导，默认只出计划不写盘（apply 开关）

全部在临时目录里跑，不碰真实 02_资产库。
运行：
    py -3.12 -m unittest tests.test_import_assets_cards -v
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import cards  # noqa: E402
import executors  # noqa: E402

GOOD_PROMPT = (
    f"{cards.STYLE_ANCHOR}。{cards.LAYOUT_SENTENCE}"
    "人物：女主。外貌：圆脸、杏眼、齐刘海、土气花袄。服装：蓝布棉袄、黑布鞋。"
    f"{cards.CONSISTENCY_CLAUSE}"
)

COLUMNS = ["编号", "类型", "名称", "文件名", "画幅", "副信息", "提示词", "反向提示词", "提示词_结构版"]


def _row(**kwargs) -> dict:
    base = {
        "编号": "1", "类型": "角色", "名称": "女主", "文件名": "测试剧_1_女主.png",
        "画幅": "16:9", "副信息": "",
        "提示词": GOOD_PROMPT,
        "反向提示词": cards.negative_prompt(),
        "提示词_结构版": "85mm F2.0 浅景深，次表面散射皮肤",
    }
    base.update(kwargs)
    return base


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.play = Path(self.tmp.name)
        self.manifest_dir = self.play / "02_资产库" / "3D漫" / "测试剧" / "01_资产清单"
        self.manifest_dir.mkdir(parents=True)
        self.csv = self.manifest_dir / "角色提示词_结构版.csv"

    def tearDown(self):
        self.tmp.cleanup()

    def write_csv(self, rows: list[dict]):
        with open(self.csv, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)

    @property
    def state(self) -> dict:
        return {
            "id": "run_x",
            "drama": "测试剧",
            "style": "3d",
            "style_dir": "3D漫",
            "paths": {
                "asset_dir": str(self.play / "02_资产库" / "3D漫" / "测试剧"),
                "asset_manifest_dir": str(self.manifest_dir),
            },
        }


class BuildManifestTests(Base):
    def test_export_uses_body_prompt_only(self):
        self.write_csv([_row()])
        import executors.import_assets as ia

        manifest, report, blocked = ia.build_manifest(self.csv)
        self.assertEqual(len(manifest["人物设定"]), 1)
        item = manifest["人物设定"][0]
        self.assertEqual(item["角色名称"], "女主")
        # 投喂的是正文版：带版式句，不带结构版的摄影术语
        self.assertIn("三视图", item["绘图提示词"])
        for term in ("85mm", "次表面散射", "浅景深"):
            self.assertNotIn(term, item["绘图提示词"])
        self.assertTrue(item["反向提示词"])
        self.assertEqual(blocked, [])
        self.assertEqual(report["total"], 1)

    def test_structure_only_row_is_blocked_not_exported(self):
        self.write_csv([
            _row(编号="1", 名称="女主"),
            _row(编号="2", 名称="只有结构版", 提示词=""),
        ])
        import executors.import_assets as ia

        manifest, _report, blocked = ia.build_manifest(self.csv)
        self.assertEqual([i["角色名称"] for i in manifest["人物设定"]], ["女主"])
        self.assertEqual([b["名称"] for b in blocked], ["只有结构版"])
        codes = [issue["code"] for b in blocked for issue in b["issues"]]
        self.assertIn("structure_only", codes)

    def test_missing_layout_row_is_blocked(self):
        self.write_csv([
            _row(编号="1", 名称="女主"),
            _row(编号="2", 名称="缺版式", 提示词="人物：反派。外貌：瘦高、鹰钩鼻。"),
        ])
        import executors.import_assets as ia

        manifest, _report, blocked = ia.build_manifest(self.csv)
        self.assertEqual([i["角色名称"] for i in manifest["人物设定"]], ["女主"])
        self.assertEqual([b["名称"] for b in blocked], ["缺版式"])

    def test_all_blocked_raises(self):
        self.write_csv([_row(编号="1", 名称="只有结构版", 提示词="")])
        import executors.import_assets as ia

        with self.assertRaises(ValueError):
            ia.build_manifest(self.csv)


class ExecutorTests(Base):
    def test_dry_run_does_not_write_manifest(self):
        self.write_csv([_row()])
        with mock.patch("hanshuang_import.import_assets") as fake:
            fake.return_value = {"ok": True, "total": 3}
            result = executors.run("import_assets", "run_x", self.state)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["cards"]["written"], "")
        self.assertIn("不落盘", result["cards"]["note"])
        self.assertFalse((self.manifest_dir / "资产清单.json").exists())
        self.assertFalse(fake.call_args.kwargs["apply"])

    def test_apply_writes_manifest_to_run_derived_path(self):
        self.write_csv([_row()])
        with mock.patch("hanshuang_import.import_assets") as fake:
            fake.return_value = {"ok": True, "total": 3}
            result = executors.run("import_assets", "run_x", self.state, apply=True)
        self.assertTrue(result["ok"], result)
        target = self.manifest_dir / "资产清单.json"
        self.assertTrue(target.is_file())
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(data["人物设定"]), 1)
        self.assertEqual(data["站位设定"], [])
        self.assertEqual(result["cards"]["written"], str(target))
        self.assertTrue(fake.call_args.kwargs["apply"])

    def test_interface_path_is_ignored(self):
        """界面传 output/target 之类不生效：路径只从 run 推。"""
        self.write_csv([_row()])
        evil = self.play / "别处"
        with mock.patch("hanshuang_import.import_assets") as fake:
            fake.return_value = {"ok": True, "total": 3}
            result = executors.run(
                "import_assets", "run_x", self.state, apply=True, output=str(evil),
            )
        self.assertTrue(result["ok"], result)
        self.assertFalse(evil.exists())
        self.assertTrue((self.manifest_dir / "资产清单.json").is_file())

    def test_hanshuang_failure_keeps_ok_false_and_reports_cards(self):
        self.write_csv([_row()])
        with mock.patch("hanshuang_import.import_assets") as fake:
            fake.return_value = {"ok": False, "error": "寒霜里还没有该剧根项目"}
            result = executors.run("import_assets", "run_x", self.state, apply=True)
        self.assertFalse(result["ok"])
        self.assertIn("寒霜", result["error"])
        # 角色卡是独立产物，寒霜失败不回滚也不隐瞒
        self.assertTrue((self.manifest_dir / "资产清单.json").is_file())
        self.assertTrue(result["cards"]["written"])


if __name__ == "__main__":
    unittest.main()
