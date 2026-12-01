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
import os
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
    # 归一化函数：server.pipeline_run_id(payload) 取的就是 run id，
    # 只是把「缺键 / null / 空白」统一成空串。少了这条，改成调函数的接口
    # 会被扫成「不带 id」而漏出闸门检查（本意不是放宽，是别漏看）。
    r'pipeline_run_id\(\s*payload\s*\)',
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


def _method_body(lines: list[str], name: str) -> str:
    """取一个方法的函数体：从它那行到下一个同级（4 空格缩进）def 之前。

    固定字符/行数窗口会跨进下一个方法，导致「闸挂在哪个方法上」判错——
    2026-11-27 第一版就这么把 require_cloud_auth 认成了项目闸。
    """
    index = next(
        (i for i, line in enumerate(lines) if line.strip().startswith(f"def {name}")),
        None,
    )
    if index is None:
        return ""
    end = index + 1
    while end < len(lines) and not re.match(r"^    def ", lines[end]):
        end += 1
    return "\n".join(lines[index:end])


def find_gate_functions(source: str) -> list[str]:
    """找所有项目闸函数名（函数体里调了 project_org.require 的）。

    支持两种实现：前缀表式、按 id 查 run 式。
    CodeBuddy 的实现不叫 require_project_access，叫 gate_run_by_query；
    换名字就漏检的话，这个工具等于摆设。所以按「函数体里调了 project_org.require」
    来认，而不是按名字。函数体按 def 边界截取，不能用固定窗口。
    """
    lines = source.splitlines()
    found = []
    for line in lines:
        match = re.match(r"    def (\w+)\(self[^)]*\)\s*->\s*bool:", line)
        if not match:
            continue
        name = match.group(1)
        body = _method_body(lines, name)
        if "project_org.require" in body or "ProjectAccessError" in body:
            found.append(name)
    return found


def gate_coverage(source: str) -> dict:
    """闸挂在哪几个 HTTP 方法上，读不读 POST body。

    2026-11-27 真踩过：闸只挂在 do_GET，do_POST 一行没挂。
    结果 GET 被拦（404 项目不存在），POST 用 body 里的 run_id 直接拿到数据：
        POST /api/voice/status {"id": "<别人的run>"} -> 200 + 完整 state
    66 个接口从 POST body 取 id，等于大半个后端裸奔。

    还有一类更隐蔽：定义了闸函数（project_gate）但**一处都没调用**——
    看起来「有闸」，实际没人用。
    """
    gates = find_gate_functions(source)
    lines = source.splitlines()

    # 一层间接：调用了闸函数的方法也算闸（gate_by_id 调 project_gate 这种）。
    # 只看直接调用会漏掉真正的入口方法。
    all_methods = [
        m.group(1) for m in (re.match(r"    def (\w+)\(", line) for line in lines) if m
    ]
    indirect = []
    for name in all_methods:
        if name in gates:
            continue
        body = _method_body(lines, name)
        if any(f"self.{gate}(" in body for gate in gates):
            indirect.append(name)
    entry_gates = list(gates) + indirect

    info = {
        "gates": gates,
        "entry_gates": entry_gates,
        "gate": gates[0] if gates else None,
        "get": False,
        "post": False,
        "reads_body": False,
        "body_route_count": 0,
        "unused": [],
    }

    for method in ("do_GET", "do_POST"):
        body = _method_body(lines, method)
        for gate in entry_gates:
            if f"self.{gate}(" in body:
                info["get" if method == "do_GET" else "post"] = True
                if method == "do_POST":
                    info["gate"] = gate

    # 读不读 body：看闸函数自己和它的间接入口
    for gate in entry_gates:
        gate_body = _method_body(lines, gate)
        if re.search(r"read_json_body|self\._payload|self\.body_cache", gate_body):
            info["reads_body"] = True
            break

    # 定义了但全代码里没有调用点（除了定义那一行）的闸函数
    for gate in gates:
        calls = [line for line in lines if re.search(rf"self\.{gate}\(", line)]
        if not calls:
            info["unused"].append(gate)

    # 数一下有多少路由从 body 取 id（这些接口如果闸不读 body，就全漏）
    starts = []
    for index, line in enumerate(lines):
        match = re.search(r'parsed\.path\s*==\s*"(/api/[^"]*)"', line)
        if match:
            starts.append((index, match.group(1)))
    count = 0
    for position, (index, _path) in enumerate(starts):
        nxt = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        body = "\n".join(lines[index:min(nxt, index + 40)])
        if "read_json_body" in body and re.search(
            r'payload\.get\(\s*["\'](id|run_id|project_id)["\']', body
        ):
            count += 1
    info["body_route_count"] = count
    return info


