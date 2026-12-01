# -*- coding: utf-8 -*-
"""字幕检测 / 台账汇总的 HTTP 接口（只读，不含云端提交）。

为什么要单独一个模块
--------------------
`subtitle_tools.py` 是豆包写的纯规则模块：判定、读台账、合并状态，
不联网、不写盘、不知道文件在哪。这里只做「把路径找出来 + 交给它」，
路由挂两行在 server.py（和 prompt_versions 同一个套路）。

接口（与 Claude / 豆包 2026-12-01 定的契约一致）

    GET /api/subtitles/summary?project=<run_id|剧名|project_id>
        → 读台账 + 对账表出汇总，毫秒级，不碰视频
    GET /api/subtitles/check?project=<...>&idx=<集号>
        → 单集检测（调 ffmpeg，几秒）

路径怎么来
----------
台账和对账表在 WorkBuddy 的 `07_数据表格/` 和 `_备份/` 下，命名带项目号
（`去字幕_421_任务台账.json`、`421_去字幕_对账_20261119.csv`），
和剧名对不上号，所以无法靠剧名直接拼出来，只能搜。

搜索根目录按这个顺序取：

1. 环境变量 `WORKFLOW_SUBTITLE_ROOTS`（多个用 os.pathsep 分隔）：**设了就只认它**，
   不再自动加下面的目录——测试要能完全隔离，线上要能钉死一棵树
2. `config.MANJU`
3. `projects.json` 里各项目卡路径的祖先目录里，含 `07_数据表格` 的那个根
   （实测项目卡指向 `workbuddy工作区/.../漫剧流水线/...`，和 config 的 manju
   不是同一棵树，只靠 config 会搜不到）

多个候选时：优先路径里带剧名的；再按修改时间取最新，并把全部候选写进响应，
免得「搜到了但是搜错了」看不出来。

安全边界
--------
显式传 `ledger` / `csv` / `video` 时，路径必须落在上面那些根目录里，
不接受任意路径（同「模型和插件都不许传路径」那条红线）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import config
import subtitle_tools

# 搜索范围：只在这些子目录下找，不扫整个工作区（漫剧流水线几万个文件）
_LEDGER_SUBDIRS = ("07_数据表格", "_备份")
_RECONCILE_SUBDIRS = ("07_数据表格",)
_DELIVER_TOP = "04_成片"

_ENV_ROOTS = "WORKFLOW_SUBTITLE_ROOTS"

# 「剧名 → 寒霜项目号」的唯一证据来源：每部剧一节，节里写「根项目 **421**」
_PROJECT_DOCS = ("_总控/剧目状态台账.md",)

# 项目卡文件路径单独留一个模块级变量：测试要能把它指到临时文件，
# 只改 config.PROJECTS_FILE 的话守卫会当成「无效重定向」——
# 那个守卫拦过一次真实事故（夹具写进生产 projects.json），别绕开它。
PROJECTS_FILE = Path(config.PROJECTS_FILE)


# ---------------------------------------------------------------------------
# 根目录
# ---------------------------------------------------------------------------


def _project_cards() -> list[dict]:
    try:
        data = json.loads(Path(PROJECTS_FILE).read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _root_of(path: Path) -> Path | None:
    """从项目卡里的某个路径往上找「漫剧流水线」那一层。

    判据是「这一层下面有 07_数据表格」，比认目录名可靠（改名也不影响）。
    """
    path = Path(path)
    for parent in [path, *path.parents]:
        if (parent / "07_数据表格").is_dir():
            return parent
    return None


def _existing(roots: list[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        key = str(resolved).lower()
        if key in seen or not resolved.is_dir():
            continue
        seen.add(key)
        out.append(resolved)
    return out


def data_roots() -> list[Path]:
    """返回所有可能存台账的根目录（去重、只留存在的）。"""
    env = (os.environ.get(_ENV_ROOTS) or "").strip()
    if env:
        # 显式指定根目录时不再自动补：测试要能完全隔离，线上要能钉死一棵树
        return _existing([
            Path(item.strip()) for item in env.split(os.pathsep) if item.strip()
        ])

    roots: list[Path] = [Path(config.MANJU)]
    for card in _project_cards():
        for value in (card.get("paths") or {}).values():
            if not value:
                continue
            found = _root_of(Path(value))
            if found:
                roots.append(found)
    return _existing(roots)


def _inside(path: Path, roots: list[Path]) -> bool:
    """路径必须落在允许的根目录下（防目录穿越 / 读任意文件）。"""
    try:
        target = Path(path).resolve()
    except OSError:
        return False
    for root in roots:
        try:
            target.relative_to(root)
        except ValueError:
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# 找文件
# ---------------------------------------------------------------------------


def _scan_one(root: Path, subdirs: tuple[str, ...], pattern: str) -> list[Path]:
    """只在某一个根目录下搜。配对靠这个：台账和对账必须同根成对取。"""
    found: list[Path] = []
    for sub in subdirs:
        base = root / sub
        if not base.is_dir():
            continue
        found.extend(item for item in base.rglob(pattern) if item.is_file())
    return found


def _owner_root(path: Path, roots: list[Path]) -> str:
    """这个文件属于哪个根（取最长的那个前缀，避免父根把子根吃掉）。"""
    try:
        target = Path(path).resolve()
    except OSError:
        return ""
    best = ""
    for root in roots:
        try:
            target.relative_to(root)
        except ValueError:
            continue
        if len(str(root)) > len(best):
            best = str(root)
    return best


def _newest(files: list[Path]) -> list[Path]:
    def mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    return sorted(files, key=mtime, reverse=True)


def _prefer_drama(files: list[Path], drama: str) -> list[Path]:
    """路径里带剧名的优先；不带也不能直接丢（台账名按项目号命名，往往不带剧名）。"""
    if not drama:
        return files
    hits = [p for p in files if drama in str(p)]
    return hits or files


def _ledgers_in(root: Path, drama: str) -> list[Path]:
    files = _newest(_scan_one(root, _LEDGER_SUBDIRS, "*任务台账*.json"))
    return _prefer_drama(files, drama)


def _reconciles_in(root: Path, drama: str) -> list[Path]:
    files = _newest(_scan_one(root, _RECONCILE_SUBDIRS, "*对账*.csv"))
    # 「汇总」是报告（csv 里也可能有汇总版），只认逐集的
    files = [p for p in files if "汇总" not in p.name and "去字幕" in p.name]
    return _prefer_drama(files, drama)


def _ledger_project_id(path: Path) -> int | None:
    """台账 JSON 里的 `project_id`（寒霜/WorkBuddy 的项目号）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    if isinstance(data, dict):
        try:
            return int(data.get("project_id"))
        except (TypeError, ValueError):
            return None
    return None


