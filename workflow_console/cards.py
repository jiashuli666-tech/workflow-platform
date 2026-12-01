# -*- coding: utf-8 -*-
"""角色卡 / 三视图提示词规则与体检（零写盘、零额度、不联网）。

规则出处（原文照抄，逐字未改写）：
    workbuddy 漫剧流水线\\02_资产库\\3D漫\\七零，拒绝换亲被疯批糙汉强宠\\01_资产清单
      - 核心5人_人物资产v1.md  §一 先定死三个参数 / §六之二 字数构成实测
      - 角色提示词_结构版.csv  9 列结构（63 条实测：全「角色」、全 16:9）

本模块只做三件事：拼提示词、体检、导出寒霜格式 dict。
不写文件、不读寒霜库、不碰激活文件——落盘位置由执行器决定（Claude 2026-12-01 定）。
"""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

# ---------------------------------------------------------------- 统一三句（原文照抄）

STYLE_ANCHOR = (
    "精品3D动画风格，皮克斯/虚幻引擎3D渲染质感，精致3D建模，电影级CG渲染，"
    "高饱和电影感色调，柔和的全局光照与体积光，卡通化塑造的五官，"
    "CG上色皮肤如动画材质而非真人皮肤，8K超清"
)

LAYOUT_SENTENCE = (
    "整体画面 16:9 单幅角色卡：左侧占三分之一为超大高清面部特写，展露完整五官、"
    "眼神与皮肤质感；右侧占三分之二并列正面、侧面、背面三张全身站姿三视图，"
    "同一人物、同一张脸、同一发型、同一套服装、同一身高比例，全身完整入画、"
    "鞋子与衣摆不被裁切，三人清晰分离、互不重叠遮挡；纯白无缝棚景，干净极简，"
    "无环境、无道具、无投影、无阴影。"
)

CONSISTENCY_CLAUSE = (
    "一致性：三视图与面部特写为同一角色的同一时刻——相同面部骨相与五官比例、"
    "相同发型与发色、相同服装结构与配饰位置、相同身高与头身比、相同姿态语言；"
    "任一图出现换脸、换发、换装、比例漂移即作废。"
)

# 负向词固定块：从 63 条实测提取，高频在前（62/63 条含前八项）
NEGATIVE_BLOCK = [
    "卡通", "二次元", "动漫脸", "塑料皮肤", "过度磨皮", "网红脸",
    "欧美五官", "艳丽高饱和", "真人写实", "浓妆", "文字",
]
NEGATIVE_REQUIRED = NEGATIVE_BLOCK[:9]  # 缺任何一项就算不合格

# ---------------------------------------------------------------- 字数口径（§六之二）

# 人物主体 300–450（年代生活剧档）；版式句 162 + 条款 94 = 256 字固定开销
BODY_BUDGET: tuple[int, int] = (300, 450)
# 总长 250–700，超过 700 会稀释主体（v0.2 §6.4）
TOTAL_BUDGET: tuple[int, int] = (250, 700)
FIXED_OVERHEAD = 256
FACE_CARD_BUDGET: tuple[int, int] = (250, 350)  # 脸卡无版式段与条款段

# 把画风推向真人写实的摄影术语，出现即提示（§一「删除全部摄影术语」）
PHOTO_TERMS = ("85mm", "F1.4", "F2.0", "F1.8", "浅景深", "商业棚拍", "次表面散射", "SSS")

QUOTA: Dict[str, tuple[int, int]] = {"T0": (2, 3), "T1": (1, 1), "T2": (1, 1), "T3": (1, 1)}

CARD_FILENAME_RE = re.compile(r"^(?P<drama>[^_]+)_(?P<code>[A-Za-z]?\d+)_(?P<name>.+)\.png$")

CARD_COLUMNS = [
    "编号", "类型", "名称", "文件名", "画幅",
    "副信息", "提示词", "反向提示词", "提示词_结构版",
]

HANSHUANG_FIELDS = [
    "角色名称", "角色映射", "身份", "外貌描述", "服装描述", "绘图提示词", "反向提示词",
]


# ---------------------------------------------------------------- 基础工具


def strip_ws(text: str) -> str:
    """去掉全部空白后的字符数口径——与 workbuddy 报告一致。"""
    return re.sub(r"\s", "", text or "")


def char_count(text: str) -> int:
    return len(strip_ws(text))


def body_budget() -> tuple[int, int]:
    """环境变量 WORKFLOW_CARD_BODY_BUDGET="300-450" 可覆盖。"""
    raw = (os.environ.get("WORKFLOW_CARD_BODY_BUDGET") or "").strip()
    if raw and re.match(r"^\d+\s*-\s*\d+$", raw):
        low, high = [int(x) for x in raw.split("-")]
        if 0 < low < high:
            return (low, high)
    return BODY_BUDGET


def _issue(code: str, level: str, message: str) -> Dict[str, str]:
    return {"code": code, "level": level, "message": message}


