#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目权限闸覆盖检查：哪些接口带 run_id 却没被项目闸拦住。

为什么需要这个
--------------
2026-11-27 做项目级协同（M1）时，全组讨论出一个共识：闸要「一把闸 + 前缀表」，
不能逐个接口加判断（143 个路由，逐个人工核对必漏）。

但「前缀表有没有漏」这件事本身，靠人眼看 143 个 `parsed.path ==` 是核不准的。
当天就真出过：
  - 定稿写「风格域 M1 豁免，前缀表里不放 /api/style/」，
    理由是「风格域的 id 是 style_id 不是 run_id」。
    实际核代码：`/api/style?id=` 和 `/api/style/file?id=` 传的就是 **run_id**，
    `pipeline.style_file_path(run_id, name)` 直接按 run_id 找那个 run 的垫图目录。
    豁免整个前缀 = 拿到别人的 run_id 就能读走他的风格垫图，还带 3 个写接口。
  - `/api/projects/open` 按 project_id 打开资源管理器目录，不在任何前缀下。

所以做成工具：从 server.py 里**自动提取**路由和它们的取 id 方式，
再和前缀表比对，列出「带 run_id 但不在闸内」的接口。人不用记，跑一遍就知道。

用法：

    py -3.12 tools/check_project_gate.py            # 检查
    py -3.12 tools/check_project_gate.py --list     # 打印全部路由分类

退出码：0 没有漏网；1 有带 id 的接口在闸外（M1 前也会报，那是待办清单）。

注意：M1 闸还没装时（server.py 里没有 PROJECT_SCOPED_PREFIXES），
这个工具报「闸未安装」，并把待覆盖清单打出来——那是 M1 的施工清单，不是失败。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "workflow_console" / "server.py"

# 路由取 id 的方式
ID_RUN = "run_id"
ID_PROJECT = "project_id"
ID_STYLE = "style_id"
ID_OTHER = "other"
ID_NONE = "none"

# 取 id 的代码特征
RUN_PATTERNS = (
    r'query\.get\(\s*["\']id["\']\s*\)',       # ?id=<run_id>
    r'payload\.get\(\s*["\']id["\']',
    r'payload\.get\(\s*["\']run_id["\']',
)
PROJECT_PATTERNS = (
    r'payload\.get\(\s*["\']project_id["\']',
    r'query\.get\(\s*["\']pid["\']',
    r'payload\.get\(\s*["\']pid["\']',
)

# 判定一个路由「靠什么 id 取数据」时往后看多少行。
# 取 14 行：路由体的取 id 代码几乎都在开头，看太远会把下个路由的代码算进来（误报）。
LOOKAHEAD = 14

# 明确是全局域、不需要项目闸的路由（账号/团队/系统/模型注册这类）。
# 前缀表按域挂，这些域整体豁免；写在这里是为了让检查结果只留真正要处理的。
GLOBAL_DOMAINS = (
    "/api/account/", "/api/team/", "/api/health", "/api/cloud/",
    "/api/meta", "/api/capabilities", "/api/config", "/api/status",
    "/api/agent/", "/api/device/", "/api/knowledge", "/api/update",
    "/api/discovery", "/api/login", "/api/logout", "/api/bootstrap",
)

# 返回「列表」的接口：不带 id，但必须按用户可见项目过滤。
# 这类最容易被漏掉——它没有 run_id，过闸那套检查看不见它，
# 但它一次性把全部项目名/集数/状态吐出来（API 15:37 报的就是这种）。
LIST_ROUTES = (
    "/api/projects",       # 项目清单
    "/api/pipeline/runs",  # run 清单
)