def _csv_project_id(path: Path) -> int | None:
    """对账表按 `<项目号>_去字幕_对账_*.csv` 命名，取开头的号。"""
    match = re.match(r"^(\d{2,7})_", Path(path).name)
    return int(match.group(1)) if match else None


def _sections(text: str) -> list[tuple[str, str]]:
    """按 markdown 标题切段，返回 [(标题, 正文)]。"""
    out: list[tuple[str, str]] = []
    title = ""
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith("#"):
            if title or body:
                out.append((title, "\n".join(body)))
            title = line.lstrip("#").strip()
            body = []
        else:
            body.append(line)
    if title or body:
        out.append((title, "\n".join(body)))
    return out


def drama_project_numbers(drama: str) -> set[int]:
    """这部剧在寒霜里的项目号。

    台账/对账的文件名按项目号命名（`去字幕_421_任务台账.json`），台账 JSON 里
    也只有 `project_id`，没有剧名——不建立「剧名 → 项目号」的证据，
    「任何剧名都返回 421 那份」就必然发生。证据来源是本机既有的
    `_总控/剧目状态台账.md`：每部剧一节，节里那行写「根项目 **421**」。
    """
    if not drama:
        return set()
    numbers: set[int] = set()
    for root in data_roots():
        for rel in _PROJECT_DOCS:
            path = root / rel
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except Exception:
                continue
            for title, body in _sections(text):
                if drama not in title:
                    continue
                for line in body.splitlines():
                    # 只认表格里那行「| 根项目 | **421**（420/422 为子段…） |」。
                    # 同一节里还有「第一季为 384」这类叙述，宽匹配会把 384 也算进来，
                    # 那样就可能拿错剧的台账。
                    cell = re.match(r"\|\s*根项目\s*\|(.+)$", line.strip())
                    if not cell:
                        continue
                    found = re.search(r"\*\*(\d{2,7})\*\*", cell.group(1))
                    if not found:
                        found = re.search(r"(\d{2,7})", cell.group(1))
                    if found:
                        numbers.add(int(found.group(1)))
    return numbers


