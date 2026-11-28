# -*- coding: utf-8 -*-
"""First-run setup for the WorkFlow Workbench desktop package."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import sys
import tkinter as tk
import urllib.request
import zipfile
from pathlib import Path
from tkinter import filedialog, messagebox


APP_TITLE = "WorkFlow 工作台 · 安装"
ROOT = Path(__file__).resolve().parent
# 安装源必须是 release_check.py sync 出来的那份 payload，不能是别处。
# 这里原来写的是 ROOT.parent / "workbench_package"——那是很久以前的旧发布快照，
# 里面还是带安全漏洞的老代码。源码态直接跑这个安装器，装出来的就是有洞的版本；
# 打包成 exe 时走 frozen 分支反而没事，所以这个坑一直没被发现（2026-11-27 才查出来）。
PAYLOAD_DIR = ROOT / "payload"
if getattr(sys, "frozen", False):
    ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
    PAYLOAD_DIR = ROOT / "payload"
APPDATA = Path(os.environ.get("APPDATA", str(Path.home())))
CONFIG_DIR = APPDATA / "WorkFlowWorkbench"
CONFIG_FILE = CONFIG_DIR / "shell.json"
DEFAULT_STORAGE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WorkFlowWorkbench"
DEFAULT_INSTALL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "WorkFlowWorkbench"

# 这些 key 在 config.py 里是「跟着安装目录走」的，装到别的机器时要落回安装目录内
LOCAL_KEYS = {
    "safe_write": "shared/safe_write.py",
    "workflows": "workflow_console/workflows.json",
    "projects": "workflow_console/projects.json",
    "threads": "workflow_console/data/threads",
    "log": "logs/workflow_console.log",
    "action_log": "logs/agent_actions.jsonl",
    "models_file": "workflow_console/data/models.json",
}


def relocate_config_paths(console_dir: Path, storage: Path) -> list[str]:
    """把 config.json 里「本机不存在」的绝对路径改成安装目录内的位置。

    为什么必须做：`config.json` 是开发机的配置，业务路径写的是
    `D:\\我的文件\\AI模型工作区\\...` 这种绝对路径。装到同事电脑上这些目录
    不存在，流水线第一步 `RUNS_ROOT.mkdir()` 就会失败，主链路直接跑不动。

    做法是「不存在的才改」：在开发机上所有路径都存在，因此什么也不改，
    行为完全不变；在别人的机器上，缺失的路径落到安装目录/存储目录里。

    返回改动了哪些 key，便于安装完成后提示用户。
    """
    cfg_file = console_dir / "config.json"
    if not cfg_file.is_file():
        return []
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
    except Exception:
        return []
    paths = data.get("paths")
    if not isinstance(paths, dict):
        return []

    install_root = console_dir.parent
    changed: list[str] = []
    for key, value in list(paths.items()):
        if key.startswith("_") or not isinstance(value, str) or not value.strip():
            continue
        try:
            if Path(value).exists():
                continue  # 本机已有，保持原样
        except OSError:
            pass
        if key in LOCAL_KEYS:
            target = install_root / LOCAL_KEYS[key]
        else:
            # 业务数据（workspace / manju / 剪映 / 寒霜…）落到用户选的存储目录
            target = storage / key
        paths[key] = str(target)
        changed.append(key)

    if changed:
        try:
            # 需要能写的目录先建出来，免得第一次跑流水线才失败
            for key in ("workspace", "manju"):
                if key in changed:
                    Path(paths[key]).mkdir(parents=True, exist_ok=True)
            (install_root / "logs").mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            return []
    return changed


def find_pythonw() -> str:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs"
        / "Python"
        / "Python312"
        / "pythonw.exe",
        Path(shutil.which("pythonw.exe") or ""),
        Path(shutil.which("python.exe") or ""),
    ]
    return next((str(p) for p in candidates if p and p.is_file()), "")


def create_shortcut(target: Path, shortcut: Path) -> bool:
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{shortcut}'); "
        f"$s.TargetPath = '{target}'; "
        f"$s.WorkingDirectory = '{target.parent}'; "
        f"$s.IconLocation = '{target},0'; "
        "$s.Save();"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            creationflags=flags,
            timeout=20,
        )
        return shortcut.is_file()
    except Exception:
        return False


class SetupWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("680x560")
        self.root.configure(bg="#101013")
        header = tk.Frame(self.root, bg="#101013", padx=28, pady=22)
        header.pack(fill="x")
        tk.Label(header, text="安装 WorkFlow 工作台", bg="#101013", fg="#f5f5f7", font=("Microsoft YaHei UI", 20, "bold"), anchor="w").pack(fill="x")
        tk.Label(header, text="选择安装位置后，安装程序会自动释放工作台、写入配置并启动。", bg="#101013", fg="#9a9aa3", font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", pady=(6, 0))
        form = tk.Frame(self.root, bg="#17171b", highlightbackground="#2c2c33", highlightthickness=1, padx=22, pady=18)
        form.pack(fill="x", padx=28)
        self.server_dir = self._field(form, "安装位置", str(DEFAULT_INSTALL), browse="dir")
        self.python_mode = tk.StringVar(value="download")
        python_block = tk.Frame(form, bg="#17171b")
        python_block.pack(fill="x", pady=(0, 10))
        tk.Label(python_block, text="Python 运行环境", bg="#17171b", fg="#9a9aa3", font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x")
        tk.Radiobutton(python_block, text="自动下载嵌入式 Python（推荐，无需安装）", variable=self.python_mode, value="download", bg="#17171b", fg="#f5f5f7", selectcolor="#1d1d22", activebackground="#17171b", activeforeground="#f5f5f7", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        tk.Radiobutton(python_block, text="使用本机 pythonw.exe", variable=self.python_mode, value="local", bg="#17171b", fg="#f5f5f7", selectcolor="#1d1d22", activebackground="#17171b", activeforeground="#f5f5f7", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.pythonw = self._field(python_block, "本机 pythonw.exe 路径", find_pythonw(), browse="file")
        self.storage = self._field(form, "桌面壳数据位置", str(APPDATA / "WorkFlowWorkbench"), browse="dir")
        self.port = self._field(form, "端口", "8898")
        self.hotkey = self._field(form, "全局快捷键", "ctrl+alt+w")
        self.cloud_url = self._field(form, "云端反馈地址", "http://192.168.11.19:8898")
        self.device_name = self._field(form, "设备备注名", socket.gethostname())
        self.shortcut_var = tk.BooleanVar(value=True)
        self.autostart_var = tk.BooleanVar(value=False)
        tk.Checkbutton(form, text="创建桌面快捷方式", variable=self.shortcut_var, bg="#17171b", fg="#f5f5f7", selectcolor="#1d1d22", activebackground="#17171b", activeforeground="#f5f5f7", font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(0, 4))
        tk.Checkbutton(form, text="开机自动启动", variable=self.autostart_var, bg="#17171b", fg="#f5f5f7", selectcolor="#1d1d22", activebackground="#17171b", activeforeground="#f5f5f7", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.status = tk.Label(self.root, text="", bg="#101013", fg="#9a9aa3", font=("Microsoft YaHei UI", 9), anchor="w")
        self.status.pack(fill="x", padx=28, pady=(12, 0))
        actions = tk.Frame(self.root, bg="#101013", padx=28, pady=14)
        actions.pack(fill="x")
        tk.Button(actions, text="保存并启动", command=self.install, bg="#0a84ff", fg="#fff", relief="flat", padx=20, pady=9, font=("Microsoft YaHei UI", 10, "bold"), cursor="hand2").pack(side="right")
        tk.Button(actions, text="退出", command=self.root.destroy, bg="#1d1d22", fg="#f5f5f7", relief="flat", padx=16, pady=9, font=("Microsoft YaHei UI", 10), cursor="hand2").pack(side="right", padx=(0, 8))

    def _field(self, parent, label, value, browse=None):
        tk.Label(parent, text=label, bg="#17171b", fg="#9a9aa3", font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x")
        row = tk.Frame(parent, bg="#17171b")
        row.pack(fill="x", pady=(4, 12))
        entry = tk.Entry(row, bg="#1d1d22", fg="#f5f5f7", insertbackground="#f5f5f7", relief="flat", font=("Microsoft YaHei UI", 10))
        entry.insert(0, value)
        entry.pack(side="left", fill="x", expand=True, ipady=6)
        if browse:
            tk.Button(row, text="选择", command=lambda: self._browse(entry, browse), bg="#1d1d22", fg="#f5f5f7", relief="flat", padx=10, pady=5, cursor="hand2").pack(side="right", padx=(8, 0))
        return entry

    def _browse(self, entry, kind):
        if kind == "dir":
            selected = filedialog.askdirectory(title="选择目录")
        else:
            selected = filedialog.askopenfilename(title="选择 pythonw.exe", filetypes=[("pythonw", "pythonw.exe")])
        if selected:
            entry.delete(0, "end")
            entry.insert(0, selected)

    def install(self):
        install_dir = Path(self.server_dir.get().strip())
        storage = Path(self.storage.get().strip())
        try:
            port = int(self.port.get().strip())
        except ValueError:
            self.status.configure(text="端口必须是数字", fg="#e07a7a")
            return
        hotkey = self.hotkey.get().strip()
        if not install_dir.name or install_dir.name.lower() in {"windows", "program files", "program files (x86)"}:
            self.status.configure(text="请选择一个专用空文件夹作为安装位置", fg="#e07a7a")
            return
        # 安装源不在就直接说清楚。以前这里是 copytree 抛异常，
        # 用户看到的是一个看不懂的报错，不知道「该先同步 payload」。
        if not (PAYLOAD_DIR / "workflow_console").is_dir():
            self.status.configure(
                text=f"安装源缺失：{PAYLOAD_DIR / 'workflow_console'}（先跑 py -3.12 tools/release_check.py sync）",
                fg="#e07a7a",
            )
            return
        try:
            install_dir.mkdir(parents=True, exist_ok=True)
            storage.mkdir(parents=True, exist_ok=True)
            source = PAYLOAD_DIR / "workflow_console"
            target = install_dir / "workflow_console"
            if target.exists():
                self.status.configure(text="安装位置已有 workflow_console，请选择新的空文件夹", fg="#e07a7a")
                return
            self.status.configure(text="正在释放工作台文件…", fg="#9a9aa3")
            shutil.copytree(source, target)
            # shared/ 要一起装：config.SAFE_WRITE 指向 <安装目录>/shared/safe_write.py，
            # 流水线写文档全靠它。以前只复制 workflow_console，同事装上后自检红一片，
            # 而且写文档会静默失败（2026-11-27 查出）。
            shared_source = PAYLOAD_DIR / "shared"
            if shared_source.is_dir():
                shutil.copytree(shared_source, install_dir / "shared", dirs_exist_ok=True)
            # config.json 里的业务路径是开发机的绝对路径（D:\我的文件\...）。
            # 装到别人电脑上这些目录不存在，流水线第一步建运行目录就会失败。
            # 这里把「本机不存在」的路径改成安装目录内的对应位置——
            # 在开发机上路径都存在，所以什么也不改，行为不变。
            relocated = relocate_config_paths(target, storage)
            if self.python_mode.get() == "download":
                pythonw = self.download_embedded_python(install_dir)
                if not pythonw:
                    return
            else:
                pythonw = Path(self.pythonw.get().strip())
                if not pythonw.is_file():
                    self.status.configure(text="pythonw.exe 不存在", fg="#e07a7a")
                    return
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(
                json.dumps(
                    {
                        "server_dir": str(target),
                        "pythonw": str(pythonw),
                        "port": port,
                        "hotkey": hotkey,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            shell = install_dir / "WorkFlowWorkbench.exe"
            shell_source = PAYLOAD_DIR / "WorkFlowWorkbench.exe"
            if shell_source.is_file():
                shutil.copy2(shell_source, shell)
            if self.shortcut_var.get():
                create_shortcut(shell, Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "WorkFlow 工作台.lnk")
            if self.autostart_var.get():
                create_shortcut(
                    shell,
                    APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "WorkFlow 工作台.lnk",
                )
            cloud_ok, cloud_message = self.register_to_cloud(
                str(self.cloud_url.get().strip()),
                target,
                port,
            )
            if cloud_ok:
                self.status.configure(text="安装完成；云端反馈成功", fg="#56c98a")
            else:
                self.status.configure(text=f"安装完成；云端反馈失败：{cloud_message}", fg="#d5a750")
            if relocated:
                print(f"已把 {len(relocated)} 个本机不存在的路径改到安装目录：{', '.join(relocated)}")
            subprocess.Popen([str(shell)])
            self.root.after(400, self.root.destroy)
        except Exception as exc:
            self.status.configure(text=f"安装失败：{exc}", fg="#e07a7a")

    def download_embedded_python(self, install_dir: Path) -> Path | None:
        """解压随包携带的嵌入式 Python。

        以前这里是「从 EMBEDDED_PYTHON_URL 下载」——但那个常量从来没定义过，
        所以任何选「自动下载嵌入式 Python」的用户（这是默认选项）点安装必然失败：
        `name 'EMBEDDED_PYTHON_URL' is not defined`。2026-11-28 真机安装时暴露。

        现在改成用安装包里自带的 payload/python-embed.zip：
        - 不需要联网，装的时候不会卡在下载上
        - 这个 zip 由 tools/build_embed_python.py 生成，里面已经带好 Pillow
          （server.py 顶层 import video_qc → PIL，缺了整个工作台起不来）
        """
        python_dir = install_dir / "python"
        python_dir.mkdir(parents=True, exist_ok=True)
        bundled = PAYLOAD_DIR / "python-embed.zip"
        try:
            if not bundled.is_file():
                self.status.configure(
                    text=f"安装包缺少嵌入式 Python：{bundled.name}（先跑 tools/build_embed_python.py）",
                    fg="#e07a7a",
                )
                return None
            self.status.configure(text="正在解压嵌入式 Python…", fg="#9a9aa3")
            self.root.update_idletasks()
            with zipfile.ZipFile(bundled) as archive:
                archive.extractall(python_dir)
            exe = python_dir / "python.exe"
            if not exe.is_file():
                self.status.configure(text="嵌入式 Python 解压失败", fg="#e07a7a")
                return None
            # 装完立刻验一次 Pillow：缺了的话工作台双击没反应，不如现在就说清楚
            probe = subprocess.run(
                [str(exe), "-c", "import PIL; print(PIL.__version__)"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if probe.returncode != 0:
                self.status.configure(
                    text="嵌入式 Python 缺少 Pillow，工作台无法启动（请重新生成安装包）",
                    fg="#e07a7a",
                )
                return None
            # 桌面壳用 pythonw.exe 起服务（无控制台窗口）；退回 python.exe 也能跑，
            # 只是会一直挂一个黑框。包内两个都有，优先 pythonw。
            pythonw = python_dir / "pythonw.exe"
            return pythonw if pythonw.is_file() else exe
        except Exception as exc:
            self.status.configure(text=f"解压 Python 失败：{exc}", fg="#e07a7a")
            return None

    def register_to_cloud(self, base_url: str, target: Path, port: int):
        base_url = base_url.rstrip("/")
        hostname = socket.gethostname()
        local_ip = self.local_ip()
        payload = {
            "device": {
                "hostname": hostname,
                "username": os.environ.get("USERNAME", ""),
                "os": f"Windows {os.sys.getwindowsversion().major}.{os.sys.getwindowsversion().minor}",
                "arch": os.environ.get("PROCESSOR_ARCHITECTURE", ""),
                "local_ip": local_ip,
            },
            "software": [
                {
                    "id": "workflow_workbench",
                    "name": "WorkFlow 工作台",
                    "category": "桌面客户端",
                    "installed": True,
                    "running": False,
                    "version": "1.0.0",
                    "exe": str(target.parent / "WorkFlowWorkbench.exe"),
                    "detail": f"端口 {port} · 单 EXE 安装",
                }
            ],
            "services": [
                {"port": port, "online": False, "url": f"http://127.0.0.1:{port}"}
            ],
            "agent_version": "workbench-setup-1.0.0",
            "install_dir": str(target.parent),
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        request = urllib.request.Request(
            base_url + "/api/device/register",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
            return bool(result.get("ok")), result.get("error") or ""
        except Exception as exc:
            return False, str(exc)

    def local_ip(self) -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main() -> None:
    root = tk.Tk()
    SetupWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
