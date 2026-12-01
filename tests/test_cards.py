# -*- coding: utf-8 -*-
"""cards.py 的用例。模块零写盘，测试只用临时目录造夹具，不碰生产数据。"""

import csv
import os
import tempfile
import unittest

from workflow_console import cards


REAL_CSV = (
    r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据\漫剧流水线"
    r"\02_资产库\3D漫\七零，拒绝换亲被疯批糙汉强宠\01_资产清单\角色提示词_结构版.csv"
)

CHAR = {
    "角色名称": "沈晚棠_喜服",
    "身份": "女主角、末世穿越者、被换亲的假千金新娘",
    "外貌描述": (
        "女，19 岁，身高 166cm，七头身，窄长鹅蛋脸，下颌线利落不圆润，颧骨平缓微高，"
        "内双细长眼，眼尾微微上挑，眼神清冷，眉形细长眉尾略上扬，鼻梁挺直鼻头小巧，"
        "唇形偏薄唇色淡，冷白皮肤质细腻。气质清醒强硬、锋利克制，安静时像在观察。"
        "黑色中长发中分梳顺，编成两条低垂麻花辫搭在胸前，发梢用红棉布条系住，"
        "发丝顺滑，额前无碎发。无耳饰、无项链、无手表，头不戴盖头。"
    ),
    "服装描述": (
        "七十年代农村婚嫁红棉布对襟立领上衣，布面粗实微起球，前襟一排手工盘扣，"
        "袖口略宽长及手腕，衣身宽松不束腰；同色红棉布长裤，直筒版型，裤脚自然垂落；"
        "黑色圆口布鞋，鞋面布质微旧。整体为同一染缸的正红色，略旧不刺眼，"
        "衣料有折痕与轻微磨白；自然站姿，双手自然下垂，肩背挺直，重心稳，"
        "身形纤细有力量感，头部微抬。"
    ),
}


class BuildPromptTests(unittest.TestCase):
    def test_three_segments_in_order(self):
        p = cards.build_prompt(CHAR)
        i_anchor = p.index(cards.STYLE_ANCHOR)
        i_layout = p.index(cards.LAYOUT_SENTENCE)
        i_body = p.index("人物：")
        i_cons = p.index(cards.CONSISTENCY_CLAUSE)
        self.assertEqual([i_anchor, i_layout, i_body, i_cons], sorted([i_anchor, i_layout, i_body, i_cons]))

    def test_body_carries_identity_look_and_wear(self):
        p = cards.build_prompt(CHAR)
        self.assertIn(CHAR["身份"], p)
        self.assertIn(CHAR["外貌描述"], p)
        self.assertIn(CHAR["服装描述"], p)

    def test_face_card_drops_layout_and_clause(self):
        p = cards.build_prompt(CHAR, face_card=True)
        self.assertNotIn(cards.LAYOUT_SENTENCE, p)
        self.assertNotIn(cards.CONSISTENCY_CLAUSE, p)
        self.assertIn(cards.STYLE_ANCHOR, p)

    def test_empty_character_still_returns_anchor(self):
        self.assertTrue(cards.build_prompt({}).startswith(cards.STYLE_ANCHOR))

    def test_body_of_strips_fixed_segments(self):
        p = cards.build_prompt(CHAR)
        body = cards.body_of(p)
        self.assertNotIn(cards.LAYOUT_SENTENCE, body)
        self.assertNotIn(cards.CONSISTENCY_CLAUSE, body)
        self.assertIn("人物：", body)


