#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据表格导出（工作台侧，只读，返回 dict / CSV 文本，不落盘）。

来源与口径
----------
列名照 WorkBuddy 漫剧流水线 ``07_数据表格/剪辑成本台账_增强版_20261118.xlsx``
的「剧本表」实际表头（A2:M2）：

    月份 序号 制作周期 剧名 集数区间 剪辑 时长(分.秒) 换算(分钟)
    消费金额(元) 单位成本(元/分) 天数 平均日产量(分/天) 备注

但那份台账里有一半是**人工填的成本数据**，工作台的 run state 里根本没有：
``剪辑``（剪辑师是谁）、``消费金额``、``单位成本`` 这三列系统无从得知。

本模块的原则：**算不出来就返回 None，并在 ``unavailable`` 里写明原因**。
不拿 0 冒充，也不去别处猜——今天已经出过「字幕卡显示别部剧的 481」
那种假数据，同一类错误不能再犯。

能真实算出来的
--------------
- 月份 / 天数 / 制作周期：从 run 的 created_at 与工序事件时间推
- 剧名 / 集数区间：run state 的 drama + 分集产物的集号
- 时长(分.秒) / 换算(分钟)：成片 mp4 用 ffmpeg 读真实时长（读不到就是 None）
- 平均日产量：换算分钟 ÷ 天数（两个都有值才算）

另外附一份「工序与资产」明细（``stages`` / ``assets`` / ``storyboard``），
这部分是系统本来就有的、真实可核对的数据，比硬套成本台账有用。

