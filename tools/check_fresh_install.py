#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""模拟一台全新的机器，验证「装上去就能用」。

为什么需要它
------------
老板要把工作台发给团队成员，每人装在自己电脑上。这意味着安装包里必须
自带所有能跑的东西——老板这台机器上有的外部目录（manju_workspace、
剪映草稿、模型网关），同事的机器上都没有。

2026-11-27 真踩过：6 个流水线工具脚本（拆集、三种质检）指向
`manju_workspace/00_流程文档/.../tools` 下的外部副本。老板这台有，
别人装上第一件事「拖剧本拆集」就报「目录无效」——主链路第一步就断。
脚本收进仓库之后，**收进仓库不等于进安装包**：payload 是单独同步的，
体检的 [4] 会报漂移，但不跑这个脚本就不知道「装上去到底能不能用」。

它做的事
--------
1. 把 payload/workflow_console 复制到一个全新临时目录（模拟安装位置）
2. 在那里 import pipeline，逐个检查工具脚本路径是否指向**安装目录内**
   （指向外面就说明又退回了外部副本，同事机器上必断）
3. 真跑一次拆集：造一个两集的测试剧本，看能不能拆出 2 个文件

用法：

    py -3.12 tools/check_fresh_install.py            # 完整验证
    py -3.12 tools/check_fresh_install.py --keep     # 保留临时目录（排查用）

退出码：0 通过；1 有问题。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = ROOT / "workbench_desktop" / "payload" / "workflow_console"

TOOL_ATTRS = (
    "CHECK_PREVIZ",
    "SPLIT_SCRIPT",
    "CHECK_SPLIT",
    "CHECK_STORYBOARD",
    "CHECK_STORYBOARD_3D",
    "CHECK_STORYBOARD_REAL",
)

