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
- 月份：run 的 created_at 前 7 位（**建剧月**，不等于剪辑发生月，人工可改）
- 剧名 / 集数区间：run state 的 drama + 分集产物的集号
- 时长(分.秒) / 换算(分钟)：成片 mp4 用 ffmpeg 读真实时长（读不到就是 None）

不能算的（一律 None + ``unavailable`` 写原因）
--------------------------------------------
- 剪辑（剪辑师是谁）、消费金额、单位成本：系统没有这些数据
- 天数 / 制作周期：run state 没有工时字段。**不能用 created_at→updated_at 推**——
  updated_at 会在每次聊天、每次确认工序时被刷新，推出来是「机器活跃了几天」，
  谁在剧里说一句话天数就变大，平均日产量跟着变小
- 平均日产量：依赖天数，所以同样算不出来

时长文本口径
------------
``时长(分.秒)`` 按 ``duration-rule-v1``：**秒必须两位数**（15 分 30 秒写 ``15.30``）。
原表里 ``15.3`` 就是 15 分 30 秒，按十进制读会算错钱。见
``docs/数据导出字段口径.md``（豆包拿台账自带「换算(分钟)」逐条核过 50/50）。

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
    """时长(分.秒)：台账口径 duration-rule-v1 —— **秒必须是两位数**。

    原表里 `15.3` 的意思是 15 分 30 秒、`23.4` 是 23 分 40 秒（一位数秒补 0）。
    豆包拿台账自带的「换算(分钟)」逐条核对过 50 条带点号的记录：
    一位数秒补 0 是 50/50 全对，按十进制读只有 3/50。所以这里必须补零，
    写成 `15.30`；写成 `15.3` 会被人按 15.3 分钟读，成本整体偏。
    """
    minutes = int(seconds // 60)
    whole = int(round(seconds - minutes * 60))
    if whole >= 60:          # 四舍五入进位，别出现 14.60
        minutes += 1
        whole = 0
    return f"{minutes}.{whole:02d}"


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
    used_layer = ""
    # 按优先级取第一个有内容的层，不能并集：
    # 一部剧同时有「成片」和「高光成片」时，并集会把高光片段再算一遍，总时长直接虚高。
    for layer in _DELIVER_LAYERS:
        bucket = root / layer
        if bucket.is_dir():
            found = sorted(bucket.glob("*.mp4"))
            if found:
                files = found
                used_layer = layer
                break
    if not files:
        files = sorted(root.glob("*.mp4"))
        if files:
            used_layer = "根目录"
    if not files:
        # 兼容 04_成片/<风格>/<剧名>/ 这种带风格层的新结构
        for layer in _DELIVER_LAYERS:
            found = sorted(p for p in root.rglob("*.mp4") if p.parent.name == layer)
            if found:
                files = found
                used_layer = layer
                break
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


def _month_of(state: dict) -> tuple[str | None, str]:
    """建剧月份。

    只能取 created_at 的前 7 位，而且它是「建剧月」不是「剪辑发生月」——
    台账里这一列本该人工填，工作台只能给个默认值，并说明它可能不对。
    """
    created = str(state.get("created_at") or "")
    if len(created) < 7:
        return None, "run 缺少 created_at，无法推断建剧月份"
    return created[:7], "月份取的是建剧月（created_at），不等于剪辑发生月，人工可改"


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
    failed_probe: list[str] = []
    for video in probe_list:
        secs = duration_seconds(video)
        if secs is None:
            failed_probe.append(video.name)
            warns.append(f"读不出时长：{video.name}")
            continue
        durations.append((_episode_number(video), video, secs))
    if failed_probe:
        warns.append(
            f"本批 {len(probe_list)} 个成片里有 {len(failed_probe)} 个读不出时长；"
            "「时长/换算」只按读出来的那部分算，比实际偏小"
        )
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

    # 集数和成片数对不上时要说出来，否则做账的人会以为缺的那集只是没量到。
    if episodes and videos and len(videos) != len(episodes):
        warns.append(
            f"分集 {len(episodes)} 集、成片只有 {len(videos)} 个，"
            f"缺 {len(episodes) - len(videos)} 集"
        )

    total_seconds = round(sum(d for _, _, d in durations), 2) if durations else None
    total_minutes = round(total_seconds / 60, 2) if total_seconds else None

    # 月份只给建剧月的默认值，天数和制作周期一律留空：
    # updated_at 会在每次聊天/确认工序时刷新，拿它减 created_at 得到的是
    # 「这台机器在这部剧上活跃了几天」，不是剪辑工期——谁在剧里说一句话，
    # 天数就变大、平均日产量就变小。这种数看着合理但是假的，宁可不给。
    month, month_note = _month_of(state)
    if month is None:
        unavailable["月份"] = month_note
    else:
        warns.append(month_note)
    unavailable["天数"] = "剪辑工期是人工记录的账，run state 里没有工时字段（updated_at 会被聊天刷新，不能用）"
    unavailable["制作周期"] = "同上，只能人工填"

    # 「平均日产量」= 合计分钟 ÷ 天数；天数没有来源，所以它永远算不出来。
    # 不再用「换算分钟」单独推一个看着合理的数。
    daily_output = None
    unavailable["平均日产量(分/天)"] = "需要剪辑天数，天数无来源（只能人工填）"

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
        "制作周期": None,
        "剧名": drama,
        "集数区间": episode_span or None,
        "剪辑": None,
        "时长(分.秒)": _fmt_mmss(total_seconds) if total_seconds else None,
        "换算(分钟)": total_minutes,
        "消费金额(元)": None,
        "单位成本(元/分)": None,
        "天数": None,
        "平均日产量(分/天)": None,
        "备注": None,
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
        "sample_note": "；".join(
            note for note in (
                (
                    f"时长按前 {len(probe_list)}/{len(videos)} 个成片采样，非全剧合计"
                    if truncated else ""
                ),
                (
                    f"本批 {len(failed_probe)}/{len(probe_list)} 个读不出时长，合计偏小"
                    if failed_probe else ""
                ),
                (
                    f"实际参与合计 {len(durations)} 个"
                    if (truncated or failed_probe) else ""
                ),
                # 两列并排容易看成算错：左列是「分.秒」，右列是十进制分钟
                (
                    "「时长(分.秒)」是分秒格式（如 46.51 = 46 分 51 秒），"
                    "「换算(分钟)」才是十进制分钟，做账以换算列为准"
                    if total_seconds else ""
                ),
            ) if note
        ),
        "rule_version": "duration-rule-v1",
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