@dataclass
class CardRow:
    """角色提示词结构版的一行。"""

    编号: str = ""
    类型: str = "角色"
    名称: str = ""
    文件名: str = ""
    画幅: str = "16:9"
    副信息: str = ""
    提示词: str = ""
    反向提示词: str = ""
    提示词_结构版: str = ""

    def prompt(self) -> str:
        """投喂口径：只用正文版。

        实测（63 条存量）：`提示词` 列 0/63 带摄影术语、中位 618 字；
        `提示词_结构版` 列 63/63 带「次表面散射」等术语、中位 937 字。
        结构版是拆结构用的分析稿，禁止投喂——所以正文版为空时**不兜底**，
        宁可让体检报 structure_only，也不能把分析稿当正稿发出去。
        """
        return self.提示词

    def structure_prompt(self) -> str:
        """结构分析稿（带画风术语），只用于比对，禁止投喂。"""
        return self.提示词_结构版


# ---------------------------------------------------------------- 拼提示词


def build_prompt(character: Dict[str, Any], *, face_card: bool = False) -> str:
    """按「锚定句 + 版式句 + 主体 + 一致性条款」拼角色卡提示词。

    character 取寒霜人物设定的字段：身份 / 外貌描述 / 服装描述。
    face_card=True 时出的是双胞胎共用脸卡：不带版式段和一致性条款（§六之二 注）。
    """
    ident = (character.get("身份") or "").strip()
    look = (character.get("外貌描述") or "").strip()
    wear = (character.get("服装描述") or "").strip()
    parts = []
    if ident:
        parts.append(f"人物：{ident}")
    if look:
        parts.append(f"外貌：{look}")
    if wear:
        parts.append(f"服装：{wear}")
    body = ("。".join(parts) + "。") if parts else ""

    if face_card:
        return f"{STYLE_ANCHOR}。{body}".rstrip("。") + "。" if body else STYLE_ANCHOR
    return f"{STYLE_ANCHOR}。{LAYOUT_SENTENCE}{body}{CONSISTENCY_CLAUSE}"


def negative_prompt(extra: Sequence[str] = ()) -> str:
    words = list(NEGATIVE_BLOCK)
    for w in extra:
        w = (w or "").strip()
        if w and w not in words:
            words.append(w)
    return "、".join(words)


def body_of(prompt: str) -> str:
    """从整段提示词里剥掉固定三段，得到人物主体（字数体检用）。"""
    text = prompt or ""
    for seg in (STYLE_ANCHOR, LAYOUT_SENTENCE, CONSISTENCY_CLAUSE):
        text = text.replace(seg, "")
    return text


# ---------------------------------------------------------------- 体检


def validate(
    prompt: str,
    *,
    filename: str = "",
    ratio: str = "16:9",
    negative: str = "",
    face_card: bool = False,
) -> List[Dict[str, str]]:
    """体检一段角色卡，返回问题列表（空列表=通过）。只报不改。"""
    issues: List[Dict[str, str]] = []
    text = prompt or ""
    if not strip_ws(text):
        return [_issue("empty", "error", "提示词是空的")]

    if not face_card:
        if "整体画面" not in text or "三视图" not in text:
            issues.append(_issue("missing_layout", "error", "缺版式句：没有「整体画面 16:9 + 三视图」"))
        if "一致性" not in text:
            issues.append(_issue("missing_consistency", "error", "缺一致性条款：三视图易换脸/换装"))

    for term in PHOTO_TERMS:
        if term in text:
            issues.append(_issue("photo_term", "warn", f"出现摄影术语「{term}」，会把画风推向真人写实"))
            break

    body_n = char_count(body_of(text))
    low, high = FACE_CARD_BUDGET if face_card else body_budget()
    if body_n < low or body_n > high:
        issues.append(_issue(
            "body_budget", "info",
            f"人物主体 {body_n} 字，超出 {low}–{high} 字档",
        ))

    total_n = char_count(text)
    t_low, t_high = TOTAL_BUDGET
    if total_n > t_high:
        issues.append(_issue(
            "total_budget", "info",
            f"总长 {total_n} 字，超过 {t_high} 字上限，会稀释主体（固定开销 {FIXED_OVERHEAD} 字）",
        ))
    elif total_n < t_low:
        issues.append(_issue("total_budget", "info", f"总长 {total_n} 字，低于 {t_low} 字下限"))

    if negative:
        missing = [w for w in NEGATIVE_REQUIRED if w not in negative]
        if missing:
            issues.append(_issue(
                "neg_missing", "warn",
                "负向词缺 " + "、".join(missing),
            ))

    if ratio and ratio.strip() != "16:9":
        issues.append(_issue("ratio", "warn", f"画幅是 {ratio}，角色卡标准是 16:9"))

    if filename:
        if not CARD_FILENAME_RE.match(filename):
            issues.append(_issue(
                "filename", "warn",
                f"文件名「{filename}」不符 <剧名>_<编号>_<名称>.png",
            ))

    return issues


