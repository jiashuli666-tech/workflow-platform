"""界面结构契约：app.js / index.html / style.css 之间的引用不能悄悄丢。

背景：style.css 有 7500+ 行，其中 6 组新 UI 类（env-check / team / pm / project-collab /
executor / security-banner）是功能的一部分，不是纯装饰。任何"整文件重写 / 格式化 /
大段重排"都会让它们静默消失，界面表现是"按钮变回浏览器默认样式"，而测试和冒烟全绿。

这个工具只做一件事：把当前的引用关系快照下来，以后一键比对少没少。

    py -3.12 tools/ui_contract.py snapshot          # 建立/更新基线（会覆盖）
    py -3.12 tools/ui_contract.py check             # 比对，少了就退出码 1
    py -3.12 tools/ui_contract.py check --css X --html Y   # 对指定文件比对（验证工具本身用）

它不读生产数据、不写数据文件、不 import 任何业务模块。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "workflow_console" / "web"
DEFAULT_BASELINE = ROOT / "docs" / "ui_dom_contract.json"

UI_GROUPS = {
    "env-check": "账号面板环境自检",
    "team-": "项目成员与协同",
    "pm-": "项目卡头像/归属徽标",
    "project-collab": "设为私密/邀请按钮",
    "executor-": "执行器结果卡",
    "security-banner": "免密告警横幅",
}

COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
QUOTED_RE = re.compile(r"""(['"])(?:\\.|(?!\1).)*\1""", re.S)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _strip_noise(css: str) -> str:
    """去掉注释和字符串，避免把 content:"a.b" 或 url(x.png) 当成类选择器。"""
    css = COMMENT_RE.sub(" ", css)
    css = QUOTED_RE.sub('""', css)
    return css


def css_classes(css_path: Path) -> set[str]:
    css = _strip_noise(_read(css_path))
    # .foo / .foo-bar / .foo\:bar(转义) —— 数字开头（.5rem）会被字母开头的要求排除
    found = re.findall(r"\.(-?[A-Za-z_][A-Za-z0-9_-]*)", css)
    return {name for name in found if not name.isdigit()}


def html_ids(html_path: Path) -> set[str]:
    text = _read(html_path)
    return set(re.findall(r"""\bid\s*=\s*["']([^"']+)["']""", text))


def html_classes(html_path: Path) -> set[str]:
    text = _read(html_path)
    out: set[str] = set()
    for attr in re.findall(r"""\bclass\s*=\s*["']([^"']*)["']""", text):
        out.update(attr.split())
    return out


def js_refs(js_path: Path) -> dict[str, set[str]]:
    text = _read(js_path)
    ids = set(re.findall(r"""getElementById\(\s*["']([^"']+)["']""", text))
    # const $ = (id) => document.getElementById(id)
    ids.update(re.findall(r"""(?<![\w.])[$]\(\s*["']([A-Za-z0-9_-]+)["']\s*\)""", text))
    # app.js 自己用 JS 建出来的节点（menu.id = "x" / id="x" 写在 template 里）
    self_made = set(re.findall(r"""\bid\s*=\s*["']([A-Za-z0-9_-]+)["']""", text))
    self_made.update(re.findall(r"""\.id\s*=\s*["']([A-Za-z0-9_-]+)["']""", text))
    toggled = set(
        re.findall(
            r"""classList\.(?:add|remove|toggle|contains)\(\s*["']([^"']+)["']""", text
        )
    )
    selectors = set(
        re.findall(
            r"""(?:querySelector(?:All)?|closest|matches)\(\s*["']([^"']+)["']""", text
        )
    )
    sel_classes: set[str] = set()
    sel_ids: set[str] = set()
    for sel in selectors:
        sel_classes.update(re.findall(r"\.([A-Za-z_][A-Za-z0-9_-]*)", sel))
        sel_ids.update(re.findall(r"#([A-Za-z_][A-Za-z0-9_-]*)", sel))
    return {
        "ids": ids | sel_ids,
        "classes": toggled | sel_classes,
        "self_made_ids": self_made,
    }


def snapshot() -> dict:
    refs = js_refs(WEB / "app.js")
    return {
        "css_classes": sorted(css_classes(WEB / "style.css")),
        "html_ids": sorted(html_ids(WEB / "index.html")),
        "html_classes": sorted(html_classes(WEB / "index.html")),
        "js_ids": sorted(refs["ids"]),
        "js_classes": sorted(refs["classes"]),
    }


def group_report(classes: set[str]) -> list[str]:
    lines = []
    for prefix, label in UI_GROUPS.items():
        hits = sorted(c for c in classes if c == prefix or c.startswith(prefix))
        mark = "OK " if hits else "MISS"
        lines.append(f"  [{mark}] {prefix:<16} {len(hits):>3} 类  {label}")
    return lines


def check(baseline: dict, css_path: Path, html_path: Path) -> int:
    now_css = css_classes(css_path)
    now_html = html_ids(html_path)
    now_cls = html_classes(html_path)
    refs = js_refs(WEB / "app.js")

    was_css = set(baseline["css_classes"])
    was_html = set(baseline["html_ids"])
    was_cls = set(baseline["html_classes"])

    lost_css = sorted(was_css - now_css)
    lost_html = sorted(was_html - now_html)
    lost_cls = sorted(was_cls - now_cls)
    dangling_ids = sorted(refs["ids"] - now_html - refs["self_made_ids"])

    print(f"style.css : {len(now_css)} 类（基线 {len(was_css)}）")
    print(f"index.html: {len(now_html)} 个 id（基线 {len(was_html)}）")
    print("新 UI 类分组：")
    for line in group_report(now_css):
        print(line)

    failed = False
    if lost_css:
        failed = True
        print(f"\n[FAIL] style.css 丢了 {len(lost_css)} 个类的样式规则：")
        print("  " + " ".join(lost_css[:40]) + (" …" if len(lost_css) > 40 else ""))
        print("  整文件重写/格式化会把新 UI 类一起冲掉，界面变回默认样式而测试全绿。")
    if lost_html:
        failed = True
        print(f"\n[FAIL] index.html 丢了 {len(lost_html)} 个 id：")
        print("  " + " ".join(lost_html[:40]))
    if lost_cls:
        print(f"\n[WARN] index.html 少了 {len(lost_cls)} 个 class（可能是动态添加，仅提示）：")
        print("  " + " ".join(lost_cls[:40]))
    if dangling_ids:
        failed = True
        print(f"\n[FAIL] app.js 引用了 {len(dangling_ids)} 个 index.html 里不存在的 id：")
        print("  " + " ".join(dangling_ids[:40]))

    if failed:
        print("\n结论：结构契约被破坏。确属有意清理时，改完跑 snapshot 更新基线并在提交信息里说明。")
        return 1
    print("\n结论：结构契约完整。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="界面结构契约快照/比对")
    parser.add_argument("action", choices=["snapshot", "check"])
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--css", type=Path, default=WEB / "style.css")
    parser.add_argument("--html", type=Path, default=WEB / "index.html")
    args = parser.parse_args()

    if args.action == "snapshot":
        data = snapshot()
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(
            json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        print(f"已写入 {args.baseline.relative_to(ROOT)}")
        print(f"  css 类 {len(data['css_classes'])} / html id {len(data['html_ids'])} "
              f"/ js id {len(data['js_ids'])} / js class {len(data['js_classes'])}")
        return 0

    if not args.baseline.exists():
        print(f"基线不存在：{args.baseline}，先跑 snapshot", file=sys.stderr)
        return 2
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    return check(baseline, args.css, args.html)


if __name__ == "__main__":
    raise SystemExit(main())