class ValidateTests(unittest.TestCase):
    def test_clean_prompt_passes(self):
        p = cards.build_prompt(CHAR)
        issues = cards.validate(p, filename="七零_R01_沈晚棠_喜服.png",
                                negative=cards.negative_prompt())
        self.assertEqual([i for i in issues if i["level"] in ("error", "warn")], [])

    def test_missing_consistency(self):
        p = cards.build_prompt(CHAR).replace(cards.CONSISTENCY_CLAUSE, "")
        codes = [i["code"] for i in cards.validate(p)]
        self.assertIn("missing_consistency", codes)

    def test_missing_layout(self):
        p = cards.build_prompt(CHAR).replace(cards.LAYOUT_SENTENCE, "")
        codes = [i["code"] for i in cards.validate(p)]
        self.assertIn("missing_layout", codes)

    def test_photo_term_hits_warn(self):
        p = cards.build_prompt(CHAR) + "85mm 镜头，F2.0 浅景深。"
        issues = cards.validate(p)
        self.assertTrue(any(i["code"] == "photo_term" for i in issues))

    def test_body_budget_low(self):
        p = cards.build_prompt({"身份": "配角", "外貌描述": "黑发", "服装描述": "布衣"})
        issues = cards.validate(p)
        self.assertTrue(any(i["code"] == "body_budget" for i in issues))

    def test_body_budget_high(self):
        long_look = "冷白皮，眉形细长，" + "五官描述" * 120
        p = cards.build_prompt({"身份": "主角", "外貌描述": long_look, "服装描述": "红衣"})
        issues = cards.validate(p)
        self.assertTrue(any(i["code"] == "body_budget" for i in issues))

    def test_total_budget_high(self):
        long_look = "五官" * 300
        p = cards.build_prompt({"身份": "主角", "外貌描述": long_look, "服装描述": "红衣"})
        codes = [i["code"] for i in cards.validate(p)]
        self.assertIn("total_budget", codes)

    def test_negative_missing_words(self):
        issues = cards.validate(cards.build_prompt(CHAR), negative="卡通、二次元")
        self.assertTrue(any(i["code"] == "neg_missing" for i in issues))

    def test_bad_filename(self):
        issues = cards.validate(cards.build_prompt(CHAR), filename="沈晚棠.png")
        self.assertTrue(any(i["code"] == "filename" for i in issues))

    def test_ratio_not_16_9(self):
        issues = cards.validate(cards.build_prompt(CHAR), ratio="9:16")
        self.assertTrue(any(i["code"] == "ratio" for i in issues))

    def test_empty_prompt(self):
        self.assertEqual([i["code"] for i in cards.validate("")], ["empty"])

    def test_face_card_skips_layout_requirement(self):
        p = cards.build_prompt(CHAR, face_card=True)
        codes = [i["code"] for i in cards.validate(p, face_card=True)]
        self.assertNotIn("missing_layout", codes)
        self.assertNotIn("missing_consistency", codes)


class BudgetOverrideTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("WORKFLOW_CARD_BODY_BUDGET", None)

    def test_env_override(self):
        os.environ["WORKFLOW_CARD_BODY_BUDGET"] = "100-200"
        self.assertEqual(cards.body_budget(), (100, 200))

    def test_env_garbage_falls_back(self):
        os.environ["WORKFLOW_CARD_BODY_BUDGET"] = "abc"
        self.assertEqual(cards.body_budget(), cards.BODY_BUDGET)


class QuotaTests(unittest.TestCase):
    def test_over_quota(self):
        entries = [
            {"角色": "萧恒", "层级": "T1", "形态": "a"},
            {"角色": "萧恒", "层级": "T1", "形态": "b"},
        ]
        issues = cards.quota_check(entries)
        self.assertTrue(any(i["code"] == "quota_over" for i in issues))

    def test_t0_within_quota(self):
        entries = [
            {"角色": "沈晚棠", "层级": "T0", "形态": "喜服"},
            {"角色": "沈晚棠", "层级": "T0", "形态": "日常"},
        ]
        self.assertEqual(cards.quota_check(entries), [])

    def test_unknown_tier_ignored(self):
        self.assertEqual(cards.quota_check([{"角色": "路人", "层级": "T9", "形态": "a"}]), [])


