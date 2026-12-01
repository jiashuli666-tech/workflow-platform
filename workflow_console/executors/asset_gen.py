# -*- coding: utf-8 -*-
"""「生图」工序执行器。

包的是 `pipeline.asset_gen_generate()`——把资产清单里的角色/场景/道具
逐张提交给字字动画出图。8766 端口 2026-12-01 已腾出来（剪映 gateway 挪到 8767），
但字字动画要开着才有用，所以第一步永远是 `zizi.probe()`。

两类失败要分开报，不合并成「字字未启动」：

    reason=down        字字没开 → 让人去打开
    reason=occupied    8766 被别的程序占了 → 让人去查端口
    reason=bad-response  接口返回不对 → 把原文贴出来

安全口径：
- 不勾「写入」（apply）时只出计划：报清楚有多少实体、队列多长，不提交任务；
- 提交由 `asset_gen_generate` 自己做，这个执行器不加参数、不改它的行为；
- 跑完不自动完成工序。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import register
from .base import RunContext, fail, ok

import zizi

# 清单里逐个算 sha256 的文本类文件（json/csv/txt），图片只记大小和时间
_HASH_SUFFIXES = {".json", ".csv", ".txt", ".md"}
_MAX_FILES = 20000


def _backup_dir(run_id: str) -> Path:
    import pipeline

    stamp = time.strftime("%Y%m%d_%H%M%S")
    return pipeline.RUNS_ROOT / run_id / "staging" / f"asset_gen_backup_{stamp}"


def snapshot_assets(ctx: RunContext) -> dict:
    """写入前给资产目录拍一份「改动前清单」。

    为什么不拷全量：02_资产库 一部剧几百张图、上 GB，点一次按钮就拷贝太重，
    而且会跟寒霜侧的写库撞车。这里只记录「改动前有哪些文件、多大、什么时候改的」，
    文本类再记 sha256。出问题能立刻答出「哪几张图被换了 / 少了」，要整目录回滚
    仍然走人工全量拷贝。

    清单落在 run 的 staging 下（不进项目目录），失败不影响生图。
    """
    base = ctx.path("asset_dir")
    if not base or not base.is_dir():
        return {"ok": False, "reason": "没有资产目录可记录", "path": ""}

    target = _backup_dir(ctx.run_id)
    try:
        target.mkdir(parents=True, exist_ok=True)
        files = []
        for item in sorted(base.rglob("*")):
            if len(files) >= _MAX_FILES:
                break
            if not item.is_file():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            entry = {
                "rel": str(item.relative_to(base)),
                "bytes": stat.st_size,
                "mtime": int(stat.st_mtime),
            }
            if item.suffix.lower() in _HASH_SUFFIXES:
                try:
                    entry["sha256"] = hashlib.sha256(item.read_bytes()).hexdigest()
                except OSError:
                    pass
            files.append(entry)
        manifest = {
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "asset_dir": str(base),
            "drama": ctx.drama,
            "run_id": ctx.run_id,
            "count": len(files),
            "files": files,
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"写不了改动前清单：{exc}", "path": str(target)}
    return {"ok": True, "path": str(target), "count": len(files), "reason": ""}


@register("asset_gen", "生资产")
def run(ctx: RunContext) -> dict:
    health = zizi.probe()
    if not health.get("ok"):
        # probe 的 error 已经分清了「没启动 / 端口被占 / 返回不对」，原样透传
        return fail(health.get("error") or "字字动画服务不可用", reason=health.get("reason"))

    import pipeline

    state = pipeline.asset_gen_state(ctx.run_id)
    if not state.get("ok"):
        return fail(str(state.get("error") or "读不到生图状态"))

    result = state.get("result") or {}
    counts = result.get("entity_counts") or {}
    queue = result.get("queue") or []
    plan = {
        "entity_counts": counts,
        "queue": len(queue),
        "stage": state.get("stage") or "",
    }

    if not ctx.options.get("apply"):
        total = sum(int(v) for v in counts.values()) if counts else 0
        return ok(
            message=(
                f"生图前置检查通过（字字在线）。待生成实体 {total} 个、队列 {len(queue)} 条；"
                "未勾选「写入」，不提交任务。"
            ),
            plan=plan,
        )

    # 写入前先拍「改动前清单」：真出图会往资产目录写文件，
    # 没有这份清单，事后没人说得清哪几张被换掉/删掉了。
    backup = snapshot_assets(ctx)

    out = pipeline.asset_gen_generate(ctx.run_id)
    if not out.get("ok"):
        return fail(
            str(out.get("error") or "提交生图任务失败"),
            raw=out,
            plan=plan,
            backup=backup,
        )
    submitted = out.get("submitted") or out.get("jobs") or out.get("count")
    backup_note = (
        f"改动前清单：{backup['count']} 个文件 → {backup['path']}"
        if backup.get("ok")
        else f"改动前清单没拍成（{backup.get('reason')}），提交仍然执行了"
    )
    return {
        **out,
        "plan": plan,
        "backup": backup,
        "message": "已提交生图任务"
        + (f"（{submitted} 张）" if submitted else "")
        + "。出图进度在「生图」面板里看。" + backup_note,
    }