def find_pair(drama: str = "") -> dict:
    """按「剧名 → 项目号」精确配对台账和对账，配不上就是配不上。

    为什么必须校验归属：台账名带的是项目号，搜到哪个算哪个的话，
    任何剧名都会拿到同一份 481 条台账并 `ok:true`——那不是「找不到」，
    是**拿别的剧的数据冒充**，比报错严重得多。

    顺序：
    1. 查这部剧的项目号（`_总控/剧目状态台账.md`），按号找台账 + 同名对账；
       优先同一个根里两样都有的组合
    2. 台账文件名里直接带剧名的（人工命名）也认
    3. 都没有 → matched=False，把搜到的候选原样交回去

    对账跟台账**认同一个项目号**，两样可能天生在不同根（实测对账在 07_数据表格、
    台账在 _备份），所以跨根不是错误；只有两边项目号对不上才是错误。
    """
    roots = data_roots()
    candidates: dict[str, list[str]] = {"ledger": [], "csv": []}
    per_root: list[tuple[Path, list[Path], list[Path]]] = []
    for root in roots:
        ledgers = _ledgers_in(root, drama)
        csvs = _reconciles_in(root, drama)
        candidates["ledger"].extend(str(p) for p in ledgers)
        candidates["csv"].extend(str(p) for p in csvs)
        per_root.append((root, ledgers, csvs))

    numbers = drama_project_numbers(drama)
    matched_by = ""
    project: int | None = None

    # 1) 同根 + 同项目号，最稳
    if numbers:
        for root, ledgers, csvs in per_root:
            for ledger in ledgers:
                pid = _ledger_project_id(ledger)
                if pid not in numbers:
                    continue
                for csv_file in csvs:
                    if _csv_project_id(csv_file) == pid:
                        return {
                            "ledger": ledger,
                            "csv": csv_file,
                            "mixed_roots": False,
                            "root": root,
                            "project": pid,
                            "matched": True,
                            "matched_by": "project_id",
                            "candidates": candidates,
                        }

    # 2) 台账文件名直接带剧名（人工命名的那种）
    if drama:
        for root, ledgers, csvs in per_root:
            named = [p for p in ledgers if drama in p.name]
            if not named:
                continue
            ledger = named[0]
            project = _ledger_project_id(ledger)
            same = [p for p in csvs if project and _csv_project_id(p) == project] or csvs
            return {
                "ledger": ledger,
                "csv": same[0] if same else None,
                "mixed_roots": False,
                "root": root,
                "project": project,
                "matched": True,
                "matched_by": "filename",
                "candidates": candidates,
            }

    # 3) 有项目号、但只有台账没有对账（或对账在别的根，只要同项目号就认）
    if numbers:
        for root, ledgers, _csvs in per_root:
            for ledger in ledgers:
                pid = _ledger_project_id(ledger)
                if pid not in numbers:
                    continue
                all_csvs = [p for _r, _l, cs in per_root for p in cs]
                same = [p for p in all_csvs if _csv_project_id(p) == pid]
                if same:
                    return {
                        "ledger": ledger,
                        "csv": same[0],
                        "mixed_roots": _owner_root(ledger, roots) != _owner_root(same[0], roots),
                        "root": root,
                        "project": pid,
                        "matched": True,
                        "matched_by": "project_id_cross_root",
                        "candidates": candidates,
                    }
                return {
                    "ledger": ledger,
                    "csv": None,
                    "mixed_roots": False,
                    "root": root,
                    "project": pid,
                    "matched": True,
                    "matched_by": "project_id_ledger_only",
                    "candidates": candidates,
                }

    return {
        "ledger": None,
        "csv": None,
        "mixed_roots": False,
        "root": None,
        "project": None,
        "matched": False,
        "matched_by": matched_by,
        "numbers": sorted(numbers),
        "candidates": candidates,
    }


# ---------------------------------------------------------------------------
# 解析 project 参数
# ---------------------------------------------------------------------------


def _run_state(run_id: str) -> dict | None:
    import pipeline

    try:
        return pipeline._load(run_id)
    except Exception:
        return None