class ReadCardsTests(unittest.TestCase):
    def test_structure_only_row_is_blocked(self):
        """正文版为空、只有结构版时必须拦住——不许把分析稿当正稿投喂。"""
        row = cards.CardRow(
            编号="R01", 名称="沈晚棠_喜服", 画幅="16:9",
            提示词="",
            提示词_结构版="次表面散射，85mm 镜头。" + cards.LAYOUT_SENTENCE,
            反向提示词=cards.negative_prompt(),
        )
        self.assertEqual(row.prompt(), "")  # 不兜底
        codes = [i["code"] for i in cards.validate_row(row)]
        self.assertIn("structure_only", codes)

    def _write(self, encoding, rows):
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        with open(path, "w", encoding=encoding, newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cards.CARD_COLUMNS)
            w.writeheader()
            w.writerows(rows)
        self.addCleanup(os.remove, path)
        return path

    def test_reads_utf8_sig(self):
        path = self._write("utf-8-sig", [{**{c: "" for c in cards.CARD_COLUMNS},
                                          "编号": "R01", "名称": "沈晚棠", "类型": "角色",
                                          "画幅": "16:9"}])
        rows = cards.read_cards(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].名称, "沈晚棠")

    def test_reads_gbk(self):
        path = self._write("gbk", [{**{c: "" for c in cards.CARD_COLUMNS},
                                     "编号": "R02", "名称": "萧恒", "类型": "角色",
                                     "画幅": "16:9"}])
        rows = cards.read_cards(path)
        self.assertEqual(rows[0].名称, "萧恒")


class ExportTests(unittest.TestCase):
    def test_fills_prompt_and_negative(self):
        out = cards.export_hanshuang([CHAR])
        item = out["人物设定"][0]
        self.assertEqual(set(item), set(cards.HANSHUANG_FIELDS))
        self.assertIn(cards.LAYOUT_SENTENCE, item["绘图提示词"])
        self.assertEqual(item["角色映射"], "@沈晚棠_喜服")
        self.assertTrue(all(w in item["反向提示词"] for w in cards.NEGATIVE_REQUIRED))
        self.assertEqual(out["站位设定"], [])

    def test_keeps_existing_prompt(self):
        ch = dict(CHAR, 绘图提示词="自定义提示词")
        self.assertEqual(cards.export_hanshuang([ch])["人物设定"][0]["绘图提示词"], "自定义提示词")

    def test_missing_name_raises(self):
        with self.assertRaises(ValueError):
            cards.export_hanshuang([{"外貌描述": "黑发"}])

    def test_no_material_raises(self):
        with self.assertRaises(ValueError):
            cards.export_hanshuang([{"角色名称": "路人甲"}])


@unittest.skipUnless(os.path.exists(REAL_CSV), "workbuddy 结构版 CSV 不在本机")
class RealCsvRegressionTests(unittest.TestCase):
    def test_real_rows_parse_and_check(self):
        rows = cards.read_cards(REAL_CSV)
        self.assertEqual(len(rows), 63)
        self.assertEqual({r.类型 for r in rows}, {"角色"})
        self.assertEqual({r.画幅 for r in rows}, {"16:9"})
        report = cards.analyze(rows)
        self.assertEqual(report["total"], 63)
        self.assertEqual(report["clean"] + report["flagged"], 63)
        # 分级要出得来：投喂级错误(error) 与规范偏差提示(info) 分开统计
        self.assertEqual(set(report["levels"]), {"error", "warn", "info"})
        # 正文版（投喂用）63 条全无摄影术语 —— 这是选它当默认的依据
        self.assertEqual(report["issue_counts"].get("photo_term"), None)
        # 结构版（分析稿）63 条全带「次表面散射」这类术语 —— 证明它不能直接投喂
        struct_hits = sum(
            1 for r in rows if any(t in r.structure_prompt() for t in cards.PHOTO_TERMS)
        )
        self.assertEqual(struct_hits, 63)


if __name__ == "__main__":
    unittest.main()
