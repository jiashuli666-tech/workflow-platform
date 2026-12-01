# -*- coding: utf-8 -*-
"""「导资产」工序执行器。

两件事：

1. **角色卡导出**（豆包 `cards.py`）：把 `01_资产清单/角色提示词*.csv` 的正文版
   提示词按寒霜「人物设定」7 字段组装，落到 `<资产清单目录>/资产清单.json`。
   `cards.py` 只返回 dict，落盘在这里做——位置从 run 推导，不接受界面传路径。
2. **资产导入**（`hanshuang_import.import_assets()`）：把资产图导入寒霜。

安全口径和导分镜一致：**默认只出计划**，真写盘要显式 apply=True；
跑完不自动完成工序。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import register
from .base import RunContext, fail, write_file_safely

import cards
import hanshuang_import

CARDS_MANIFEST_NAME = "资产清单.json"


def _manifest_dir(ctx: RunContext) -> Path | None:
    """资产清单目录：state.paths.asset_manifest_dir，退一步由 asset_dir 推。"""
    path = ctx.path("asset_manifest_dir")
    if path:
        return path
    asset_dir = ctx.path("asset_dir")
    return asset_dir / "01_资产清单" if asset_dir else None


def find_cards_csv(manifest_dir: Path | None, asset_dir: Path | None = None) -> Path | None:
    """找角色提示词表。实测命名是 `角色提示词_结构版.csv`，也接受别的 `角色提示词*.csv`。"""
    if manifest_dir and manifest_dir.is_dir():
        for item in sorted(manifest_dir.glob("角色提示词*.csv")):
            if item.is_file():
                return item
    if asset_dir and asset_dir.is_dir():
        for item in sorted(asset_dir.rglob("角色提示词*.csv")):
            if item.is_file():
                return item
    return None


def build_manifest(csv_path: Path) -> tuple[dict, dict, list[dict]]:
    """读提示词表 → (寒霜格式 dict, 体检报告, 被拦下的条目)。

    阻塞级（缺版式句/缺一致性/只有结构版）的卡**跳过不导出**：它们投喂出去
    会换脸或被当成正稿。这里不整批中止——63 条里坏 4 条就把 59 条好卡也拦下
    没有意义；但被跳过的名字必须原样返回，由界面报出来。
    一条可用都没有时抛 ValueError。
    """
    rows = cards.read_cards(str(csv_path))
    report = cards.analyze(rows)

    blocking_ids = {
        item.get("编号") or item.get("名称")
        for item in report["details"]
        if any(issue["level"] == "error" for issue in item["issues"])
    }
    blocked = [
        item for item in report["details"]
        if (item.get("编号") or item.get("名称")) in blocking_ids
    ]

    characters = [
        {
            "角色名称": row.名称,
            # 投喂口径只认正文版（cards.CardRow.prompt 已定死，空就是空）
            "绘图提示词": row.prompt(),
            "反向提示词": row.反向提示词,
        }
        for row in rows
        if row.名称 and row.prompt().strip()
        and (row.编号 or row.名称) not in blocking_ids
    ]
    if not characters:
        raise ValueError(
            "提示词表里没有可用的正文版提示词（全空、只有结构版，或全部缺版式句/一致性条款）"
        )
    return cards.export_hanshuang(characters), report, blocked


@register("import_assets", "导资产")
def run(ctx: RunContext) -> dict:
    apply = bool(ctx.options.get("apply"))
    manifest_dir = _manifest_dir(ctx)
    asset_dir = ctx.path("asset_dir")

    card_report: dict | None = None
    card_blocked: list[dict] = []
    card_written = ""
    card_note = ""

    csv_path = find_cards_csv(manifest_dir, asset_dir)
    if not csv_path:
        card_note = "没有找到角色提示词表（角色提示词*.csv），跳过角色卡导出"
    elif not manifest_dir:
        card_note = "流水线状态里没有资产清单目录，跳过角色卡导出"
    else:
        try:
            manifest, card_report, card_blocked = build_manifest(csv_path)
        except Exception as exc:
            return fail(f"角色卡导出失败：{exc}", cards={"source": str(csv_path)})
        target = manifest_dir / CARDS_MANIFEST_NAME
        if apply:
            backup = write_file_safely(
                target,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            card_written = str(target)
            card_note = (
                f"角色卡：{len(manifest['人物设定'])} 条已写入 {CARDS_MANIFEST_NAME}"
                + (f"（原文件已备份 {backup.name}）" if backup else "")
            )
        else:
            card_note = (
                f"角色卡：{len(manifest['人物设定'])} 条，计划写到 {target}"
                "（未勾选「写入」，不落盘）"
            )
        if card_blocked:
            names = "、".join(
                str(item.get("名称") or item.get("编号") or "?")
                for item in card_blocked[:8]
            )
            card_note += (
                f"；{len(card_blocked)} 条被拦下未导出（{names}）"
                "——缺版式句/一致性条款或只有结构版，投喂会换脸"
            )

    result = hanshuang_import.import_assets(ctx.run_id, apply=apply)
    cards_info = {
        "source": str(csv_path) if csv_path else "",
        "written": card_written,
        "note": card_note,
        "report": card_report,
        "blocked": card_blocked,
    }
    if not isinstance(result, dict):
        return fail("导资产没有返回结果", cards=cards_info)
    if not result.get("ok"):
        # 角色卡已经落盘也不回滚：它是独立产物，寒霜那边失败不该把它删掉
        return fail(str(result.get("error") or "导资产失败"), raw=result, cards=cards_info)

    count = result.get("total") or result.get("count")
    mode = "已写入寒霜" if apply else "只出了计划，未写寒霜"
    message = f"导资产：{mode}" + (f"，{count} 项" if count else "")
    return {
        **result,
        "cards": cards_info,
        "message": message + ("；" + card_note if card_note else ""),
    }
