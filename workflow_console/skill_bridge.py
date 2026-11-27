"""把本机 skill 库里的技能接给工作台聊天框执行。

设计约束（2026-11-27 定稿的七条红线，任何一条改动都要先看这里）
--------------------------------------------------------------
1. 模型只能传**注册表里存在的技能名**，白名单外直接丢弃
2. 文件路径一律由后端从 run 推导，模型不许传任何路径
3. 命令由后端按固定 schema 拼，`--replace` / `--safe-write` 这类写入通道不暴露
4. 解释器显式指定（不用 sys.executable：打包后它指向 exe，会再开一个工作台）
5. 拿**临时目录副本**跑，不直接喂业务目录里的原文件
6. `--out` / `--report` 全部指向临时目录，不依赖脚本的默认值
   （实测：默认 --out 会往分镜同目录写 `<原名>.repaired.txt`）
7. 跑完比对业务目录指纹，有新增/改动就报警并列出差异，**不自动删**

为什么用副本而不是「记得传对参数」：今天已经证明「靠人记得」必漏。
副本是几百 KB 的文本，复制代价可以忽略；即使哪个技能以后又冒出
「顺手写个文件」的默认行为，它也只会写在副本旁边，删临时目录就干净了。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 只在这里登记的技能才允许执行。登记 = 名字 + 脚本相对路径 + 参数构造方式。
# 新增技能必须先在这里加，并且补一条会真的跑起来的用例。
REGISTRY: dict[str, dict] = {
    "hanshuang-storyboard-repair": {
        "title": "分镜体检与修复建议",
        "script": "01_寒霜AI/hanshuang-storyboard-repair/scripts/audit_repair.py",
        "needs": ("storyboard", "assets"),
        "description": (
            "在导入寒霜前体检分镜文本：@ 的资产是否存在、角色服装版本是否对得上集数、"
            "每段图片资产是否超过 9 个、有没有裸 @ 或重复引用。只出报告和建议稿。"
        ),
    },
}

RUN_TIMEOUT_SECONDS = 180


def skill_root() -> Path | None:
    """技能库根目录。为空或不存在时整个功能关闭（规划器只用内置动作）。"""
    env = str(os.environ.get("WORKFLOW_SKILL_LIB", "") or "").strip()
    if env:
        root = Path(env)
        return root if root.exists() else None
    # 本机默认位置：只在它真的存在时启用，同事机器上没有就是关闭状态
    default = Path(r"D:\我的文件\AI模型工作区\skill库")
    return default if default.exists() else None


def available() -> bool:
    root = skill_root()
    if root is None:
        return False
    return any((root / item["script"]).exists() for item in REGISTRY.values())


def list_skills() -> list[dict]:
    """给规划器用的技能清单（只列出脚本确实存在的）。"""
    root = skill_root()
    if root is None:
        return []
    out = []
    for name, item in REGISTRY.items():
        if (root / item["script"]).exists():
            out.append(
                {
                    "name": name,
                    "title": item["title"],
                    "description": item["description"],
                }
            )
    return out


def _python_exe() -> str:
    """找一个真正的 Python 解释器。

    打包后的工作台里 sys.executable 是 WorkFlowWorkbench.exe，拿它跑脚本
    会再启动一个工作台窗口——看着像「点了没反应」。所以逐个探测：
    环境变量 → 非打包状态的 sys.executable → PATH 上的 python / py。
    """
    env = str(os.environ.get("WORKFLOW_SKILL_PYTHON", "") or "").strip()
    if env and Path(env).exists():
        return env
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python.exe", "python", "py"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("本机没有可用的 Python，skill 不可用")


def dir_fingerprint(directory: Path | None) -> dict[str, tuple[int, int]]:
    """目录下文件名 → (大小, mtime_ns)。用来证明「跑完之后业务目录没被动过」。"""
    if directory is None or not directory.exists():
        return {}
    out: dict[str, tuple[int, int]] = {}
    for item in directory.iterdir():
        try:
            stat = item.stat()
        except OSError:
            continue
        out[item.name] = (int(stat.st_size), int(stat.st_mtime_ns))
    return out


def diff_fingerprint(
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
) -> list[str]:
    """返回人话描述的差异；空列表表示一个字节都没变。"""
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    lines = []
    if added:
        lines.append("新增：" + "、".join(added))
    if changed:
        lines.append("改动：" + "、".join(changed))
    if removed:
        lines.append("消失：" + "、".join(removed))
    return lines


def _copy_inputs(
    storyboard: Path, assets: Path | None, workdir: Path
) -> tuple[Path, Path | None]:
    """把输入复制进临时目录。业务目录里的原文件一个字节都不碰。"""
    sb_copy = workdir / storyboard.name
    shutil.copy2(storyboard, sb_copy)
    assets_copy = None
    if assets is not None and assets.exists():
        assets_copy = workdir / assets.name
        shutil.copy2(assets, assets_copy)
    return sb_copy, assets_copy


def _read_report(report_dir: Path, limit: int = 900) -> tuple[list[str], str]:
    """取报告文件清单 + 摘要文本（不给整篇，几千字塞进聊天框没法看）。"""
    files = sorted(p.name for p in report_dir.glob("*") if p.is_file())
    preview = ""
    for suffix in (".md", ".csv"):
        for path in sorted(report_dir.glob(f"*{suffix}")):
            try:
                preview = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            break
        if preview:
            break
    return files, preview[:limit]


def run_skill(
    name: str,
    *,
    storyboard: Path,
    assets: Path | None = None,
    episode: int = 0,
) -> dict:
    """执行一个白名单技能，返回给聊天框用的结果。

    episode 只允许在后端校验过范围后传进来；这个函数不认任何其它外部路径。
    """
    spec = REGISTRY.get(str(name or ""))
    if spec is None:
        return {"ok": False, "error": "未授权的技能"}
    root = skill_root()
    if root is None:
        return {"ok": False, "error": "本机没有技能库，功能未启用"}
    script = root / spec["script"]
    if not script.exists():
        return {"ok": False, "error": f"技能脚本不存在：{spec['script']}"}
    if "storyboard" in spec["needs"] and not Path(storyboard).exists():
        return {"ok": False, "error": "这一集还没有分镜文件"}
    if "assets" in spec["needs"] and (assets is None or not Path(assets).exists()):
        return {"ok": False, "error": "这一集还没有资产清单"}

    storyboard = Path(storyboard)
    business_dir = storyboard.parent
    before = dir_fingerprint(business_dir)

    workdir = Path(tempfile.mkdtemp(prefix="wf_skill_"))
    try:
        sb_copy, assets_copy = _copy_inputs(storyboard, assets, workdir)
        report_dir = workdir / "report"
        report_dir.mkdir()
        out_path = workdir / (sb_copy.stem + ".repaired.txt")

        cmd = [
            _python_exe(),
            str(script),
            "--storyboard",
            str(sb_copy),
            "--assets",
            str(assets_copy) if assets_copy else "",
            "--report",
            str(report_dir),
            "--out",
            str(out_path),
        ]
        if episode:
            cmd += ["--episode", str(int(episode))]

        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RUN_TIMEOUT_SECONDS,
        )
        files, preview = _read_report(report_dir)
        warnings = diff_fingerprint(before, dir_fingerprint(business_dir))
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "summary": _summarize(proc.stdout, preview),
            "report_files": files,
            "stdout_tail": (proc.stdout or "").strip()[-400:],
            "stderr_tail": (proc.stderr or "").strip()[-600:] if proc.returncode else "",
            "business_dir_changed": warnings,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"技能执行超过 {RUN_TIMEOUT_SECONDS} 秒，已中止"}
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _summarize(stdout: str, preview: str) -> str:
    """挑一句能直接回给用户的话：优先脚本自己打印的结论，其次报告开头。"""
    for line in (stdout or "").splitlines():
        text = line.strip()
        if text and ("over=" in text or "missing=" in text or "处" in text):
            return text
    if preview:
        return preview.strip().splitlines()[0][:160]
    return "已跑完，没有发现问题"