def extract_routes(source: str) -> list[dict]:
    """抽出所有 `parsed.path == "/api/..."` 路由及其 id 类型。

    每个路由的「身体」= 从它自己那行，到**下一个路由那行之前**为止。
    不能固定看 N 行：两个路由挨得近时会看到下个路由的代码，
    把 `/api/projects/open`（project_id）误判成 run_id——第一版就这么错过。
    """
    lines = source.splitlines()
    starts = []
    for index, line in enumerate(lines):
        match = re.search(r'parsed\.path\s*==\s*"(/api/[^"]*)"', line)
        if match:
            starts.append((index, match.group(1)))

    routes = []
    for position, (index, path) in enumerate(starts):
        # 下一个路由的行号；最后一个看到文件末尾（但封顶 40 行，避免把别的方法算进来）
        next_index = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        end = min(next_index, index + 40)
        body = "\n".join(lines[index:end])

        run_hit = any(re.search(p, body) for p in RUN_PATTERNS)
        proj_hit = any(re.search(p, body) for p in PROJECT_PATTERNS)

        if proj_hit and not run_hit:
            id_kind = ID_PROJECT
        elif proj_hit and run_hit:
            # 两种都出现：看哪个先出现，先出现的那个是主键
            first_run = min(
                (m.start() for p in RUN_PATTERNS for m in re.finditer(p, body)),
                default=10 ** 9,
            )
            first_proj = min(
                (m.start() for p in PROJECT_PATTERNS for m in re.finditer(p, body)),
                default=10 ** 9,
            )
            id_kind = ID_PROJECT if first_proj < first_run else ID_RUN
        elif run_hit:
            id_kind = ID_RUN
        elif re.search(r'["\']style_id["\']', body):
            id_kind = ID_STYLE
        elif re.search(r'(query|payload)\.get\(\s*["\']name["\']', body):
            id_kind = ID_OTHER
        else:
            id_kind = ID_NONE

        routes.append({"line": index + 1, "path": path, "id": id_kind})
    return routes


def extract_prefixes(source: str) -> tuple[tuple[str, ...], str]:
    """从 server.py 里读前缀表。没装就返回空。"""
    match = re.search(
        r"PROJECT_SCOPED_PREFIXES\s*=\s*\(([^)]*)\)", source, re.S
    )
    if not match:
        return (), "server.py 里没有 PROJECT_SCOPED_PREFIXES"
    prefixes = tuple(re.findall(r'"(/api/[^"]*)"', match.group(1)))
    return prefixes, f"从 server.py 读到 {len(prefixes)} 条前缀"


def covered(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path.startswith(p) for p in prefixes)


def is_global(path: str) -> bool:
    return any(path.startswith(p) for p in GLOBAL_DOMAINS)