def covered(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path.startswith(p) for p in prefixes)


def is_global(path: str) -> bool:
    return any(path.startswith(p) for p in GLOBAL_DOMAINS)


def check_name_as_key() -> list[str]:
    """项目名被当成关联键的地方。

    老板 2026-11-27 16:20：「每个项目就是一个短剧名」——方向对，但项目名
    一旦同时承担「显示名」和「关联键」两个职责，老板想改个好看的名字就会断。
    实测（临时副本改名「听懂动物语言」，run 里的 drama 不变）：
      - srt_check.py:41   精确匹配 name == ctx.drama  → 找不到，拿不到成片目录
      - zizi.py:64        精确匹配 name == name       → 找不到，字字动画连不上项目
      - delivery_pack.py  模糊匹配（最长包含）        → 碰巧还能找到，
        但改成短名（如「听懂」）而另一部剧也含这两个字时会串到错的剧——
        发布索引把别人的数据列出来，比找不到更糟。

    这里只报位置，不改代码（executors/ 和 zizi.py 都有主）。
    等关联改成按 project_id 之后，这份清单应该清空。
    """
    targets = (
        "workflow_console/executors/srt_check.py",
        "workflow_console/executors/delivery_pack.py",
        "workflow_console/executors/release.py",
        "workflow_console/zizi.py",
    )
    hits = []
    for rel in targets:
        path = ROOT / rel.replace("/", os.sep)
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for number, line in enumerate(lines, 1):
            exact = re.search(r'get\(\s*["\']name["\']\s*\)\s*==|==\s*ctx\.drama', line)
            fuzzy = "_find_project(" in line and "def " not in line
            if exact:
                hits.append(f"{rel}:{number}  精确匹配项目名（改名即断）")
            elif fuzzy:
                hits.append(f"{rel}:{number}  按名字模糊匹配（改名可能串剧）")
    return hits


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
    coverage = gate_coverage(source)

    print(f"server.py 路由 {len(routes)} 个（去重后 {len({r['path'] for r in routes})} 个）")
    print(f"前缀表：{prefix_note}")

    # 闸挂载情况：这是 2026-11-27 出过真漏洞的地方（只挂 GET，POST 裸奔）
    if coverage["gates"]:
        print(f"闸函数：{', '.join(coverage['gates'])}")
        print(
            "  挂载：do_GET=%s  do_POST=%s  读 POST body=%s"
            % (
                "是" if coverage["get"] else "**否**",
                "是" if coverage["post"] else "**否**",
                "是" if coverage["reads_body"] else "**否**",
            )
        )
        print(f"  从 POST body 取 id 的接口：{coverage['body_route_count']} 个")
        if coverage["unused"]:
            print(f"  !! 定义了但一处没调用：{', '.join(coverage['unused'])}（有闸没人用）")
    else:
        print("闸函数：未找到（没有函数调 project_org.require）")
    print()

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

    # 项目名被当关联键：老板想改项目名时会断，列出来给负责的人
    name_hits = check_name_as_key()
    if name_hits:
        print(f"项目名被当成关联键的地方（{len(name_hits)} 处，改名会断）：")
        for line in name_hits:
            print(f"   {line}")
        print("   改成按 run 的 project_id 关联后，这份清单才会清空。\n")

    # 闸是否真在守东西。两种实现（前缀表 / 按 id 查 run）都认，
    # 但必须同时满足：挂到 do_POST + 读 body（66 个接口从 body 取 id）。
    gate_installed = bool(coverage["gates"] and (coverage["get"] or coverage["post"]))
    gate_problems = []
    if gate_installed:
        if not coverage["post"]:
            gate_problems.append(
                f"闸只挂在 do_GET，do_POST 没挂 —— "
                f"{coverage['body_route_count']} 个接口从 POST body 取 id，全部绕过"
            )
        if not coverage["reads_body"]:
            gate_problems.append(
                "闸不读 POST body —— body 里的 id/run_id 判不到"
            )
    for name in coverage.get("unused") or []:
        gate_problems.append(f"{name} 定义了但一处没调用（有闸没人用）")

    if not gate_installed:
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

    if gate_problems:
        print(f"!! 闸挂了但漏了口（{len(gate_problems)} 处）：")
        for line in gate_problems:
            print(f"   {line}")
        print()

    if not prefixes:
        # 闸不是前缀表实现（比如按 id 查 run），覆盖检查改看闸函数本身
        print("需要过闸的接口：%d 个" % len(uniq_needs))
        print("（闸不是前缀表实现，逐接口覆盖由闸函数运行时判定；此处只查挂载完整性）")
        if gate_problems:
            return 1
        print("\n闸挂载检查：GET/POST 都挂了 OK")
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
