# -*- coding: utf-8 -*-
"""出片质检：数据库取有效成片、抽帧、技术检查、烧录字幕候选、生成报告。

本模块默认只做本地只读审核，不提交去字幕、不重抽视频。
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

from PIL import Image, ImageStat

import config
import hanshuang_import as hanshuang


FFMPEG_CANDIDATES = (
    Path(r"D:\我的文件\寒霜\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
    Path(r"D:\我的文件\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
)
WINOCR_SCRIPT_CANDIDATES = (
    Path(
        r"D:\我的文件\AI模型工作区\Codex工作区\工作区\manju_workspace"
        r"\08_素材与工具包\高光流水线工作包_v1\winocr_batch.ps1"
    ),
    Path(
        r"D:\我的文件\AI模型工作区\workbuddy工作区\WorkBuddy工作区数据"
        r"\漫剧流水线\08_素材与工具包\高光流水线工作包_v1\winocr_batch.ps1"
    ),
)
SUBTITLE_BAND = (0.02, 0.56, 0.98, 0.96)


def _ffmpeg() -> Path | None:
    for path in FFMPEG_CANDIDATES:
        if path.is_file():
            return path
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _run_dir(state: dict) -> Path:
    return hanshuang.RUNS_ROOT / state["id"]


def _children(con: sqlite3.Connection, root_id: int) -> dict:
    out = {}
    for pid, name, episode, path, count in con.execute(
        "select id,name,episode_number,project_path,subtitle_count "
        "from projects where pid=?",
        (root_id,),
    ):
        out[pid] = {
            "id": pid,
            "name": name,
            "episode": int(episode or 0),
            "path": path,
            "count": int(count or 0),
        }
    return out


def _media_info(path: Path) -> dict:
    ff = _ffmpeg()
    if not ff or not path.is_file():
        return {"duration": 0, "width": 0, "height": 0, "error": "视频不存在或 ffmpeg 缺失"}
    result = subprocess.run(
        [str(ff), "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stderr or ""
    duration_match = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", output)
    size_match = re.search(r"Video:.*?\s(\d{2,5})x(\d{2,5})(?:[,\s])", output)
    duration = 0.0
    if duration_match:
        duration = (
            int(duration_match.group(1)) * 3600
            + int(duration_match.group(2)) * 60
            + float(duration_match.group(3))
        )
    return {
        "duration": round(duration, 2),
        "width": int(size_match.group(1)) if size_match else 0,
        "height": int(size_match.group(2)) if size_match else 0,
        "error": None,
    }


def _frame_times(duration: float) -> list[tuple[float, str]]:
    if duration <= 0:
        return []
    points = [
        (min(1.0, duration * 0.15), "a"),
        (duration * 0.35, "b"),
        (duration * 0.70, "c"),
        (max(duration - 1.0, duration * 0.60), "d"),
    ]
    seen = []
    out = []
    for timestamp, tag in points:
        timestamp = round(max(0.0, min(duration - 0.05, timestamp)), 2)
        if timestamp in seen:
            continue
        seen.append(timestamp)
        out.append((timestamp, tag))
    return out


def _extract_frames(video: Path, out_dir: Path, duration: float) -> tuple[list[Path], Path | None]:
    ff = _ffmpeg()
    if not ff:
        return [], None
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for timestamp, tag in _frame_times(duration):
        target = out_dir / f"{tag}.jpg"
        subprocess.run(
            [
                str(ff),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{timestamp:.2f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-vf",
                "scale=480:-2",
                str(target),
            ],
            capture_output=True,
        )
        if target.is_file() and target.stat().st_size:
            frames.append(target)
    sheet = None
    if frames:
        images = []
        for path in frames:
            try:
                images.append(Image.open(path).convert("RGB"))
            except Exception:
                continue
        if images:
            width = max(image.width for image in images)
            height = max(image.height for image in images)
            canvas = Image.new("RGB", (width * len(images), height), "white")
            for index, image in enumerate(images):
                canvas.paste(image, (index * width, 0))
            sheet = out_dir / "sheet.jpg"
            canvas.save(sheet, quality=88)
    return frames, sheet


def _brightness(frames: list[Path]) -> tuple[float, float]:
    values = []
    variances = []
    for path in frames:
        try:
            image = Image.open(path).convert("L")
            stat = ImageStat.Stat(image)
            values.append(float(stat.mean[0]))
            variances.append(float(stat.var[0]))
        except Exception:
            continue
    if not values:
        return 0.0, 0.0
    return round(sum(values) / len(values), 2), round(sum(variances) / len(variances), 2)


def _crop_subtitle_band(frames: list[Path], out_root: Path) -> list[Path]:
    out_root.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, image_path in enumerate(frames):
        try:
            image = Image.open(image_path).convert("RGB")
            width, height = image.size
            left = int(width * SUBTITLE_BAND[0])
            top = int(height * SUBTITLE_BAND[1])
            right = int(width * SUBTITLE_BAND[2])
            bottom = int(height * SUBTITLE_BAND[3])
            path = out_root / f"band_{index}.jpg"
            image.crop((left, top, right, bottom)).save(path, quality=92)
            paths.append(path)
        except Exception:
            continue
    return paths


def _ocr_candidates(rows: list[dict], crops_root: Path) -> dict[int, list[str]]:
    script = next((path for path in WINOCR_SCRIPT_CANDIDATES if path.is_file()), None)
    if not script:
        return {}
    input_dir = crops_root / "input" / "EP001"
    input_dir.mkdir(parents=True, exist_ok=True)
    mapping = {}
    sequence = 0
    for row in rows:
        for path in row.get("crops") or []:
            sequence += 1
            target = input_dir / f"{sequence:06d}.jpg"
            try:
                shutil.copy2(path, target)
                mapping[sequence] = row["subtitle_id"]
            except Exception:
                pass
    if not mapping:
        return {}
    output = crops_root / "ocr.ndjson"
    try:
        subprocess.run(
            [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-Root",
                str(crops_root / "input"),
                "-Out",
                str(output),
                "-From",
                "1",
                "-To",
                "1",
            ],
            capture_output=True,
            timeout=180,
        )
    except Exception:
        return {}
    found = {}
    if not output.is_file():
        return found
    for line in output.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
            sequence = int(item.get("i") or 0)
            text = re.sub(r"\s+", "", str(item.get("text") or ""))
            if len(text) < 2 or not re.search(r"[\u4e00-\u9fa5A-Za-z]", text):
                continue
            subtitle_id = mapping.get(sequence)
            if subtitle_id:
                found.setdefault(subtitle_id, []).append(text)
        except Exception:
            continue
    return found


def _rows_for_project(
    con: sqlite3.Connection,
    project_id: int,
    project_path: Path,
    episode: int,
    limit: int | None,
) -> list[dict]:
    sql = (
        "select id,idx,video_description,video_path,selected_video_path,"
        "generate_video_id from subtitles where project_id=? and has_generated_video=1 "
        "order by idx"
    )
    rows = []
    for row in con.execute(sql, (project_id,)):
        subtitle_id, idx, body, video_path, selected, task_id = row
        raw_path = selected or video_path
        if not raw_path:
            continue
        path = Path(str(raw_path))
        if not path.is_absolute():
            path = project_path / path
        board_match = re.search(r"分镜\s*(\d+)", body or "")
        rows.append(
            {
                "subtitle_id": int(subtitle_id),
                "project_id": int(project_id),
                "idx": int(idx),
                "episode": int(episode or 1),
                "board": int(board_match.group(1)) if board_match else int(idx),
                "video_path": str(path),
                "task_id": task_id,
            }
        )
        if limit and len(rows) >= limit:
            break
    return rows


def scan(run_id: str, limit: int | None = 30, record: bool = True) -> dict:
    state = hi_state = hanshuang._load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    db_path = Path(hanshuang.DB_PATH)
    con = hanshuang._read_db(db_path)
    try:
        root = hanshuang._find_root(
            con,
            state.get("drama") or "",
            hanshuang.WORKS_ROOT / hanshuang._safe_name(state.get("drama") or ""),
        )
        if not root or isinstance(root, dict):
            return {"ok": False, "error": "找不到寒霜根项目"}
        root_id = int(root[0])
        children = _children(con, root_id)
        target_projects = [(root_id, Path(root[3]), 0)] + [
            (pid, Path(item["path"]), item["episode"])
            for pid, item in children.items()
        ]
        rows = []
        for project_id, project_path, episode in target_projects:
            remaining = None if not limit else max(0, limit - len(rows))
            if remaining == 0:
                break
            rows.extend(
                _rows_for_project(
                    con,
                    project_id,
                    project_path,
                    episode,
                    remaining,
                )
            )
    finally:
        con.close()
    out_root = _run_dir(state) / "staging" / "output_qc"
    frames_root = out_root / "frames"
    crops_root = out_root / "subtitle_bands"
    out_root.mkdir(parents=True, exist_ok=True)
    prepared = []
    for row in rows:
        video = Path(row["video_path"])
        info = _media_info(video)
        row["media"] = info
        if not video.is_file():
            row["frames"] = []
            row["sheet"] = None
            row["crops"] = []
            row["brightness"] = 0.0
            row["variance"] = 0.0
            prepared.append(row)
            continue
        frames, sheet = _extract_frames(video, frames_root / str(row["subtitle_id"]), info["duration"])
        row["frames"] = [str(path) for path in frames]
        row["sheet"] = str(sheet) if sheet else None
        brightness, variance = _brightness(frames)
        row["brightness"] = brightness
        row["variance"] = variance
        row["crops"] = [str(path) for path in _crop_subtitle_band(
            frames, crops_root / str(row["subtitle_id"])
        )]
        prepared.append(row)
    subtitle_hits = _ocr_candidates(prepared, crops_root)
    items = []
    for row in prepared:
        issues = []
        if not Path(row["video_path"]).is_file():
            issues.append({"type": "missing_video", "severity": "high", "detail": "视频文件不存在"})
        duration = float((row.get("media") or {}).get("duration") or 0)
        if duration and (duration < 2 or duration > 20):
            issues.append(
                {
                    "type": "duration",
                    "severity": "medium",
                    "detail": f"时长 {duration:.2f}s 超出 2–20s",
                }
            )
        if row.get("variance", 0) < 5:
            issues.append(
                {
                    "type": "blank_frame",
                    "severity": "high",
                    "detail": "抽帧方差过低，可能黑屏/纯色",
                }
            )
        if row.get("brightness", 0) < 12:
            issues.append(
                {
                    "type": "dark_frame",
                    "severity": "medium",
                    "detail": f"平均亮度 {row.get('brightness')}，可能过暗",
                }
            )
        hits = subtitle_hits.get(row["subtitle_id"]) or []
        if hits:
            issues.append(
                {
                    "type": "burned_subtitle_candidate",
                    "severity": "high",
                    "detail": "OCR 底部字幕带候选：" + " / ".join(hits[:3]),
                }
            )
        items.append(
            {
                **{
                    key: row.get(key)
                    for key in (
                        "subtitle_id",
                        "project_id",
                        "idx",
                        "episode",
                        "board",
                        "video_path",
                        "sheet",
                        "brightness",
                        "variance",
                        "task_id",
                    )
                },
                "duration": duration,
                "width": (row.get("media") or {}).get("width"),
                "height": (row.get("media") or {}).get("height"),
                "subtitle_hits": hits,
                "issues": issues,
            }
        )
    report = {
        "token": uuid.uuid4().hex,
        "created_at": _now(),
        "run_id": run_id,
        "root_id": root_id,
        "scanned": len(items),
        "video_files": sum(1 for item in items if Path(item["video_path"]).is_file()),
        "subtitle_candidates": sum(1 for item in items if item["subtitle_hits"]),
        "issue_items": sum(1 for item in items if item["issues"]),
        "items": items,
        "report_json": str(out_root / "report.json"),
        "report_md": str(out_root / "report.md"),
    }
    (out_root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_lines = [
        "# 出片质检 · 本地抽帧审核",
        "",
        f"- 扫描：{report['scanned']} 条",
        f"- 视频存在：{report['video_files']} 条",
        f"- 烧录字幕候选：{report['subtitle_candidates']} 条",
        f"- 有问题条目：{report['issue_items']} 条",
        "",
        "| 集 | 分镜 | idx | 问题 | 联系人帧 |",
        "|---|---:|---:|---|---|",
    ]
    for item in items:
        if not item["issues"]:
            continue
        issue_text = "；".join(issue["detail"] for issue in item["issues"])
        md_lines.append(
            f"| E{item['episode']:02d} | {item['board']} | {item['idx']} | "
            f"{issue_text} | `{item.get('sheet') or ''}` |"
        )
    report["report_md"] = str(out_root / "report.md")
    (out_root / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    if record:
        def updater(latest: dict) -> None:
            latest["output_qc"] = {
                "token": report["token"],
                "created_at": report["created_at"],
                "scanned": report["scanned"],
                "video_files": report["video_files"],
                "subtitle_candidates": report["subtitle_candidates"],
                "issue_items": report["issue_items"],
                "report_json": report["report_json"],
                "report_md": report["report_md"],
                "items": [
                    {
                        "subtitle_id": item["subtitle_id"],
                        "episode": item["episode"],
                        "board": item["board"],
                        "idx": item["idx"],
                        "video_path": item["video_path"],
                        "sheet": item["sheet"],
                        "subtitle_hits": item["subtitle_hits"],
                        "issues": item["issues"],
                    }
                    for item in items
                ],
            }
            latest.setdefault("manual_stages", {})["output_check"] = {
                "status": "pending",
                "note": (
                    f"本地抽帧审核：{len(items)} 条，"
                    f"字幕候选 {report['subtitle_candidates']} 条，"
                    f"问题 {report['issue_items']} 条"
                ),
                "at": _now(),
            }
            hanshuang._add_event(
                latest,
                f"出片质检本地审核完成：{len(items)} 条，字幕候选 "
                f"{report['subtitle_candidates']} 条。",
                kind="stage",
                stdout=report["report_md"],
            )

        latest = hanshuang._merge_run_state(run_id, updater)
        return {"ok": True, "report": report, "state": latest or state}
    return {"ok": True, "report": report, "state": state}


def report(run_id: str) -> dict:
    state = hanshuang._load_run(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    qc = state.get("output_qc") or {}
    path = Path(qc.get("report_json") or "")
    if not path.is_file():
        return {"ok": False, "error": "还没有出片质检报告"}
    return {"ok": True, "report": json.loads(path.read_text(encoding="utf-8")), "state": state}