边界
----
- 不发网络请求、不写任何文件、不读寒霜库 / 剪映草稿 / 激活文件
- ffmpeg 只当可执行文件调用（查找顺序和 video_qc 一致，可用 WORKFLOW_FFMPEG 覆盖）
- 落盘由调用方（执行器）决定，本模块只返回文本
"""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from pathlib import Path

# 和 video_qc 保持同一套查找顺序，避免「同一个 ffmpeg 两个模块认不同路径」
FFMPEG_CANDIDATES = (
    Path(r"D:\我的文件\寒霜\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
    Path(r"D:\我的文件\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
)

# 台账「剧本表」的原表头，顺序不能改——下游按列位对齐
COLUMNS = [
    "月份",
    "序号",
    "制作周期",
    "剧名",
    "集数区间",
    "剪辑",
    "时长(分.秒)",
    "换算(分钟)",
    "消费金额(元)",
    "单位成本(元/分)",
    "天数",
    "平均日产量(分/天)",
    "备注",
]

# 这三列系统里没有来源，永远返回 None
SYSTEM_UNAVAILABLE = {
    "剪辑": "系统不记录剪辑师；成片由外部剪辑软件产出，工作台只知道文件，不知道是谁剪的",
    "消费金额(元)": "成本是人工填的账，run state 里没有金额字段",
    "单位成本(元/分)": "由消费金额 ÷ 换算分钟得出，金额缺失时无法计算",
}

# 成片可能在两种结构下：存量 04_成片/<剧名>/成片/，新建 04_成片/<风格>/<剧名>/
_DELIVER_LAYERS = ("成片", "高光成片")

# 一部剧可能有几百个成片（七零那部 557 个），逐个调 ffmpeg 要好几分钟。
# 超过上限只量前 N 个，并在 warnings 里明说「合计不完整」——不许静默截断。
MAX_PROBE_VIDEOS = 40


def _ffmpeg() -> Path | None:
    for cand in (os.environ.get("WORKFLOW_FFMPEG", ""),):
        if cand and Path(cand).is_file():
            return Path(cand)
    for path in FFMPEG_CANDIDATES:
        if path.is_file():
            return path
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def duration_seconds(video: Path) -> float | None:
    """读一个视频的真实时长（秒）。读不到返回 None —— 不是 0。

    0 和「读不出来」混在一起，下游算平均日产量时会得出一个看着合理的假数。
    """
    ff = _ffmpeg()
    if not ff or not Path(video).is_file():
        return None
    try:
        out = subprocess.run(
            [str(ff), "-hide_banner", "-i", str(video)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except Exception:
        return None
    match = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", out.stderr or "")
    if not match:
        return None
    return round(
        int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3)), 2
    )


def _episode_number(path: Path) -> int | None:
    match = re.search(r"(\d{1,3})", path.stem)
    return int(match.group(1)) if match else None


def _fmt_mmss(seconds: float) -> str:
    """时长(分.秒)：台账里写的是 `14` / `32.5` 这种「分.秒」，不是 14:30。"""
    minutes = int(seconds // 60)
    rest = seconds - minutes * 60
    return f"{minutes}.{int(round(rest)):02d}" if rest else f"{minutes}"


def _collect_deliver(project: dict) -> tuple[list[Path], str]:
    """在项目卡自己的 deliver_dir 下找成片 mp4。

    返回 (文件列表, 说明)。找不到就返回空列表 + 原因，不跨项目兜底。
    """
    deliver_dir = str((project.get("paths") or {}).get("deliver_dir") or "").strip()
    if not deliver_dir:
        return [], "项目卡没有 deliver_dir"
    root = Path(deliver_dir)
    if not root.is_dir():
        return [], f"成片目录不存在：{root}"
    files: list[Path] = []
    for layer in _DELIVER_LAYERS:
        bucket = root / layer
        if bucket.is_dir():
            files.extend(sorted(bucket.glob("*.mp4")))
    if not files:
        files = sorted(root.glob("*.mp4"))
    if not files:
        # 兼容 04_成片/<风格>/<剧名>/ 这种带风格层的新结构
        files = sorted(p for p in root.rglob("*.mp4") if p.parent.name in _DELIVER_LAYERS)
    # 文件名是 41.mp4 / 100.mp4 这种数字，字符串排序会把 100 排到 2 前面；
    # 「只量前 N 个」采样的必须是真正靠前的集，不是字典序靠前的集。
    files = sorted(files, key=lambda p: (_episode_number(p) is None, _episode_number(p) or 0))
    return files, "" if files else f"{root} 下没找到成片 mp4"


def _stage_rows(state: dict) -> list[dict]:
    """工序状态：stages 与 manual_stages 取并集，同名以 manual 为准（与 dashboard 同口径）。"""
    rows: dict[str, dict] = {}
    for key, val in (state.get("stages") or {}).items():
        rows[key] = {"key": key, "status": (val or {}).get("status") or "pending", "source": "auto"}
    for key, val in (state.get("manual_stages") or {}).items():
        rows[key] = {"key": key, "status": (val or {}).get("status") or "pending", "source": "manual"}
    return [rows[k] for k in sorted(rows)]


def _period_days(state: dict) -> tuple[int | None, str, str]:
    """制作周期：从 created_at 到 updated_at（只按日期算，不编造工时）。"""
    created = str(state.get("created_at") or "")
    updated = str(state.get("updated_at") or "")
    if len(created) < 10 or len(updated) < 10:
        return None, "", ""
    start, end = created[:10], updated[:10]
    try:
        from datetime import date

        d0 = date.fromisoformat(start)
        d1 = date.fromisoformat(end)
    except ValueError:
        return None, start, end
    days = (d1 - d0).days + 1
    span = start if start == end else f"{start}–{end[:5]}（{days}天）"
    return days, span, start


def build(run_id: str) -> dict:
    """给一个 run 生成导出的数据结构（纯读，不落盘）。"""
    import pipeline  # 延迟导入：模块本身可被单测独立加载

    state = pipeline._load(run_id)
    if not state:
        return {"ok": False, "error": f"流水线不存在：{run_id}"}

    drama = str(state.get("drama") or "")
    project = None
    pid = str(state.get("project_id") or "")
    if pid:
        import projects as projects_mod

        for item in projects_mod.load_projects():
            if str(item.get("id")) == pid:
                project = item
                break
    if project is None:
        # 没有 project_id 的历史 run 也能导，只是没有成片目录可量
        project = {"id": "", "name": drama, "paths": {}}

    unavailable = dict(SYSTEM_UNAVAILABLE)
    warns: list[str] = []

    # --- 集数：优先分集产物（正式目录），退而求其次数分镜文件
    episodes = pipeline._episode_numbers(state)
    if not episodes:
        warns.append("没有已确认的分集产物，集数区间留空（不是 0 集）")

    # --- 成片与时长
    videos, deliver_reason = _collect_deliver(project)
    if not videos and deliver_reason:
        warns.append(deliver_reason)
    durations: list[tuple[int | None, Path, float]] = []
    truncated = len(videos) > MAX_PROBE_VIDEOS
    probe_list = videos[:MAX_PROBE_VIDEOS]
    for video in probe_list:
        secs = duration_seconds(video)
        if secs is None:
            warns.append(f"读不出时长：{video.name}")
            continue
        durations.append((_episode_number(video), video, secs))
    if truncated:
        warns.append(
            f"成片共 {len(videos)} 个，本次只量了前 {MAX_PROBE_VIDEOS} 个；"
            "「时长/换算/平均日产量」是按已量的部分算的，不是全剧合计"
        )
    if videos and not durations:
        unavailable["时长(分.秒)"] = "成片都在，但 ffmpeg 读不出时长"
        unavailable["换算(分钟)"] = "同上"
    if not videos:
        unavailable["时长(分.秒)"] = "这部剧还没有成片文件"
        unavailable["换算(分钟)"] = "同上"

    total_seconds = round(sum(d for _, _, d in durations), 2) if durations else None
    total_minutes = round(total_seconds / 60, 2) if total_seconds else None

    days, span, start_date = _period_days(state)
    if days is None:
        unavailable["天数"] = "run 缺少 created_at / updated_at"

    daily_output = (
        round(total_minutes / days, 2) if (total_minutes and days) else None
    )
    if daily_output is None:
        unavailable["平均日产量(分/天)"] = "需要「换算分钟」和「天数」同时有值"

    month = start_date[:7] if start_date else None

    episode_span = ""
    if episodes:
        episode_span = (
            f"{episodes[0]}-{episodes[-1]}"
            if len(episodes) > 1
            else str(episodes[0])
        )

    cost_row = {
        "月份": month,
        "序号": 1,
        "制作周期": span or None,
        "剧名": drama,
        "集数区间": episode_span or None,
        "剪辑": None,
        "时长(分.秒)": _fmt_mmss(total_seconds) if total_seconds else None,
        "换算(分钟)": total_minutes,
        "消费金额(元)": None,
        "单位成本(元/分)": None,
        "天数": days,
        "平均日产量(分/天)": daily_output,
        "备注": (
            f"时长按前 {len(probe_list)}/{len(videos)} 个成片采样，非全剧合计"
            if truncated
            else None
        ),
    }

    # 按集明细（成本台账只有合计，这里给能核对的明细）
    episode_rows = [
        {
            "集号": ep,
            "文件": video.name,
            "时长(分.秒)": _fmt_mmss(secs),
            "换算(分钟)": round(secs / 60, 2),
            "大小(MB)": round(video.stat().st_size / 1024 / 1024, 1),
        }
        for ep, video, secs in sorted(durations, key=lambda r: (r[0] is None, r[0]))
    ]

    stages = _stage_rows(state)
    sb = state.get("storyboard_batch") or {}
    assets_result = ((state.get("stages") or {}).get("assets") or {}).get("result") or {}
    asset_counts = assets_result.get("counts") or {}

    return {
        "ok": True,
        "run_id": run_id,
        "drama": drama,
        "project_id": pid,
        "columns": COLUMNS,
        "cost_rows": [cost_row],
        "episodes": episode_rows,
        "stages": stages,
        "assets": asset_counts,
        "storyboard": {
            "total": sb.get("total"),
            "completed": sb.get("completed"),
            "failed": sb.get("failed"),
        },
        "unavailable": unavailable,
        "warnings": warns,
        "generated_at": _now(),
    }


def _now() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def to_csv(report: dict) -> str:
    """把 cost_rows 渲染成 CSV 文本（UTF-8 BOM，Excel 双击不乱码）。不落盘。"""
    if not report.get("ok"):
        raise ValueError(report.get("error") or "导出数据不可用")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=report.get("columns") or COLUMNS)
    writer.writeheader()
    for row in report.get("cost_rows") or []:
        # None -> 空单元格：Excel 里是「没填」，不是 0
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in writer.fieldnames})
    return "\ufeff" + buf.getvalue()


def to_dict(report: dict) -> dict:
    """给接口用：原样返回，不做任何格式化。"""
    return report