def resolve_drama(project: str) -> tuple[str, dict | None]:
    """`project` 可以是 run_id、项目卡 id、剧名或简称。都认不出就返回 ("", None)。"""
    project = (project or "").strip()
    if not project:
        return "", None

    state = _run_state(project)
    if state:
        return str(state.get("drama") or ""), state

    for card in _project_cards():
        if project in {card.get("id"), card.get("name"), card.get("short")}:
            return str(card.get("name") or ""), None

    # 当成剧名：允许只给简称（项目卡的 short）
    for card in _project_cards():
        name = str(card.get("name") or "")
        if name and (name == project or name.startswith(project)):
            return name, None
    return project, None


def _deliver_roots(drama: str) -> list[Path]:
    """成片目录候选，两种结构都要认：

        存量      04_成片/<剧名>/
        新建      04_成片/<风格>/<剧名>/      （高光执行器建的就是这种，多一层风格）

    只认第一种的话，新结构的剧永远搜不到成片，`check` 会一直报
    「没找到第 N 集成片」——两个功能自己打架。另外同一个目录可能被
    项目卡和根目录各命中一次，这里按解析后的路径去重。
    """
    out: list[Path] = []
    for card in _project_cards():
        if drama and card.get("name") != drama:
            continue
        value = (card.get("paths") or {}).get("deliver_dir")
        if value and Path(value).is_dir():
            out.append(Path(value))
    for root in data_roots():
        top = root / _DELIVER_TOP
        if not top.is_dir():
            continue
        if not drama:
            out.append(top)
            continue
        flat = top / drama
        if flat.is_dir():
            out.append(flat)
        for style_dir in sorted(p for p in top.iterdir() if p.is_dir()):
            nested = style_dir / drama
            if nested.is_dir():
                out.append(nested)

    seen: set[str] = set()
    unique: list[Path] = []
    for item in out:
        try:
            key = str(item.resolve()).lower()
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def find_video(drama: str, idx: int) -> Path | None:
    """按集号找成片。命名约定是 `<集号>.mp4`（21.mp4 / 100.mp4）。

    同一部剧可能在多个目录里都有同名文件（原片 / 寒霜原片 / 高光成片），
    优先取叫「成片」的那一层，其次才是根目录下的散图，避免抓到高光片段。
    """
    name = f"{idx}.mp4"
    fallback: Path | None = None
    for base in _deliver_roots(drama):
        if not base.is_dir():
            continue
        direct = base / name
        if direct.is_file():
            return direct
        for item in sorted(base.rglob(name)):
            if not item.is_file():
                continue
            if item.parent.name == "成片":
                return item
            if fallback is None:
                fallback = item
    return fallback


# ---------------------------------------------------------------------------
# 两个接口
# ---------------------------------------------------------------------------