def check_project_cards() -> list[str]:
    """项目卡数据健康：paths 为空会让统计数成「当前目录」。

    不 import projects（避免把 config 的路径副作用带进来），直接读 JSON。
    只报问题，不改数据——数据修复是 projects.py 主人的事。
    """
    import json

    card_file = ROOT / "workflow_console" / "projects.json"
    if not card_file.is_file():
        return []
    try:
        cards = json.loads(card_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"projects.json 读不了：{exc}"]
    if not isinstance(cards, list):
        return ["projects.json 不是列表"]

    problems = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        name = card.get("name") or card.get("id") or "(无名)"
        paths = card.get("paths") or {}
        filled = {
            key: str(value)
            for key, value in paths.items()
            if value and Path(str(value)).is_dir()
        }
        if not filled:
            problems.append(
                f"{name}：paths 里没有一个有效目录 → 统计会数成当前目录（假数字）"
            )
            continue
        # 有路径但缺关键的几项：不算错，提醒一下
        missing = [
            key
            for key in ("script_dir", "asset_dir", "storyboard_dir")
            if key not in filled
        ]
        if missing:
            problems.append(f"{name}：缺 {', '.join(missing)}（统计会是 0）")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="打印全部路由分类")
    args = parser.parse_args()

    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not SERVER.is_file():
        print(f"找不到 {SERVER}")
        return 2

    source = SERVER.read_text(encoding="utf-8")
    routes = extract_routes(source)
    prefixes, prefix_note = extract_prefixes(source)

    print(f"server.py 路由 {len(routes)} 个（去重后 {len({r['path'] for r in routes})} 个）")
    print(f"前缀表：{prefix_note}")

    counts = {}
    for route in routes:
        counts[route["id"]] = counts.get(route["id"], 0) + 1
    print("按取 id 方式：" + "，".join(f"{k}={v}" for k, v in sorted(counts.items())))

    # 需要过闸的：靠 run_id 或 project_id 取数据、且不属于全局域
    needs_gate = [
        r for r in routes
        if r["id"] in (ID_RUN, ID_PROJECT) and not is_global(r["path"])
    ]
    uniq_needs = {}
    for route in needs_gate:
        uniq_needs.setdefault(route["path"], route)

    globals_skipped = {
        r["path"] for r in routes
        if r["id"] in (ID_RUN, ID_PROJECT) and is_global(r["path"])
    }

    if args.list:
        print("\n--- 全部路由 ---")
        for route in routes:
            print(f"  L{route['line']:<6} {route['id']:<11} {route['path']}")

    print()
    if globals_skipped:
        print(f"（另有 {len(globals_skipped)} 个全局域接口带 id，按设计豁免："
              f"{', '.join(sorted(globals_skipped)[:4])}{' …' if len(globals_skipped) > 4 else ''}）\n")

    # 第二类：列表接口。没有 id，过闸那套检查看不见，但会一次吐出全部项目。
    list_routes = [r for r in routes if r["path"] in LIST_ROUTES]
    if list_routes:
        print(f"列表接口 {len(list_routes)} 个（不带 id，但必须按可见项目过滤）：")
        for route in list_routes:
            body = "\n".join(
                source.splitlines()[route["line"] - 1: route["line"] + 12]
            )
            filtered = bool(re.search(r"for_\(|visible_projects|actor|filter", body))
            mark = "已过滤" if filtered else "!! 未过滤（会吐出全部项目）"
            print(f"   L{route['line']:<6} {route['path']:<24} {mark}")
        print()

    # 第三类：项目卡自己的数据健康。项目卡 paths 为空时，
    # project_summary 里的 Path("") 会等于当前目录，数出「当前目录的文件数」，
    # 老板看到四个一模一样的假数字（2026-11-27 反建项目卡时真发生过）。
    card_problems = check_project_cards()
    if card_problems:
        print(f"!! 项目卡数据有问题（{len(card_problems)} 个）：")
        for line in card_problems:
            print(f"   {line}")
        print()

    if not prefixes:
        print("!! 闸还没安装（M1 未落地）。下面是 M1 必须覆盖的清单：")
        by_prefix = {}
        for path, route in sorted(uniq_needs.items()):
            top = "/".join(path.split("/")[:3]) + "/"
            by_prefix.setdefault(top, []).append(path)
        for top in sorted(by_prefix):
            print(f"\n  {top}  （{len(by_prefix[top])} 个）")
            for path in by_prefix[top]:
                print(f"      {path}")
        print(f"\n合计 {len(uniq_needs)} 个接口需要过闸。")
        return 0

    leaks = [r for p, r in uniq_needs.items() if not covered(p, prefixes)]
    print(f"需要过闸的接口：{len(uniq_needs)} 个")
    print(f"前缀表覆盖：{len(uniq_needs) - len(leaks)} 个")

    # 单独盯一类：按 project_id 的接口如果不在前缀表里，是最隐蔽的漏。
    # 因为它们在「不在前缀表就放行」这一步就被放掉了，后面根本走不到 project_org 判定。
    proj_leaks = [r for p, r in uniq_needs.items()
                  if r["id"] == ID_PROJECT and not covered(p, prefixes)]
    if proj_leaks:
        print(f"\n!! 特别注意：{len(proj_leaks)} 个按 project_id 的接口不在前缀表里")
        print("   （这类最隐蔽——「不在前缀表就放行」，压根走不到项目判定）")
        for route in sorted(proj_leaks, key=lambda r: r["path"]):
            print(f"   L{route['line']:<6} {route['path']}")

    if not leaks:
        print("\n闸覆盖检查：没有漏网 OK")
        return 0

    print(f"\n!! 有 {len(leaks)} 个接口带 run_id/project_id 但不在闸内（越权口）：")
    for route in sorted(leaks, key=lambda r: r["path"]):
        print(f"   L{route['line']:<6} [{route['id']}] {route['path']}")
    print(
        "\n这些接口只要拿到别人的 run_id 就能读/写那个项目的数据，"
        "项目列表过滤得再干净也挡不住。"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