def validate_row(row: CardRow, *, face_card: bool = False) -> List[Dict[str, str]]:
    if not strip_ws(row.提示词) and strip_ws(row.提示词_结构版):
        return [_issue(
            "structure_only", "error",
            "这一行只有结构版（带摄影术语的分析稿），没有正文版——结构版禁止投喂",
        )]
    return validate(
        row.prompt(),
        filename=row.文件名,
        ratio=row.画幅,
        negative=row.反向提示词,
        face_card=face_card,
    )


# ---------------------------------------------------------------- 配额（§二 形态登记）


def quota_check(entries: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
    """entries 每项：{角色, 层级 T0–T3, 形态}。超配额只报不拦。"""
    counts: Dict[str, set] = {}
    tier_of: Dict[str, str] = {}
    for e in entries:
        role = (e.get("角色") or "").strip()
        tier = (e.get("层级") or "").strip().upper()
        if not role or not tier:
            continue
        tier_of[role] = tier
        counts.setdefault(role, set()).add((e.get("形态") or "").strip())

    issues: List[Dict[str, str]] = []
    for role, forms in counts.items():
        tier = tier_of.get(role, "")
        band = QUOTA.get(tier)
        if not band:
            continue
        n, (low, high) = len([f for f in forms if f]), band
        if n > high:
            issues.append(_issue(
                "quota_over", "warn",
                f"{role} 是 {tier}，出了 {n} 套形态，超出上限 {high} 套",
            ))
        elif n < low:
            issues.append(_issue(
                "quota_under", "warn",
                f"{role} 是 {tier}，只有 {n} 套形态，少于下限 {low} 套",
            ))
    return issues


# ---------------------------------------------------------------- 读结构版 CSV


def read_cards(path: str, encoding: str = "") -> List[CardRow]:
    """读 workbuddy 的「角色提示词_结构版.csv」（9 列）。先 utf-8-sig 再回退 gbk。"""
    tries = [encoding] if encoding else ["utf-8-sig", "gbk"]
    last_err: Optional[Exception] = None
    for enc in tries:
        try:
            with open(path, encoding=enc, newline="") as fh:
                reader = csv.DictReader(fh)
                rows = []
                for raw in reader:
                    rows.append(CardRow(**{
                        col: (raw.get(col) or "").strip() for col in CARD_COLUMNS
                    }))
            return rows
        except Exception as exc:  # 编码不对就换下一个
            last_err = exc
    raise RuntimeError(f"读不了 {path}：{last_err}")


# ---------------------------------------------------------------- 导出寒霜格式


def export_hanshuang(characters: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """出 `{"人物设定":[...7字段...], "站位设定":[]}`，直接喂 hanshuang_import.import_assets。

    只返回 dict，不落盘（Claude 2026-12-01 定：落盘位置归执行器）。
    已带 绘图提示词 的原样保留；没带的按规则补，补不出（缺外貌/服装）就报错。
    """
    out: List[Dict[str, str]] = []
    problems: List[str] = []
    for idx, ch in enumerate(characters, 1):
        name = (ch.get("角色名称") or "").strip()
        item = {k: (ch.get(k) or "").strip() for k in HANSHUANG_FIELDS}
        item["角色名称"] = name
        if not item["角色映射"]:
            item["角色映射"] = f"@{name}" if name else ""
        if not name:
            problems.append(f"第 {idx} 条缺「角色名称」")
            continue
        if not item["绘图提示词"]:
            if not (item["外貌描述"] or item["服装描述"]):
                problems.append(f"{name} 缺「绘图提示词」，且没有外貌/服装可拼")
                continue
            item["绘图提示词"] = build_prompt(ch)
        if not item["反向提示词"]:
            item["反向提示词"] = negative_prompt()
        out.append(item)

    if problems:
        raise ValueError("；".join(problems))
    return {"人物设定": out, "站位设定": []}


# ---------------------------------------------------------------- 汇总


def analyze(rows: Sequence[CardRow]) -> Dict[str, Any]:
    """一批角色卡的体检汇总，给工序页/执行器出报告用。

    分三级：error（投喂会出错）、warn（有风险）、info（规范偏差提示）。
    """
    by_type: Dict[str, int] = {}
    issue_counts: Dict[str, int] = {}
    levels = {"error": 0, "warn": 0, "info": 0}
    bad: List[Dict[str, Any]] = []

    for row in rows:
        by_type[row.类型] = by_type.get(row.类型, 0) + 1
        issues = validate_row(row)
        if not issues:
            continue
        for it in issues:
            issue_counts[it["code"]] = issue_counts.get(it["code"], 0) + 1
            levels[it["level"]] = levels.get(it["level"], 0) + 1
        bad.append({
            "编号": row.编号,
            "名称": row.名称,
            "issues": issues,
        })

    blocking = [d for d in bad if any(i["level"] == "error" for i in d["issues"])]

    return {
        "total": len(rows),
        "by_type": by_type,
        "clean": len(rows) - len(bad),
        "flagged": len(bad),
        "blocking": len(blocking),
        "levels": levels,
        "issue_counts": issue_counts,
        "details": bad,
    }
