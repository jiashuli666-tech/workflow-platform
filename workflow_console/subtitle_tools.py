#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""字幕检测 + 台账汇总（工作台侧，只读，不含云端提交）。

来源
----
判定逻辑搬自 WorkBuddy 漫剧流水线的 ``08_素材与工具包/detect_subtitle_v2.py``：
同一部剧的字幕固定压在同一条窄带里，用 ffmpeg 抽出该带、数白像素，命中帧
占比达到阈值就判「有烧录字幕」。参数（BAND_TOP / BAND_H / WID / FPS /
WHITE_TH / HIT_RATIO）全部沿用原脚本的实测标定值，不重新调。

和原脚本的差别
--------------
1. **视频路径由调用方传入**。原脚本通过 ``video_of()`` 读寒霜数据库
   （``hanshuangai.db`` 的 projects / subtitles 表）取路径；工作台不读寒霜库，
   见 AGENTS.md「不读取或改写寒霜数据库、剪映草稿、WorkBuddy 凭据、激活文件」。
2. **不做云端提交**。原 ``hanshuang_subtitle_removal.py`` 提交去字幕任务要读
   ``activation.json`` 的激活码 + ``hanshuangai.db`` 的 device_info 算设备指纹，
   属于同一红线；那一步继续由本机的 ``去字幕_菜单.bat`` 手动跑。
3. 本模块只做三件事：判一集有没有字幕、读已有台账、合并成「哪几集待处理」。

这个模块不发网络请求、不写任何存储，纯函数部分（``judge``）可以脱离 ffmpeg 单测。
"""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

# ---- 判定参数：与原脚本一致，改之前先重做标定 --------------------------------
BAND_TOP = 0.70   # 字幕带起点（画面高度比例）
BAND_H = 0.10     # 带宽
WID = 248         # 灰度缩放宽度
FPS = 8           # 抽帧帧率
WHITE_TH = 40     # 单帧该带白像素数阈值
HIT_RATIO = 0.10  # 命中帧占比阈值
BIN = bytes(1 if i > 200 else 0 for i in range(256))

# 云端去字幕任务的「完成」状态（台账里出现这两个就算已经去过字幕）
DONE_STATES = {"pulled", "succeeded"}
# 还在处理中/等待的状态
PENDING_STATES = {"submitted", "pending", "running", "queued"}


def find_ffmpeg(explicit: str = "") -> str | None:
    """按优先级找 ffmpeg：显式参数 → 环境变量 → PATH → 本机常见安装位置。

    最后那条只是省事用的「本机已有二进制」，只当可执行文件调用，
    不读它的同目录数据库或激活文件。
    """
    for cand in (
        explicit,
        os.environ.get("WORKFLOW_FFMPEG", ""),
        shutil.which("ffmpeg") or "",
        r"D:\我的文件\寒霜\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe",
    ):
        if cand and Path(cand).is_file():
            return str(cand)
    return None


def judge(frame_hits: list[int]) -> dict:
    """纯函数：由「每帧该带的白像素数」判有没有字幕。便于脱离 ffmpeg 单测。"""
    n = len(frame_hits)
    if n == 0:
        return {"ok": False, "has_subtitle": None, "hits": 0, "frames": 0, "ratio": 0.0}
    hits = sum(1 for v in frame_hits if v > WHITE_TH)
    ratio = hits / float(n)
    has = hits >= max(2, int(n * HIT_RATIO))
    return {
        "ok": True,
        "has_subtitle": bool(has),
        "hits": hits,
        "frames": n,
        "ratio": round(ratio, 3),
    }


def _band_geometry(video: str, ffmpeg: str) -> int:
    """探一次字幕带缩放后的高度（像素行数），后面解码按这个算帧数。"""
    vf = "crop=iw:ih*%s:0:ih*%s,scale=%d:-2" % (BAND_H, BAND_TOP, WID)
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", video, "-vf", vf, "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
    )
    return len(proc.stdout) // WID


def analyze_video(video: str, ffmpeg: str = "") -> dict:
    """判一集有没有烧录字幕。返回 judge() 的结果 + 视频路径。"""
    hit = find_ffmpeg(ffmpeg)
    if not hit:
        return {"ok": False, "error": "找不到 ffmpeg（可用 WORKFLOW_FFMPEG 指定）",
                "video": video}
    if not Path(video).is_file():
        return {"ok": False, "error": "视频不存在", "video": video}

    band_h = _band_geometry(video, hit)
    if not band_h:
        return {"ok": False, "error": "读不出画面（ffmpeg 探测为空）", "video": video}

    vf = "crop=iw:ih*%s:0:ih*%s,fps=%d,scale=%d:-2,format=gray" % (
        BAND_H, BAND_TOP, FPS, WID)
    proc = subprocess.run(
        [hit, "-hide_banner", "-loglevel", "error", "-i", video, "-vf", vf,
         "-f", "rawvideo", "-"],
        capture_output=True,
    )
    raw = proc.stdout
    frame_bytes = WID * band_h
    if len(raw) < frame_bytes:
        return {"ok": False, "error": "解码帧为空", "video": video}

    vals = []
    for i in range(len(raw) // frame_bytes):
        seg = raw[i * frame_bytes:(i + 1) * frame_bytes]
        vals.append(seg.translate(BIN).count(1))
    result = judge(vals)
    result["video"] = video
    return result


def read_ledger(path: str) -> dict:
    """读 WorkBuddy 的 ``去字幕_<project>_任务台账.json``。

    结构是 ``{"items": {"<idx>": {"status": ...}}}``。返回 ``{idx(int): 状态}``；
    文件不存在或格式不对时返回空 dict，调用方按「没有台账」处理。
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return {}
    out: dict[int, str] = {}
    for key, value in items.items():
        try:
            idx = int(str(key).strip())
        except (TypeError, ValueError):
            continue
        status = ""
        if isinstance(value, dict):
            status = str(value.get("status") or "").strip().lower()
        else:
            status = str(value or "").strip().lower()
        if status:
            out[idx] = status
    return out


