# -*- coding: utf-8 -*-
"""run → project_id 关联迁移（M1 承重墙）。

把存量流水线 run 和项目卡对上，规则（架构文档 12.3）：
  1. run.drama 与项目卡 name 完全一致 → 回填 project_id
  2. 匹配不上且是真实剧（产物目录存在且 >100 文件）→ 反建项目卡
     （visibility=team 过渡，owner=全局 owner），再回填
  3. 其余（测试脏数据）→ 标 project_id=""，归全局 owner/admin 专属

幂等：跑多次结果一致（已有关联的跳过；已存在的项目卡不重建）。
写盘：projects.json 走 projects.save_projects（原子写 + .bak）；
     run state 走 pipeline._save（staging + 原子写，同一纪律）。

用法：
    py -3.12 tools/migrate_run_project.py            # 实际执行
    py -3.12 tools/migrate_run_project.py --dry-run  # 只看计划不动数据
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "workflow_console"))

import pipeline  # noqa: E402
import projects  # noqa: E402

REAL_DRAMA_FILE_THRESHOLD = 100  # 产物文件数超过这个数才算「真实剧」


def _safe_name(name: str) -> str:
    import re

    return re.sub(r"[^\w一-鿿]+", "_", name)[:40].strip("_")


def _global_owner_id() -> str:
    """全局 owner 的 user_id，反建的项目卡归他（老板）。"""
    accounts_file = ROOT / "workflow_console" / "data" / "accounts.json"
    try:
        store = json.loads(accounts_file.read_text(encoding="utf-8"))
        for user in store.get("users") or []:
            if user.get("role") == "owner":
                return str(user.get("id") or "")
    except Exception:
        pass
    return ""


def main() -> int:
    dry = "--dry-run" in sys.argv

    projects_list = projects.load_projects()
    by_name = {p.get("name"): p for p in projects_list}
    runs = pipeline.list_runs(50)

    created: list[str] = []
    linked: list[str] = []
    unlinked: list[str] = []

    # 第一遍：勘察（不动数据）
    plan: list[tuple[dict, str]] = []  # (state, project_id)
    for run in runs:
        rid, drama = run["id"], run.get("drama") or ""
        state = pipeline._load(rid)
        if not state:
            continue
        if state.get("project_id"):
            continue  # 已关联，跳过（幂等）

        card = by_name.get(drama)
        if card:
            plan.append((state, card["id"]))
            linked.append(f"{drama} → 已有项目卡 {card['id']}")
            continue

        # 匹配不上：算产物规模
        sb_dir = Path((state.get("paths") or {}).get("storyboard_dir") or "")
        n_files = sum(1 for _ in sb_dir.rglob("*")) if sb_dir.exists() else 0
        if n_files > REAL_DRAMA_FILE_THRESHOLD:
            plan.append((state, "__create__"))
            created.append(f"{drama}（{n_files} 个产物文件）→ 反建项目卡")
        else:
            unlinked.append(f"{drama}（{n_files} 个文件，测试脏数据）")

    print("== 迁移计划 ==")
    for line in linked:
        print("  关联:", line)
    for line in created:
        print("  反建:", line)
    for line in unlinked:
        print("  未关联:", line)

    if dry:
        print("\n(dry-run，未改动任何数据)")
        return 0

    print()
    # 第二遍：执行
    for state, pid in plan:
        if pid == "__create__":
            drama = state["drama"]
            result = projects.create_project(
                drama, state.get("style") or "real",
                owner_id=_global_owner_id(), visibility="team",
            )
            if not result.get("ok"):
                print(f"  !! 反建失败（{drama}）：{result.get('error')}，跳过该 run")
                continue
            pid = result["project"]["id"]
            print(f"  反建项目卡：{drama} → {pid}")
        state["project_id"] = pid
        pipeline._save(state)
        print(f"  关联 run {state['id']} → {pid}")

    projects.save_projects(projects.load_projects())
    print(f"\n完成：关联 {len(linked)}、反建 {len(created)}、未关联 {len(unlinked)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
