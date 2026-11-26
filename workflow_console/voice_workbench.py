# -*- coding: utf-8 -*-
"""音色取证：整剧扫描、最小覆盖选段、寒霜新建取证组、成片后提取音色。

只写寒霜的项目 / 分镜 / 音色资产表；写库前必须完全退出寒霜并备份。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import config
import hanshuang_import as hanshuang


VOICE_LOCK = threading.Lock()
_ASR_MODEL = None
_ASR_MODEL_LOCK = threading.Lock()
VOICE_PLAN_FILE = "voice_plan_full.json"
VOICE_MAP_FILE = "_音色取证计划.json"
VOICE_SUFFIX = "参考音色"
VOICE_MIN_SECONDS = 3.0
VOICE_MAX_SECONDS = 4.0
VOICE_TARGET_SECONDS = 3.6

DIALOGUE_LINE = re.compile(
    r"^\s*镜头\s*(\d+)\s*[｜|]\s*([^｜|\n]*?)\s*[｜|]\s*"
    r"(?:\[@[^\]\n]+:)?@?([^｜|\n]*?参考音色)\]?\s*[｜|]\s*"
    r"(?:（([^）\n]*)）)?\s*[｜|]\s*\{([^}\n]*)\}",
    re.MULTILINE,
)
OLD_DIALOGUE_LINE = re.compile(
    r"(?:\[@[^\]]+:)?@?([^\s，。、；：！？\|]{1,24}?参考音色)"
    r"[，,、\s]*([^\s，。、；：！？\|]{1,14}?)说道"
    r"(?:（([^）]*)）)?\s*\{([^}]*)\}"
)
VOICE_REF = re.compile(
    r"(?:\[@[^\]]+:)?@?([\u4e00-\u9fa5A-Za-z0-9_·\-]{1,24}?参考音色)\]?"
)
FILLER_ONLY = re.compile(
    r"^(?:(?:嗯|啊|哦|呃|唉|哎|喂|嘿|哈|呵|哼|呀|呐|欸|诶|咦|唔)|"
    r"喔|噢|哟|啦|嘛|哇|咳|啧|好|行|对|是|的|知道了|好吧|行吧|"
    r"好嘞|可以|谢谢|再见|拜拜|哎呀|哎哟|嗯嗯|啊啊|哈哈|呵呵|嘿嘿|"
    r"哦哦|喂喂)[，。！？!?、…~\s]*$"
)
SYMBOL_RE = re.compile(r"[^\u4e00-\u9fa5A-Za-z0-9]")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _iso_z() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S") + ".000Z"


def _safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", (name or "").strip()) or "未命名"


def _run_dir(run_id: str) -> Path:
    return hanshuang.RUNS_ROOT / run_id


def _plan_path(run_id: str) -> Path:
    return _run_dir(run_id) / "staging" / VOICE_PLAN_FILE


def _mapping_path(group_path: Path) -> Path:
    return Path(group_path) / VOICE_MAP_FILE


def _read_state(run_id: str) -> dict | None:
    return hanshuang._load_run(run_id)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temp.replace(path)


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _root(con: sqlite3.Connection, state: dict) -> tuple | None:
    root_path = hanshuang.WORKS_ROOT / _safe_name(state.get("drama") or "")
    return hanshuang._find_root(con, state.get("drama") or "", root_path)


def _audio_assets(con: sqlite3.Connection, root_id: int) -> dict:
    out = {}
    for name, duration, status in con.execute(
        "select name,duration,status from project_seedance_assets "
        "where project_id=? and type='audio'",
        (root_id,),
    ):
        if name not in out or (out[name].get("status") != "Active" and status == "Active"):
            out[name] = {
                "duration": float(duration or 0),
                "status": status or "",
            }
    return out


def _children(con: sqlite3.Connection, root_id: int) -> dict:
    out = {}
    for row in con.execute(
        "select id,pid,name,project_path,subtitle_count,episode_number "
        "from projects where pid=?",
        (root_id,),
    ):
        out[row[2]] = {
            "id": row[0],
            "path": row[3],
            "subtitle_count": int(row[4] or 0),
            "episode_number": int(row[5] or 0),
        }
    return out


def _clean_voice(value: str) -> str:
    text = str(value or "").strip()
    text = text.strip("[]").lstrip("@").strip()
    match = re.search(r"[:：]([^:\]]+?参考音色)", text)
    if match:
        text = match.group(1).strip()
    if text and not text.endswith(VOICE_SUFFIX):
        text += VOICE_SUFFIX
    return text


def _normalize_text(value: str) -> str:
    return SYMBOL_RE.sub("", str(value or ""))


def _meaningful_line(text: str) -> bool:
    clean = _normalize_text(text)
    if len(clean) < 4:
        return False
    if FILLER_ONLY.fullmatch(clean):
        return False
    if len(set(clean)) <= 1:
        return False
    return True


def _line_score(text: str) -> tuple[float, float]:
    clean = _normalize_text(text)
    chars = len(clean)
    estimate = round(max(0.7, chars / 4.5), 2)
    if 3.0 <= estimate <= 4.5:
        score = 1.0
    elif 4.5 < estimate <= 6.5:
        score = 0.82
    elif 2.0 <= estimate < 3.0:
        score = 0.62
    elif 1.0 <= estimate < 2.0:
        score = 0.38
    else:
        score = 0.2
    return score, estimate


def _parse_lines(body: str) -> list[dict]:
    lines = []
    seen = set()
    for match in DIALOGUE_LINE.finditer(body or ""):
        shot, speaker, voice, emotion, text = match.groups()
        voice = _clean_voice(voice)
        key = (shot, speaker.strip(), voice, text.strip())
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            {
                "shot": int(shot),
                "speaker": speaker.strip(),
                "voice": voice,
                "emotion": (emotion or "").strip(),
                "text": text.strip(),
            }
        )
    for match in OLD_DIALOGUE_LINE.finditer(body or ""):
        voice, speaker, emotion, text = match.groups()
        voice = _clean_voice(voice)
        key = (0, speaker.strip(), voice, text.strip())
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            {
                "shot": 0,
                "speaker": speaker.strip(),
                "voice": voice,
                "emotion": (emotion or "").strip(),
                "text": text.strip(),
            }
        )
    return lines


def _strip_voice_refs(body: str) -> str:
    text = re.sub(r"\[@[^\]\n]+:[^\]\n]*?参考音色\]", "", body or "")
    text = re.sub(
        r"@?[\u4e00-\u9fa5A-Za-z0-9_·\-]{1,24}?参考音色",
        "",
        text,
    )
    return text


def _storyboard_snapshot(state: dict) -> list[list]:
    snapshot = []
    for episode, path in sorted(hanshuang._storyboard_files(state).items()):
        stat = path.stat()
        snapshot.append([episode, str(path.resolve()), stat.st_size, stat.st_mtime_ns])
    return snapshot


def _fingerprint(state: dict, root_id: int, existing_audio: dict) -> str:
    payload = {
        "root_id": root_id,
        "storyboards": _storyboard_snapshot(state),
        "audio": sorted(existing_audio),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _choose_group_name(children: dict) -> tuple[str, int | None]:
    base = "音色取证"
    current = children.get(base)
    if not current:
        return base, None
    if current["subtitle_count"] == 0:
        return base, current["id"]
    stem = f"{base}_{time.strftime('%m%d_%H%M')}"
    candidate = stem
    suffix = 2
    while candidate in children:
        candidate = f"{stem}_{suffix}"
        suffix += 1
    return candidate, None


def _collect_segments(state: dict) -> tuple[list[dict], int]:
    selected = []
    filtered = 0
    for episode, path in sorted(hanshuang._storyboard_files(state).items()):
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            continue
        for source_idx, body in hanshuang._split_segments(text):
            parsed = _parse_lines(body)
            if not parsed:
                continue
            voice_lines = defaultdict(list)
            for line in parsed:
                if _meaningful_line(line["text"]):
                    voice_lines[line["voice"]].append(line)
                else:
                    filtered += 1
            if not voice_lines:
                continue
            best = {}
            for voice, lines in voice_lines.items():
                chosen = max(
                    lines,
                    key=lambda item: (_line_score(item["text"])[0], len(item["text"])),
                )
                score, estimate = _line_score(chosen["text"])
                best[voice] = {
                    **chosen,
                    "chars": len(_normalize_text(chosen["text"])),
                    "estimate": estimate,
                    "score": score,
                }
            selected.append(
                {
                    "episode": int(episode),
                    "source_idx": int(source_idx),
                    "body": body,
                    "voices": best,
                    "coverage": set(best),
                    "quality": round(sum(v["score"] for v in best.values()), 3),
                }
            )
    return selected, filtered


def _greedy_cover(candidates: list[dict], required: set[str]) -> tuple[list[dict], set[str]]:
    remaining = set(required)
    chosen = []
    while remaining:
        best = None
        best_key = None
        for item in candidates:
            new_voices = item["coverage"] & remaining
            if not new_voices:
                continue
            key = (
                len(new_voices),
                round(sum(item["voices"][name]["score"] for name in new_voices), 3),
                -len(item["coverage"]),
                -item["source_idx"],
            )
            if best_key is None or key > best_key:
                best_key = key
                best = item
        if best is None:
            break
        chosen.append(best)
        remaining -= best["coverage"]
    chosen.sort(key=lambda item: (item["episode"], item["source_idx"]))
    return chosen, remaining


def _compact_plan(full: dict) -> dict:
    return {
        "token": full["token"],
        "fingerprint": full["fingerprint"],
        "created_at": full["created_at"],
        "root_id": full["root_id"],
        "group_name": full["group_name"],
        "existing_group_id": full.get("existing_group_id"),
        "voices_total": full["voices_total"],
        "voices_existing": full["voices_existing"],
        "voices_required": full["voices_required"],
        "selected_count": full["selected_count"],
        "filtered_lines": full["filtered_lines"],
        "unresolved": full["unresolved"],
        "segments": [
            {
                "episode": item["episode"],
                "source_idx": item["source_idx"],
                "voices": [
                    {
                        "name": name,
                        "speaker": line["speaker"],
                        "text": line["text"],
                        "estimate": line["estimate"],
                        "score": line["score"],
                    }
                    for name, line in sorted(item["voices"].items())
                ],
            }
            for item in full["segments"]
        ],
        "summary": full["summary"],
    }


def plan_voice(run_id: str, record: bool = True) -> dict:
    state = _read_state(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    db_path = Path(hanshuang.DB_PATH)
    if not db_path.is_file():
        return {"ok": False, "error": "寒霜数据库不存在"}
    con = hanshuang._read_db(db_path)
    try:
        root = _root(con, state)
        if isinstance(root, dict) and root.get("ambiguous"):
            return {"ok": False, "error": "寒霜里存在多个同名根项目，已中止"}
        if not root:
            return {"ok": False, "error": "寒霜里还没有该剧根项目，请先导分镜"}
        root_id = root[0]
        audio = _audio_assets(con, root_id)
        children = _children(con, root_id)
        group_name, existing_group_id = _choose_group_name(children)
    finally:
        con.close()
    candidates, filtered = _collect_segments(state)
    if not candidates:
        return {"ok": False, "error": "没有找到含“参考音色”的分镜台词"}
    all_voices = set()
    for item in candidates:
        all_voices.update(item["coverage"])
    required = {name for name in all_voices if name not in audio}
    selected, unresolved = _greedy_cover(candidates, required)
    covered = set()
    for item in selected:
        covered.update(item["coverage"] & required)
    selected_json = [
        {**item, "coverage": sorted(item["coverage"])}
        for item in selected
    ]
    token = uuid.uuid4().hex
    fingerprint = _fingerprint(state, root_id, audio)
    now = _now()
    full = {
        "token": token,
        "fingerprint": fingerprint,
        "created_at": now,
        "root_id": root_id,
        "group_name": group_name,
        "existing_group_id": existing_group_id,
        "voices_total": len(all_voices),
        "voices_existing": len(set(all_voices) & set(audio)),
        "voices_required": len(required),
        "selected_count": len(selected),
        "filtered_lines": filtered,
        "unresolved": sorted(unresolved),
        "segments": selected_json,
    }
    summary = "\n".join(
        [
            f"整剧音色：{len(all_voices)} 个；库内已有 {len(set(all_voices) & set(audio))} 个；"
            f"需要补 {len(required)} 个。",
            f"已从整剧分镜中选出 {len(selected)} 条取证段，覆盖 "
            f"{len(covered)}/{max(1, len(required))} 个待补音色；"
            f"过滤语气词/无效短句 {filtered} 条。",
            f"寒霜新组：{group_name}"
            + ("（复用空组）" if existing_group_id else "（新建）"),
        ]
    )
    if unresolved:
        summary += "\n未覆盖音色：" + "、".join(sorted(unresolved))
    full["summary"] = summary
    _write_json(_plan_path(run_id), full)
    if record:
        compact = _compact_plan(full)

        def updater(latest: dict) -> None:
            latest["voice_plan"] = compact
            latest.setdefault("manual_stages", {})["voice"] = {
                "status": "pending",
                "note": (
                    f"需补 {len(required)} 个音色；取证段 {len(selected)} 条；"
                    f"过滤语气词 {filtered} 条"
                ),
                "at": _now(),
            }
            hanshuang._add_event(
                latest,
                f"补音色扫描完成：{len(selected)} 条取证段，需补 {len(required)} 个音色。",
                stdout=summary,
                data={"voice_plan": token},
            )

        latest = hanshuang._merge_run_state(run_id, updater)
        if not latest:
            return {"ok": False, "error": "音色计划写入失败"}
        result_state = latest
    else:
        result_state = state
    return {
        "ok": True,
        "dry_run": True,
        "plan": compact if record else _compact_plan(full),
        "message": summary,
        "state": result_state,
    }


def create_group(run_id: str, plan_token: str, apply: bool = False) -> dict:
    if not plan_token:
        return {"ok": False, "error": "没有音色取证计划"}
    state = _read_state(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    stored = state.get("voice_plan") or {}
    if not plan_token or plan_token != stored.get("token"):
        return {"ok": False, "error": "音色计划已失效，请重新扫描"}
    full = _read_json(_plan_path(run_id))
    if not full or full.get("token") != plan_token:
        return {"ok": False, "error": "音色计划文件缺失或已变化，请重新扫描"}
    if not apply:
        return {
            "ok": True,
            "dry_run": True,
            "plan": _compact_plan(full),
            "message": full.get("summary") or "",
            "state": state,
        }
    if not VOICE_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "已有补音色任务正在运行"}
    try:
        return _create_group_apply(run_id, state, full)
    finally:
        VOICE_LOCK.release()


def _create_group_apply(
    run_id: str, state: dict, full: dict, group_name_override: str | None = None
) -> dict:
    processes = hanshuang._running_processes()
    if processes:
        return {
            "ok": False,
            "error": f"寒霜正在运行（{len(processes)} 个进程），请先完全退出",
            "state": state,
        }
    db_path = Path(hanshuang.DB_PATH)
    con = hanshuang._read_db(db_path)
    try:
        root = _root(con, state)
        if not root or isinstance(root, dict):
            return {"ok": False, "error": "寒霜根项目不存在", "state": state}
        root_id = root[0]
        audio = _audio_assets(con, root_id)
        if _fingerprint(state, root_id, audio) != full.get("fingerprint"):
            return {"ok": False, "error": "分镜或音色库已变化，请重新扫描", "state": state}
        children = _children(con, root_id)
        if group_name_override:
            group_name = group_name_override
            current = children.get(group_name)
            existing_group_id = (
                current["id"]
                if current and current["subtitle_count"] == 0
                else None
            )
        else:
            group_name, existing_group_id = _choose_group_name(children)
        if group_name != full.get("group_name"):
            full["group_name"] = group_name
        assets = hanshuang._load_assets(con, root_id, "all")
        presets = hanshuang._load_presets(con, root_id)
        root_path = Path(root[3])
        group_path = root_path / group_name
        srt_path = group_path / "subtitles.srt"
        now = _iso_z()
        backup = hanshuang.backup_database(db_path)
        if not backup.get("ok"):
            return {"ok": False, "error": backup.get("error"), "state": state}
        mapping = {
            "version": 1,
            "group_name": group_name,
            "root_id": root_id,
            "created_at": _now(),
            "plan_token": full["token"],
            "segments": [],
        }
        with hanshuang._ASSET_DB_WRITE_LOCK:
            con = hanshuang._read_db_write(db_path)
            try:
                con.execute("BEGIN IMMEDIATE")
                group_path.mkdir(parents=True, exist_ok=True)
                (group_path / "视频").mkdir(parents=True, exist_ok=True)
                (group_path / "缩略图").mkdir(parents=True, exist_ok=True)
                if existing_group_id:
                    group_id = existing_group_id
                    con.execute(
                        "update projects set name=?, project_path=?, subtitle_file_path=?, "
                        "subtitle_count=?, updated_at=? where id=?",
                        (group_name, str(group_path), str(srt_path), len(full["segments"]), now, group_id),
                    )
                else:
                    max_order = max(
                        [item["episode_number"] for item in children.values()] or [0]
                    )
                    cur = con.execute(
                        "insert into projects (pid,episode_number,name,story_brief,cover_image_path,"
                        "project_path,audio_file_path,subtitle_file_path,plot,image_generation_count,"
                        "prefix_id,suffix_id,progress,subtitle_count,image_count,video_count,"
                        "created_at,updated_at) values (?,?,?,?,NULL,?,NULL,?,?,2,NULL,NULL,0,0,0,0,?,?)",
                        (
                            root_id,
                            max_order + 1,
                            group_name,
                            "音色取证组：从整剧挑选的可覆盖音色分镜",
                            str(group_path),
                            str(srt_path),
                            "音色取证，不用于正片交付",
                            now,
                            now,
                        ),
                    )
                    group_id = cur.lastrowid
                con.execute("delete from subtitles where project_id=?", (group_id,))
                for idx, item in enumerate(full["segments"], 1):
                    stripped = _strip_voice_refs(item["body"])
                    resolved, preset_names, preset_data, _ = hanshuang._resolve_refs(
                        stripped, assets, presets
                    )
                    con.execute(
                        "insert into subtitles (project_id,idx,start_time,end_time,"
                        "video_description,optional_image_paths,original_optional_image_urls,"
                        "selected_preset_names,selected_preset_data,has_generated_video,"
                        "has_generated_images,status,source,vidu_phase) "
                        "values (?,?,'','',?,'[]','[]',?,?,0,0,NULL,'import','idle')",
                        (
                            group_id,
                            idx,
                            resolved,
                            json.dumps(preset_names, ensure_ascii=False),
                            json.dumps(preset_data, ensure_ascii=False),
                        ),
                    )
                    mapping["segments"].append(
                        {
                            "idx": idx,
                            "episode": item["episode"],
                            "source_idx": item["source_idx"],
                            "voices": [
                                {
                                    "name": name,
                                    "speaker": line["speaker"],
                                    "text": line["text"],
                                    "estimate": line["estimate"],
                                }
                                for name, line in item["voices"].items()
                            ],
                        }
                    )
                con.execute(
                    "update projects set subtitle_count=?, updated_at=? where id=?",
                    (len(full["segments"]), now, group_id),
                )
                con.commit()
                verify = con.execute(
                    "select count(*) from subtitles where project_id=?",
                    (group_id,),
                ).fetchone()[0]
            except Exception as exc:
                con.rollback()
                return {
                    "ok": False,
                    "error": f"创建音色取证组失败，已回滚：{exc}",
                    "state": state,
                }
            finally:
                con.close()
        with srt_path.open("w", encoding="utf-8") as handle:
            for idx in range(1, len(full["segments"]) + 1):
                handle.write(f"{idx}\n --> \n\n")
        _write_json(_mapping_path(group_path), mapping)
        result = {
            "ok": True,
            "dry_run": False,
            "group_id": group_id,
            "group_name": group_name,
            "group_path": str(group_path),
            "subtitle_count": len(full["segments"]),
            "verify": verify,
            "backup": backup,
            "message": (
                f"已在寒霜创建音色取证组「{group_name}」："
                f"{len(full['segments'])} 条分镜，覆盖 {full['voices_required']} 个待补音色。"
                f"备份 {backup.get('backup_dir')}"
            ),
        }

        def updater(latest: dict) -> None:
            latest["voice_group"] = {
                "id": group_id,
                "root_id": root_id,
                "name": group_name,
                "path": str(group_path),
                "subtitle_count": len(full["segments"]),
                "created_at": _now(),
                "plan_token": full["token"],
            }
            latest.setdefault("manual_stages", {})["voice"] = {
                "status": "pending",
                "note": f"音色取证组 {group_name}（{group_id}）已建，等待生视频",
                "at": _now(),
            }
            hanshuang._add_event(
                latest,
                result["message"],
                kind="stage",
                stdout=result["message"],
                data={"voice_group": group_id, "backup": backup.get("backup_dir")},
            )

        latest = hanshuang._merge_run_state(run_id, updater)
        result["state"] = latest or state
        return result
    finally:
        try:
            con.close()
        except Exception:
            pass


def voice_status(run_id: str, record: bool = True) -> dict:
    state = _read_state(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    group = state.get("voice_group") or {}
    if not group.get("id"):
        return {"ok": True, "group": None, "message": "还没有创建音色取证组", "state": state}
    db_path = Path(hanshuang.DB_PATH)
    con = hanshuang._read_db(db_path)
    try:
        row = con.execute(
            "select id,name,project_path,subtitle_count from projects where id=?",
            (group["id"],),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "寒霜里的音色取证组已不存在", "state": state}
        subtitles = con.execute(
            "select idx,has_generated_video,video_path,selected_video_path "
            "from subtitles where project_id=? order by idx",
            (group["id"],),
        ).fetchall()
    finally:
        con.close()
    ready = [item for item in subtitles if int(item[1] or 0) == 1 and (item[3] or item[2])]
    status = {
        "id": row[0],
        "name": row[1],
        "path": row[2],
        "subtitle_count": int(row[3] or 0),
        "generated": len(ready),
        "remaining": max(0, int(row[3] or 0) - len(ready)),
        "ready_subtitles": [item[0] for item in ready],
    }
    if record:
        def updater(latest: dict) -> None:
            group_latest = latest.setdefault("voice_group", {})
            group_latest.update(status)

        latest = hanshuang._merge_run_state(run_id, updater)
        state = latest or state
    return {
        "ok": True,
        "group": status,
        "message": f"音色取证组：已出片 {status['generated']}/{status['subtitle_count']} 条",
        "state": state,
    }


FFMPEG_CANDIDATES = (
    Path(r"D:\我的文件\寒霜\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
    Path(r"D:\我的文件\ai-vidu-electron\resources\ffmpeg\ffmpeg.exe"),
)
SEEDANCE_API = "http://hanshuang.xgdr.cc/api"


def _ffmpeg() -> Path | None:
    for path in FFMPEG_CANDIDATES:
        if path.is_file():
            return path
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _media_duration(path: Path) -> float:
    ff = _ffmpeg()
    if not ff:
        return 0.0
    result = subprocess.run(
        [str(ff), "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    match = re.search(
        r"Duration:\s*(\d+):(\d+):([\d.]+)",
        result.stderr or "",
    )
    if not match:
        return 0.0
    return round(
        int(match.group(1)) * 3600
        + int(match.group(2)) * 60
        + float(match.group(3)),
        3,
    )


def _asr_ready() -> bool:
    try:
        import importlib.util

        return bool(importlib.util.find_spec("faster_whisper"))
    except Exception:
        return False


def _asr_model():
    global _ASR_MODEL
    if _ASR_MODEL is not None:
        return _ASR_MODEL
    with _ASR_MODEL_LOCK:
        if _ASR_MODEL is None:
            from faster_whisper import WhisperModel

            try:
                _ASR_MODEL = WhisperModel(
                    "medium",
                    device="cpu",
                    compute_type="int8",
                    local_files_only=True,
                )
            except Exception:
                _ASR_MODEL = WhisperModel("medium", device="cpu", compute_type="int8")
    return _ASR_MODEL


def _transcribe_wav(wav_path: Path, cache_path: Path) -> list[dict]:
    cached = _read_json(cache_path)
    if cached.get("segments"):
        return cached["segments"]
    if not _asr_ready():
        raise RuntimeError(
            "本机未安装 faster-whisper，无法做台词时间戳对齐；"
            "需要先安装 faster-whisper 与 av<16"
        )
    model = _asr_model()
    raw_segments, info = model.transcribe(
        str(wav_path),
        language="zh",
        vad_filter=True,
        word_timestamps=False,
        beam_size=5,
    )
    segments = []
    for item in raw_segments:
        text = str(item.text or "").strip()
        if not text:
            continue
        segments.append(
            {
                "start": round(float(item.start), 3),
                "end": round(float(item.end), 3),
                "text": text,
            }
        )
    _write_json(
        cache_path,
        {
            "language": getattr(info, "language", "zh"),
            "duration": getattr(info, "duration", 0),
            "segments": segments,
        },
    )
    return segments


def _extract_wav(video: Path, wav: Path) -> None:
    ff = _ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(ff),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(wav),
        ],
        check=True,
    )


def _best_transcript_match(segments: list[dict], expected: str) -> tuple[dict | None, float]:
    expected_norm = _normalize_text(expected)
    if not expected_norm:
        return None, 0.0
    best = None
    best_score = 0.0
    for segment in segments:
        candidate = _normalize_text(segment.get("text") or "")
        if not candidate:
            continue
        score = SequenceMatcher(None, expected_norm, candidate).ratio()
        if score > best_score:
            best = segment
            best_score = score
    if not best:
        return None, 0.0
    candidate = _normalize_text(best.get("text") or "")
    expected_norm = _normalize_text(expected)
    if (
        best_score < 0.75
        and len(candidate) > len(expected_norm) * 1.2
        and len(expected_norm) >= 4
    ):
        matcher = SequenceMatcher(None, expected_norm, candidate)
        longest = matcher.find_longest_match(
            0, len(expected_norm), 0, len(candidate)
        )
        if longest.size >= max(3, int(len(expected_norm) * 0.45)):
            duration = max(0.1, float(best["end"]) - float(best["start"]))
            start_ratio = longest.b / max(1, len(candidate))
            end_ratio = (longest.b + longest.size) / max(1, len(candidate))
            adjusted = dict(best)
            adjusted["start"] = round(
                float(best["start"]) + duration * start_ratio, 3
            )
            adjusted["end"] = round(
                float(best["start"]) + duration * end_ratio + 0.12, 3
            )
            adjusted["text"] = candidate[longest.b : longest.b + longest.size]
            return adjusted, round(
                SequenceMatcher(
                    None, expected_norm, adjusted["text"]
                ).ratio(),
                4,
            )
    return best, round(best_score, 4)


def _cut_reference_clip(
    video: Path,
    start: float,
    end: float,
    out_path: Path,
) -> dict:
    ff = _ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    video_duration = _media_duration(video)
    start = max(0.0, float(start) - 0.05)
    end = min(
        video_duration if video_duration > 0 else float(end),
        float(end) + 0.20,
    )
    span = max(0.4, end - start)
    if span > VOICE_MAX_SECONDS:
        span = VOICE_TARGET_SECONDS
    target = max(3.2, min(VOICE_TARGET_SECONDS, span + 0.35))
    if target < VOICE_MIN_SECONDS:
        target = 3.3
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fade_out = max(0.05, target - 0.15)
    filter_text = (
        f"apad=pad_dur=5,atrim=0:{target:.2f},"
        f"afade=t=in:st=0:d=0.03,"
        f"afade=t=out:st={fade_out:.2f}:d=0.15"
    )
    subprocess.run(
        [
            str(ff),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start:.2f}",
            "-i",
            str(video),
            "-t",
            f"{target:.2f}",
            "-vn",
            "-af",
            filter_text,
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_path),
        ],
        check=True,
    )
    duration = _media_duration(out_path)
    return {
        "path": str(out_path),
        "start": round(start, 2),
        "end": round(end, 2),
        "duration": duration,
        "valid_duration": VOICE_MIN_SECONDS <= duration <= VOICE_MAX_SECONDS,
    }


def _video_path_for_subtitle(group_path: Path, row: tuple) -> Path | None:
    _, has_video, video_path, selected_video_path = row
    if int(has_video or 0) != 1:
        return None
    raw = selected_video_path or video_path
    if not raw:
        return None
    path = Path(str(raw))
    return path if path.is_absolute() else group_path / path


def extract_voices(run_id: str, apply: bool = False, region: str = "cn") -> dict:
    """从取证组成片提取参考音色；apply=True 时上传并写入寒霜音频资产。"""
    if not _ffmpeg():
        return {"ok": False, "error": "找不到 ffmpeg"}
    if not _asr_ready():
        return {
            "ok": False,
            "error": (
                "本机未安装 faster-whisper，无法对齐台词时间戳。"
                "请在工作台环境安装 faster-whisper 与 av<16 后重试。"
            ),
        }
    if apply:
        processes = hanshuang._running_processes()
        if processes:
            return {
                "ok": False,
                "error": f"寒霜正在运行（{len(processes)} 个进程），入库前请先完全退出",
            }
    if not VOICE_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "已有补音色任务正在运行"}
    try:
        state = _read_state(run_id)
        if not state:
            return {"ok": False, "error": "流水线不存在"}
        group = state.get("voice_group") or {}
        if not group.get("id") or not group.get("path"):
            return {"ok": False, "error": "还没有创建音色取证组", "state": state}
        group_path = Path(group["path"])
        mapping = _read_json(_mapping_path(group_path))
        if not mapping.get("segments"):
            return {"ok": False, "error": "取证组缺少音色映射文件，请重新创建", "state": state}
        by_idx = {int(item["idx"]): item for item in mapping["segments"]}
        db_path = Path(hanshuang.DB_PATH)
        con = hanshuang._read_db(db_path)
        try:
            root_id = int(group.get("root_id") or mapping.get("root_id") or 0)
            existing = _audio_assets(con, root_id) if root_id else {}
            rows = con.execute(
                "select idx,has_generated_video,video_path,selected_video_path "
                "from subtitles where project_id=? order by idx",
                (group["id"],),
            ).fetchall()
        finally:
            con.close()
        clip_root = _run_dir(run_id) / "staging" / "voice_clips"
        transcript_root = _run_dir(run_id) / "staging" / "voice_transcripts"
        clip_root.mkdir(parents=True, exist_ok=True)
        transcript_root.mkdir(parents=True, exist_ok=True)
        results = []
        for row in rows:
            idx = int(row[0])
            target = by_idx.get(idx)
            if not target:
                continue
            video = _video_path_for_subtitle(group_path, row)
            if not video or not video.is_file():
                results.append(
                    {
                        "idx": idx,
                        "ok": False,
                        "error": "成片未就绪",
                        "voices": [],
                    }
                )
                continue
            wav = transcript_root / f"group_{group['id']}_{idx}.wav"
            _extract_wav(video, wav)
            segments = _transcribe_wav(
                wav, transcript_root / f"group_{group['id']}_{idx}.json"
            )
            extracted = []
            for voice_target in target.get("voices") or []:
                voice = str(voice_target.get("name") or "")
                expected = str(voice_target.get("text") or "")
                if not voice or voice in existing:
                    continue
                match, score = _best_transcript_match(segments, expected)
                if not match or score < 0.35:
                    extracted.append(
                        {
                            "voice": voice,
                            "ok": False,
                            "error": f"转写匹配过低（{score:.2f}）",
                            "score": score,
                        }
                    )
                    continue
                if not _meaningful_line(match.get("text") or ""):
                    extracted.append(
                        {
                            "voice": voice,
                            "ok": False,
                            "error": "匹配到语气词/无效短句",
                            "score": score,
                        }
                    )
                    continue
                out_path = clip_root / f"{_safe_name(voice)}_{idx}.mp3"
                try:
                    clip = _cut_reference_clip(
                        video,
                        float(match["start"]),
                        float(match["end"]),
                        out_path,
                    )
                    if not clip.get("valid_duration"):
                        extracted.append(
                            {
                                "voice": voice,
                                "ok": False,
                                "error": f"切片时长异常：{clip.get('duration')}s",
                                "score": score,
                            }
                        )
                        continue
                    clip.update(
                        {
                            "voice": voice,
                            "idx": idx,
                            "episode": target.get("episode"),
                            "speaker": voice_target.get("speaker"),
                            "expected": expected,
                            "matched_text": match.get("text"),
                            "match_score": score,
                        }
                    )
                    extracted.append({"ok": True, **clip})
                except Exception as exc:
                    extracted.append(
                        {
                            "voice": voice,
                            "ok": False,
                            "error": str(exc),
                            "score": score,
                        }
                    )
            results.append({"idx": idx, "ok": True, "video": str(video), "voices": extracted})
        best_by_voice = {}
        for result in results:
            for item in result.get("voices") or []:
                if not item.get("ok"):
                    continue
                voice = item["voice"]
                current = best_by_voice.get(voice)
                if current is None or (
                    item.get("match_score", 0),
                    -abs(item.get("duration", 0) - 3.4),
                ) > (
                    current.get("match_score", 0),
                    -abs(current.get("duration", 0) - 3.4),
                ):
                    best_by_voice[voice] = item
        selected = sorted(best_by_voice.values(), key=lambda item: item["voice"])
        imported = []
        if apply:
            backup = hanshuang.backup_database(db_path)
            if not backup.get("ok"):
                return {"ok": False, "error": backup.get("error"), "state": state}
            try:
                activate_code = hanshuang._activation_code()
                machine_id = hanshuang._device_machine_id(db_path)
            except Exception as exc:
                return {"ok": False, "error": f"本机上传凭据不可用：{exc}", "state": state}
            with hanshuang._ASSET_DB_WRITE_LOCK:
                con = hanshuang._read_db_write(db_path)
                try:
                    con.execute("BEGIN IMMEDIATE")
                    for item in selected:
                        clip_path = Path(item["path"])
                        uploaded = hanshuang._upload_one_asset(
                            clip_path,
                            item["voice"],
                            region,
                            root_id,
                            machine_id,
                            activate_code,
                            asset_type="Audio",
                        )
                        if uploaded.get("status") != "Active":
                            item["import_error"] = "云端状态不是 Active"
                            continue
                        con.execute(
                            "insert or replace into project_seedance_assets "
                            "(id,project_id,name,url,finaly_url,type,duration,status,"
                            "created_at,updated_at,region) values (?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                uploaded["asset_id"],
                                root_id,
                                item["voice"],
                                uploaded["url"],
                                f"asset://{uploaded['asset_id']}",
                                "audio",
                                item.get("duration") or 0,
                                "Active",
                                _iso_z(),
                                _iso_z(),
                                region,
                            ),
                        )
                        imported.append(
                            {
                                "voice": item["voice"],
                                "asset_id": uploaded["asset_id"],
                                "duration": item.get("duration"),
                                "path": item["path"],
                            }
                        )
                    con.commit()
                except Exception as exc:
                    con.rollback()
                    return {
                        "ok": False,
                        "error": f"音色写库失败，已回滚：{exc}",
                        "state": state,
                    }
                finally:
                    con.close()
        summary = (
            f"音色提取：从 {sum(1 for r in results if r.get('ok'))} 条成片提取，"
            f"去重后 {len(selected)} 个音色；入库 {len(imported)} 个"
        )
        if not apply:
            summary += "（当前只是试提取，未写寒霜）"
        elif imported:
            def updater(latest: dict) -> None:
                group_latest = latest.setdefault("voice_group", {})
                group_latest["extracted"] = int(group_latest.get("extracted") or 0) + len(imported)
                group_latest["last_extracted_at"] = _now()
                required = int((latest.get("voice_plan") or {}).get("voices_required") or 0)
                latest.setdefault("manual_stages", {})["voice"] = {
                    "status": "done" if required and group_latest["extracted"] >= required else "pending",
                    "note": (
                        f"已入库 {group_latest['extracted']}/{required} 个参考音色；"
                        f"本次 {len(imported)} 个"
                    ),
                    "at": _now(),
                }
                hanshuang._add_event(
                    latest,
                    summary,
                    kind="stage",
                    stdout=summary,
                    data={"voice_imported": len(imported)},
                )

            latest = hanshuang._merge_run_state(run_id, updater)
            state = latest or state
        return {
            "ok": bool(selected),
            "dry_run": not apply,
            "region": region,
            "checked_subtitles": len(results),
            "clips": selected,
            "imported": imported,
            "message": summary,
            "state": state,
        }
    finally:
        VOICE_LOCK.release()


def _pref(con: sqlite3.Connection, key: str, default: dict) -> dict:
    row = con.execute(
        "select value from user_preferences where key=?", (key,)
    ).fetchone()
    if not row:
        return dict(default)
    try:
        value = json.loads(row[0])
        return value if isinstance(value, dict) else dict(default)
    except Exception:
        return dict(default)


def _post_seedance(path: str, payload: dict, timeout: int = 180) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        SEEDANCE_API + path,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {raw[:500]}")
    if data.get("code") != 0:
        raise RuntimeError(data.get("message") or f"Seedance API code={data.get('code')}")
    return data.get("data") or {}


def _seedance_payload(
    state: dict,
    group_id: int,
    root_id: int,
    body: str,
    ratio: str = "16:9",
    resolution: str = "480p",
) -> tuple[dict, list[dict]]:
    con = hanshuang._read_db(Path(hanshuang.DB_PATH))
    try:
        model_settings = _pref(
            con,
            "model_settings",
            {"videoModel": "Seedance-2.0-fast", "videoDuration": -1},
        )
        seedance = _pref(
            con,
            "seedance_settings",
            {
                "dubbing": True,
                "aspectRatio": "16:9",
                "watermark": False,
                "resolution": "480p",
            },
        )
        assets = {}
        for row in con.execute(
            "select id,name,url,finaly_url,type,duration from project_seedance_assets "
            "where project_id=?",
            (root_id,),
        ):
            assets[row[0]] = {
                "id": row[0],
                "name": row[1],
                "url": row[2],
                "finaly_url": row[3],
                "type": row[4],
                "duration": row[5],
            }
    finally:
        con.close()
    refs = []
    seen = set()
    for match in re.finditer(r"\[@([^:\]]+):([^\]]+)\]", body or ""):
        asset_id, label = match.group(1), match.group(2)
        if asset_id in seen:
            continue
        seen.add(asset_id)
        refs.append({"id": asset_id, "label": label})
    content = []
    slot_by_id = {}
    counts = {"image": 0, "audio": 0, "video": 0}
    for ref in refs:
        asset = assets.get(ref["id"])
        if not asset:
            continue
        asset_type = asset.get("type") if asset.get("type") in counts else "image"
        asset_url = ""
        for candidate in (asset.get("url"), asset.get("finaly_url")):
            if candidate and str(candidate).startswith(("http://", "https://")):
                asset_url = str(candidate)
                break
        if not asset_url:
            continue
        counts[asset_type] += 1
        slot = {
            "image": f"【图片 {counts['image']}】",
            "audio": f"【音频 {counts['audio']}】",
            "video": f"【视频 {counts['video']}】",
        }[asset_type]
        slot_by_id[ref["id"]] = slot
        content.append(
            {
                "type": f"{asset_type}_url",
                f"{asset_type}_url": {"url": asset_url},
                "role": f"reference_{asset_type}",
            }
        )
    prompt = body or ""
    for asset_id, slot in slot_by_id.items():
        prompt = re.sub(
            r"\[@" + re.escape(asset_id) + r":[^\]]+\]",
            slot,
            prompt,
        )
    content.insert(0, {"type": "text", "text": prompt})
    model = str(model_settings.get("videoModel") or "Seedance-2.0-fast")
    duration = model_settings.get("videoDuration", -1)
    if duration is None:
        duration = -1
    payload = {
        "model": model,
        "content": content,
        "generateAudio": bool(seedance.get("dubbing", True)),
        "ratio": ratio or seedance.get("aspectRatio") or "16:9",
        "duration": duration,
        "watermark": bool(seedance.get("watermark", False)),
        "resolution": resolution or seedance.get("resolution") or "480p",
    }
    return payload, refs


def _find_group_subtitle(run_id: str, subtitle_idx: int | None = None) -> tuple[dict, dict, tuple]:
    state = _read_state(run_id)
    if not state:
        raise RuntimeError("流水线不存在")
    group = state.get("voice_group") or {}
    if not group.get("id"):
        raise RuntimeError("还没有创建音色取证组")
    con = hanshuang._read_db(Path(hanshuang.DB_PATH))
    try:
        row = con.execute(
            "select id,project_id,idx,video_description,generate_video_id,status,"
            "has_generated_video,video_path,selected_video_path "
            "from subtitles where project_id=? and (? is null or idx=?) "
            "order by idx limit 1",
            (group["id"], subtitle_idx, subtitle_idx),
        ).fetchone()
    finally:
        con.close()
    if not row:
        raise RuntimeError("取证组里没有找到目标分镜")
    return state, group, row


def generate_test_video(
    run_id: str,
    subtitle_idx: int = 1,
    ratio: str = "16:9",
    resolution: str = "480p",
    poll_seconds: int = 15,
    max_wait: int = 900,
    dry_run: bool = False,
) -> dict:
    """后台提交 Seedance 视频，轮询并下载到取证组。"""
    resolution = "480p"
    if not VOICE_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "已有补音色任务正在运行"}
    try:
        processes = hanshuang._running_processes()
        if processes and not dry_run:
            return {
                "ok": False,
                "error": f"寒霜正在运行（{len(processes)} 个进程），提交前请先完全退出",
            }
        state, group, row = _find_group_subtitle(run_id, subtitle_idx)
        group_id = int(group["id"])
        root_id = int(group.get("root_id") or 426)
        subtitle_id, _, idx, body, existing_task, _, has_video, video_path, selected_video_path = row
        if has_video and (selected_video_path or video_path):
            return {
                "ok": True,
                "already_generated": True,
                "subtitle_idx": idx,
                "video_path": selected_video_path or video_path,
                "state": state,
            }
        if existing_task:
            task_id = str(existing_task)
            payload = None
        else:
            payload, refs = _seedance_payload(
                state,
                group_id,
                root_id,
                body or "",
                ratio=ratio,
                resolution=resolution,
            )
            task_id = None
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "subtitle_idx": idx,
                "group_id": group_id,
                "payload_summary": {
                    "model": (payload or {}).get("model"),
                    "ratio": (payload or {}).get("ratio"),
                    "duration": (payload or {}).get("duration"),
                    "resolution": (payload or {}).get("resolution"),
                    "generateAudio": (payload or {}).get("generateAudio"),
                    "content_items": len((payload or {}).get("content") or []),
                },
                "state": state,
            }
        if task_id is None:
            payload["machine_id"] = hanshuang._device_machine_id(Path(hanshuang.DB_PATH))
            payload["activate_code"] = hanshuang._activation_code()
            payload["user_selected_quota_type"] = 0
            created = _post_seedance("/createSeeDanceTask", payload)
            task_id = str(created.get("id") or "")
            if not task_id:
                raise RuntimeError("Seedance 创建任务未返回 task id")
            _write_json(
                _run_dir(run_id) / "staging" / "voice_pending_task.json",
                {
                    "task_id": task_id,
                    "group_id": group_id,
                    "subtitle_idx": idx,
                    "model": payload.get("model"),
                    "resolution": "480p",
                    "created_at": _now(),
                },
            )
            backup = hanshuang.backup_database(Path(hanshuang.DB_PATH))
            if not backup.get("ok"):
                return {
                    "ok": False,
                    "error": backup.get("error"),
                    "task_id": task_id,
                    "state": state,
                }
            con = hanshuang._read_db_write(Path(hanshuang.DB_PATH))
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    "update subtitles set generate_video_id=?, status=3, "
                    "video_generate_error=NULL where id=?",
                    (task_id, subtitle_id),
                )
                con.execute(
                    "insert or replace into seedance_history "
                    "(task_id,project_id,subtitle_index,model,prompt,ratio,duration,status,"
                    "video_url,video_local_path,error_message,created_at,updated_at) "
                    "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        task_id,
                        group_id,
                        idx,
                        payload.get("model"),
                        body or "",
                        payload.get("ratio"),
                        payload.get("duration"),
                        "pending",
                        None,
                        None,
                        None,
                        _now(),
                        _now(),
                    ),
                )
                con.commit()
            except Exception as exc:
                con.rollback()
                return {"ok": False, "error": f"任务已提交但写状态失败：{exc}", "task_id": task_id}
            finally:
                con.close()
        deadline = time.time() + max(1, max_wait)
        last_status = None
        last_error = None
        video_url = None
        while time.time() < deadline:
            status_data = _post_seedance(
                "/getSeeDanceTaskStatus",
                {
                    "taskId": task_id,
                    "machine_id": hanshuang._device_machine_id(Path(hanshuang.DB_PATH)),
                    "activate_code": hanshuang._activation_code(),
                },
            )
            last_status = str(status_data.get("status") or "unknown")
            last_error = status_data.get("message") or status_data.get("error_record")
            video_url = (
                status_data.get("videoUrl")
                or status_data.get("video_url")
                or status_data.get("url")
            )
            content = status_data.get("content")
            if not video_url and isinstance(content, dict):
                video_url = (
                    content.get("video_url")
                    or content.get("videoUrl")
                    or content.get("url")
                )
            if not video_url and isinstance(content, list) and content:
                first = content[0] if isinstance(content[0], dict) else {}
                video_url = (
                    first.get("video_url")
                    or first.get("videoUrl")
                    or first.get("url")
                )
            if video_url:
                break
            if last_status in ("failed", "error", "canceled", "cancelled"):
                break
            time.sleep(max(5, poll_seconds))
        if not video_url:
            con = hanshuang._read_db_write(Path(hanshuang.DB_PATH))
            try:
                con.execute(
                    "update subtitles set status=5, video_generate_error=? where id=?",
                    (last_error or f"Seedance {last_status}", subtitle_id),
                )
                con.execute(
                    "update seedance_history set status=?, error_message=?, updated_at=? "
                    "where task_id=?",
                    ("failed", last_error or f"Seedance {last_status}", _now(), task_id),
                )
                con.commit()
            finally:
                con.close()
            return {
                "ok": False,
                "task_id": task_id,
                "status": last_status,
                "error": last_error or "视频生成未返回地址",
                "state": state,
            }
        group_path = Path(group["path"])
        video_dir = group_path / "视频"
        video_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{idx}_{int(time.time() * 1000)}.mp4"
        target = video_dir / filename
        urllib.request.urlretrieve(video_url, target)
        relative = f"视频/{filename}"
        now = _now()
        con = hanshuang._read_db_write(Path(hanshuang.DB_PATH))
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "update subtitles set has_generated_video=1, video_path=?, "
                "selected_video_path=?, original_video_url=?, video_generate_error=NULL, "
                "status=4, video_paths=? where id=?",
                (
                    relative,
                    relative,
                    video_url,
                    json.dumps(
                        [{"path": relative, "taskId": task_id, "type": "seedance"}],
                        ensure_ascii=False,
                    ),
                    subtitle_id,
                ),
            )
            con.execute(
                "update projects set video_count=coalesce(video_count,0)+1, "
                "updated_at=? where id=?",
                (now, group_id),
            )
            con.execute(
                "update seedance_history set status='completed', video_url=?, "
                "video_local_path=?, error_message=NULL, updated_at=? where task_id=?",
                (video_url, relative, now, task_id),
            )
            con.commit()
        except Exception as exc:
            con.rollback()
            return {"ok": False, "task_id": task_id, "error": f"成片下载但写库失败：{exc}"}
        finally:
            con.close()
        latest = hanshuang._merge_run_state(
            run_id,
            lambda latest: latest.setdefault("voice_group", {}).update(
                {
                    "generated": 1,
                    "remaining": 0,
                    "ready_subtitles": [idx],
                    "last_video": relative,
                    "last_task_id": task_id,
                }
            ),
        )
        return {
            "ok": True,
            "task_id": task_id,
            "subtitle_idx": idx,
            "video_path": relative,
            "video_url": video_url,
            "message": "Seedance 视频生成完成并已下载到取证组",
            "state": latest or state,
        }
    finally:
        VOICE_LOCK.release()