def read_reconcile_csv(path: str) -> list[dict]:
    """读对账 CSV（列：集,idx,分镜,源task_id,去字幕task_id,提交时间,状态,原片MB,去字幕MB,是否真的抹了字）。"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except Exception:
        return []
    rows: list[dict] = []
    for row in csv.DictReader(io.StringIO(text)):
        idx_raw = (row.get("idx") or "").strip()
        if not idx_raw.isdigit():
            continue
        rows.append({
            "idx": int(idx_raw),
            "episode": (row.get("集") or "").strip(),
            "status": (row.get("状态") or "").strip().lower(),
            "erased": (row.get("是否真的抹了字") or "").strip() == "是",
        })
    return rows


def episode_status(episodes: list[dict], ledger: dict, reconcile: list[dict]) -> dict:
    """把「检测结果 / 台账 / 对账表」合成每集待办状态。

    episodes: [{"idx": 1, "video": "路径或空", "has_subtitle": True/False/None}]
    返回 {"total", "pending_removal", "done", "no_subtitle", "unknown", "items"}
    """
    by_idx = {int(r["idx"]): r for r in reconcile}
    items: list[dict] = []
    counts = {"pending_removal": 0, "done": 0, "no_subtitle": 0, "unknown": 0}

    for ep in episodes:
        idx = int(ep.get("idx") or 0)
        status = str(ledger.get(idx) or "").strip().lower()
        rec = by_idx.get(idx) or {}
        has = ep.get("has_subtitle")

        if status in DONE_STATES or rec.get("erased"):
            state = "done"
        elif status in PENDING_STATES:
            state = "pending_removal"
        elif has is False:
            state = "no_subtitle"
        elif has is True:
            state = "pending_removal"
        else:
            state = "unknown"

        counts[state] += 1
        items.append({
            "idx": idx,
            "video": ep.get("video") or "",
            "has_subtitle": has,
            "ledger_status": status,
            "state": state,
        })

    return {
        "ok": True,
        "total": len(items),
        "pending_removal": counts["pending_removal"],
        "done": counts["done"],
        "no_subtitle": counts["no_subtitle"],
        "unknown": counts["unknown"],
        "items": items,
    }


def summarize(ledger: dict, reconcile: list[dict]) -> dict:
    """只靠台账/对账表出汇总（不碰视频，几毫秒，可供接口快速返回）。"""
    rows = []
    for idx in sorted(set(ledger) | {int(r["idx"]) for r in reconcile}):
        status = str(ledger.get(idx) or "").strip().lower()
        rec = next((r for r in reconcile if int(r["idx"]) == idx), {})
        if status in DONE_STATES or rec.get("erased"):
            state = "done"
        elif status in PENDING_STATES or rec.get("status") in PENDING_STATES:
            state = "pending_removal"
        else:
            state = "unknown"
        rows.append({"idx": idx, "state": state, "ledger_status": status})
    return {
        "ok": True,
        "total": len(rows),
        "done": sum(1 for r in rows if r["state"] == "done"),
        "pending_removal": sum(1 for r in rows if r["state"] == "pending_removal"),
        "items": rows,
    }


def _main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="字幕检测 / 台账汇总（只读）")
    ap.add_argument("--video", help="检测单个视频")
    ap.add_argument("--ledger", default="", help="WorkBuddy 任务台账 JSON")
    ap.add_argument("--csv", default="", help="去字幕对账 CSV")
    ap.add_argument("--ffmpeg", default="", help="指定 ffmpeg 路径")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if args.video:
        result = analyze_video(args.video, args.ffmpeg)
        if not result.get("ok"):
            print("失败：%s" % result.get("error"))
            return 1
        print("判定：%s | 命中 %s/%s 帧（%s）" % (
            "有字幕" if result["has_subtitle"] else "无字幕",
            result["hits"], result["frames"], result["ratio"]))
        return 0

    ledger = read_ledger(args.ledger) if args.ledger else {}
    reconcile = read_reconcile_csv(args.csv) if args.csv else []
    data = summarize(ledger, reconcile)
    print("台账 %d 条 | 对账 %d 条 → 已去 %d / 待处理 %d / 未知 %d" % (
        len(ledger), len(reconcile), data["done"],
        data["pending_removal"], data["total"] - data["done"] - data["pending_removal"]))
    if args.verbose:
        for item in data["items"]:
            print("idx%-4s %s" % (item["idx"], item["state"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