# 提资产 / 分镜 两个模型工序用的提示词。它们原来只存在老板机器的
# manju_workspace/00_流程文档/01_提示词 下，安装包里一份都没有——
# 同事装上后点「提资产」会直接 FileNotFoundError（2026-11-27 查出来）。
PROMPT_ATTRS = (
    "PROMPT_3D_ASSET",
    "PROMPT_REAL_ASSET",
    "PROMPT_3D_STORYBOARD",
    "PROMPT_REAL_STORYBOARD",
    "PROMPT_3D_STORYBOARD_REPAIR",
    "PROMPT_REAL_STORYBOARD_REPAIR",
)


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="模拟空机器，验证安装包自带全部依赖")
    ap.add_argument("--keep", action="store_true", help="保留临时目录")
    args = ap.parse_args()

    if not PAYLOAD.is_dir():
        print(f"没有 payload：{PAYLOAD}\n先跑 py -3.12 tools/release_check.py sync")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="fresh_install_"))
    target = tmp / "workflow_console"
    print(f"模拟安装位置：{target}")
    shutil.copytree(
        PAYLOAD, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    print(f"复制完成，{sum(1 for p in target.rglob('*') if p.is_file())} 个文件\n")

    bad = 0
    try:
        # 0) 装完必须是干净的空工作台：不能带着开发机的剧目
        # 2026-11-27 点点要求「他们下载后不用有剧目，就是没剧本的软件」。
        # 主手段是 release_check 的 sync 把安装源 projects.json 置空，
        # 但「sync 写了」不等于「打进包里的是空的」——payload 是单独同步的，
        # 中途谁改回去、或者打了旧包，只有这一步查得出来。
        print("[0] 装完是不是空工作台（不能带开发机的剧目）")
        bank = target / "projects.json"
        if not bank.is_file():
            print("   [缺] 安装包里没有 projects.json")
            bad += 1
        else:
            items = None
            try:
                items = json.loads(bank.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"   [坏] projects.json 解析失败：{exc}")
                bad += 1
            if items is not None:
                if not isinstance(items, list):
                    print(f"   [坏] projects.json 不是数组，是 {type(items).__name__}")
                    bad += 1
                elif items:
                    names = [
                        str(i.get("name") or i.get("id") or "?")
                        for i in items[:5]
                        if isinstance(i, dict)
                    ]
                    print(f"   [脏] 安装包带了 {len(items)} 部剧：{names}")
                    print("        同事装上会直接看到这些剧目和开发机的本地路径。")
                    print("        修法：py -3.12 tools/release_check.py sync（会把安装源置空）")
                    bad += 1
                else:
                    print("   [OK ] 0 部剧，同事装上是干净的工作台")

        # 1) 工具脚本必须都在安装目录内
        print("\n[1] 流水线工具脚本是否随安装包一起走")
        probe = target / "_probe_tools.py"
        probe.write_text(
            "import sys, json\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
            "import pipeline\n"
            f"names = {list(TOOL_ATTRS)!r}\n"
            "out = {}\n"
            "for n in names:\n"
            "    p = getattr(pipeline, n, None)\n"
            "    out[n] = str(p) if p else ''\n"
            "print('RESULT:' + json.dumps(out))\n",
            encoding="utf-8",
        )
        res = subprocess.run(
            [sys.executable, str(probe)],
            cwd=str(target), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )
        if res.returncode != 0:
            print("   导入 pipeline 失败：")
            print("   " + (res.stderr or "")[-1200:].replace("\n", "\n   "))
            return 1

        result_line = next(
            (ln for ln in res.stdout.splitlines() if ln.startswith("RESULT:")), ""
        )
        paths = json.loads(result_line[7:]) if result_line else {}
        root_str = str(target.resolve()).lower()
        for name in TOOL_ATTRS:
            p = paths.get(name, "")
            if not p:
                print(f"   [缺 ] {name}")
                bad += 1
                continue
            inside = p.lower().startswith(root_str)
            exists = Path(p).is_file()
            if inside and exists:
                print(f"   [OK ] {name:26} 在安装目录内")
            elif not inside:
                print(f"   [外 ] {name:26} 指向安装目录之外：{p}")
                bad += 1
            else:
                print(f"   [缺 ] {name:26} 文件不存在：{p}")
                bad += 1

        # 2) 真跑一次拆集
        print("\n[2] 真跑一次拆集（模拟同事拖进一个剧本）")
        print("    注意：这一步在开发机上可能「假通过」——")
        print("    如果脚本没进安装包，_tool() 会退回 MANJU 外部副本，而这台机器上有。")
        print("    所以真正的守门是上面 [1] 的路径检查，这一步只验证脚本本身能跑。")
        script = Path(paths.get("SPLIT_SCRIPT", ""))
        if not script.is_file():
            print("   跳过：拆集脚本不在安装包里")
            bad += 1
        else:
            src = tmp / "测试剧本.txt"
            src.write_text(
                "第1集 开场\n"
                + "这是一段测试正文，用来验证拆集能不能在空机器上工作。" * 8
                + "\n第2集 转折\n"
                + "第二集的正文，同样是测试内容。" * 8,
                encoding="utf-8",
            )
            out_dir = tmp / "拆集输出"
            out_dir.mkdir()
            run = subprocess.run(
                [sys.executable, str(script), str(src), "空机测试", str(out_dir)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            produced = sorted(p.name for p in out_dir.glob("*.txt"))
            if run.returncode == 0 and len(produced) == 2:
                print(f"   通过：拆出 {len(produced)} 集 {produced}")
            else:
                print(f"   失败：退出码 {run.returncode}，产出 {produced}")
                print("   " + ((run.stdout or "") + (run.stderr or "")).strip()[-800:])
                bad += 1

        # 3) 必需项：装完之后环境自检必须是绿的
        print("\n[3] 同事装好后，环境自检的必需项能不能过")
        shared_src = PAYLOAD.parent / "shared"
        if shared_src.is_dir():
            shutil.copytree(shared_src, target.parent / "shared", dirs_exist_ok=True)
            print("   shared/ 已在安装包里，随安装一起释放")
        else:
            print("   [缺] 安装包里没有 shared/ —— 装完 safe_write 会缺，自检必红")
            bad += 1

        cfg_probe = target / "_probe_required.py"
        cfg_probe.write_text(
            "import sys, json\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
            "import config, server\n"
            "r = server.build_config_check()\n"
            "print('RESULT:' + json.dumps({'ok': r['ok'],\n"
            "  'req': [r['required_total'] - r['required_failed'], r['required_total']],\n"
            "  'failed': [c['name'] for c in r['checks'] if not c['optional'] and not c['ok']]},\n"
            "  ensure_ascii=False))\n",
            encoding="utf-8",
        )
        req = subprocess.run(
            [sys.executable, str(cfg_probe)], cwd=str(target),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180,
        )
        line = next(
            (ln for ln in (req.stdout or "").splitlines() if ln.startswith("RESULT:")), ""
        )
        if line:
            info = json.loads(line[7:])
            if info["ok"]:
                print(f"   通过：必需 {info['req'][0]}/{info['req'][1]}，自检是绿的")
            else:
                print(f"   失败：必需项没全过，同事打开会看到红叉 {info['failed']}")
                bad += 1
        else:
            print("   失败：跑不起来自检")
            print("   " + ((req.stderr or "")[-600:]))
            bad += 1

        # 4) 提资产 / 分镜的提示词必须随包走
        print("\n[4] 提资产 / 分镜的提示词是否随安装包一起走")
        print("    这两个是模型工序，提示词文件不在包里，同事点「提资产」会直接报错")
        prompt_probe = target / "_probe_prompts.py"
        prompt_probe.write_text(
            "import sys, json\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
            "import capabilities\n"
            f"names = {list(PROMPT_ATTRS)!r}\n"
            "out = {}\n"
            "for n in names:\n"
            "    p = getattr(capabilities, n, None)\n"
            "    out[n] = str(p) if p else ''\n"
            "print('RESULT:' + json.dumps(out))\n",
            encoding="utf-8",
        )
        pres = subprocess.run(
            [sys.executable, str(prompt_probe)], cwd=str(target),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180,
        )
        pline = next(
            (ln for ln in (pres.stdout or "").splitlines() if ln.startswith("RESULT:")), ""
        )
        if not pline:
            print("   失败：导入 capabilities 失败")
            print("   " + (pres.stderr or "")[-1200:].replace("\n", "\n   "))
            bad += 1
        else:
            ppaths = json.loads(pline[7:])
            root_str2 = str(target.resolve()).lower()
            for name in PROMPT_ATTRS:
                p = ppaths.get(name, "")
                if not p:
                    print(f"   [缺 ] {name:26} 取不到路径")
                    bad += 1
                elif not p.lower().startswith(root_str2):
                    print(f"   [外 ] {name:26} 指向安装目录之外：{p}")
                    bad += 1
                elif not Path(p).is_file():
                    print(f"   [缺 ] {name:26} 文件不存在：{p}")
                    bad += 1
                else:
                    print(f"   [OK ] {name:26} 在安装目录内")

        print()

        if bad:
            print(f"=== {bad} 项有问题，这个包发给同事会出问题 ===")
            return 1
        print("=== 通过：这个包在全新机器上能装、能自检、能拆集 ===")
        return 0
    finally:
        if args.keep:
            print(f"\n临时目录保留在：{tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