def summary(project: str, ledger_path: str = "", csv_path: str = "") -> dict:
    drama, _state = resolve_drama(project)
    roots = data_roots()

    if not drama:
        return {
            "ok": False,
            "error": "请指定剧名（project=）。台账按项目号命名，不给剧名就无法判断该读哪一份。",
            "candidates": {"ledger": [], "csv": []},
        }

    pair = find_pair(drama)

    explicit = bool(ledger_path or csv_path)
    if not explicit and not pair["matched"]:
        # 关键：配不上就失败，绝不回退到「全盘搜到的那一份」。
        # 回退会让每部剧都显示同一份 481 条——不是找不到，是拿别的剧冒充。
        looked = "、".join(str(r) for r in roots)
        hint = (
            f"没找到这部剧的去字幕台账：{drama}。"
            "台账按项目号命名，需要先在 `_总控/剧目状态台账.md` 里写明「根项目 **项目号**」。"
            f"已搜索：{looked}"
        )
        if pair["candidates"]["ledger"] or pair["candidates"]["csv"]:
            hint += "。找到的候选都在 candidates 里，确认归属后可用 ledger=/csv= 显式指定"
        return {
            "ok": False,
            "drama": drama,
            "error": hint,
            "candidates": pair["candidates"],
        }

    if ledger_path:
        path = Path(ledger_path)
        if not _inside(path, roots):
            return {"ok": False, "error": "台账路径不在允许的目录里"}
        ledger_file = path
        pair["candidates"]["ledger"] = [str(path)]
    else:
        ledger_file = pair["ledger"]

    if csv_path:
        path = Path(csv_path)
        if not _inside(path, roots):
            return {"ok": False, "error": "对账表路径不在允许的目录里"}
        csv_file = path
        pair["candidates"]["csv"] = [str(path)]
    else:
        csv_file = pair["csv"]

    if not ledger_file and not csv_file:
        return {
            "ok": False,
            "drama": drama,
            "error": "没有找到字幕台账或对账表。已搜索：" + "、".join(str(r) for r in roots),
        }

    ledger = subtitle_tools.read_ledger(str(ledger_file)) if ledger_file else {}
    reconcile = subtitle_tools.read_reconcile_csv(str(csv_file)) if csv_file else []
    data = subtitle_tools.summarize(ledger, reconcile)

    # 显式传了路径就是「我知道自己在配什么」，不再报跨根
    mixed = bool(pair["mixed_roots"]) and not explicit

    return {
        **data,
        "drama": drama,
        "sources": {
            "ledger": str(ledger_file) if ledger_file else "",
            "csv": str(csv_file) if csv_file else "",
            "ledger_rows": len(ledger),
            "csv_rows": len(reconcile),
            "root": str(pair["root"]) if pair.get("root") else "",
            # 台账和对账来自两棵不同的树：数字可能对不上，前端要显式提醒
            "mixed_roots": mixed,
            # 归属是怎么认下来的：project_id / filename / 显式指定
            "matched_by": "explicit" if explicit else pair.get("matched_by", ""),
            "project_id": pair.get("project"),
        },
        # 多个候选全部返回：搜错文件时一眼能看出来，不用去翻目录
        "candidates": pair["candidates"],
    }


def check(project: str, idx: int, video_path: str = "") -> dict:
    drama, _state = resolve_drama(project)
    if idx <= 0:
        return {"ok": False, "error": "集号必须是正整数"}

    if video_path:
        video = Path(video_path)
        if not _inside(video, data_roots()):
            return {"ok": False, "error": "视频路径不在允许的目录里"}
        if not video.is_file():
            return {"ok": False, "error": f"视频不存在：{video}"}
    else:
        video = find_video(drama, idx)
        if not video:
            return {
                "ok": False,
                "drama": drama,
                "error": f"没有找到第 {idx} 集的成片（找的是 {_DELIVER_TOP}/<剧名>/<集号>.mp4）",
            }

    started = time.time()
    result = subtitle_tools.analyze_video(str(video))
    result["idx"] = idx
    result["drama"] = drama
    result["seconds"] = round(time.time() - started, 2)
    return result


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


def handle_get(handler, parsed) -> bool:
    from urllib.parse import parse_qs

    if not parsed.path.startswith("/api/subtitles/"):
        return False

    params = parse_qs(parsed.query)
    project = (params.get("project") or [""])[0].strip()

    # 项目闸单独判一次：本模块挂在 gate_run_by_query 之前，而那个闸只认 `id=`。
    # 不判的话，猜到一个别人的 run_id 就能读那部剧的字幕台账。
    # 传进来的是剧名时 check_any_access 会返回 True（它认不出就不是 run/项目），
    # 那种情况按剧名读的是全局台账，不涉及某个人的私有项目。
    if project and not handler.check_any_access(project):
        return True  # check_any_access 已经发出 403/404

    if parsed.path == "/api/subtitles/summary":
        try:
            handler.send_json(summary(
                project,
                ledger_path=(params.get("ledger") or [""])[0].strip(),
                csv_path=(params.get("csv") or [""])[0].strip(),
            ))
        except Exception as exc:  # 只读接口，报错也要是可读的中文
            handler.send_json({"ok": False, "error": f"读字幕台账失败：{exc}"}, 500)
        return True

    if parsed.path == "/api/subtitles/check":
        raw = (params.get("idx") or [""])[0].strip()
        try:
            idx = int(raw)
        except (TypeError, ValueError):
            handler.send_json({"ok": False, "error": "idx 必须是集号（正整数）"}, 400)
            return True
        try:
            handler.send_json(check(
                project,
                idx,
                video_path=(params.get("video") or [""])[0].strip(),
            ))
        except Exception as exc:
            handler.send_json({"ok": False, "error": f"字幕检测失败：{exc}"}, 500)
        return True

    handler.send_json({"ok": False, "error": "字幕接口不存在"}, 404)
    return True
