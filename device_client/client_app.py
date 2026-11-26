# -*- coding: utf-8 -*-
"""Desktop client for WorkFlow device reporting and updates."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import client_main
import device_agent


APP_TITLE = "WorkFlow 设备客户端"
DEFAULT_SERVER = "http://192.168.11.19:8898"
BG = "#101013"
PANEL = "#17171b"
PANEL_2 = "#1d1d22"
LINE = "#2c2c33"
TEXT = "#f5f5f7"
MUTED = "#9a9aa3"
SOFT = "#6f6f79"
ACCENT = "#0a84ff"
OK = "#56c98a"
BAD = "#e07a7a"

APPDATA = Path(os.environ.get("APPDATA", str(Path.home())))
LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
DEFAULT_STORAGE = LOCALAPPDATA / "WorkFlowDeviceClient"
POINTER = APPDATA / "WorkFlowDeviceClient" / "install.json"


def read_json(path: Path, default: dict | None = None) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default or {}


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def source_executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    candidate = Path(__file__).resolve().parent.parent / "device_client_build" / "WorkFlowDeviceClient.exe"
    return candidate if candidate.is_file() else Path(sys.executable).resolve()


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
    flags = 0x08000000 if os.name == "nt" else 0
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


class ClientWindow:
    def __init__(self, root: tk.Tk, install_root: Path, config_path: Path, config: dict):
        self.root = root
        self.install_root = install_root
        self.config_path = config_path
        self.config = config
        self.stop_event = threading.Event()
        self.events: queue.Queue = queue.Queue()
        self.worker = None
        self.last_report = "-"
        self.connected = False
        self._build()
        self._start_worker()
        self._poll_events()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _build(self) -> None:
        self.root.title(APP_TITLE)
        self.root.geometry("780x610")
        self.root.minsize(680, 520)
        self.root.configure(bg=BG)
        header = tk.Frame(self.root, bg=BG, padx=22, pady=16)
        header.pack(fill="x")
        title_box = tk.Frame(header, bg=BG)
        title_box.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_box,
            text=APP_TITLE,
            bg=BG,
            fg=TEXT,
            font=("Microsoft YaHei UI", 19, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            title_box,
            text=f"v{client_main.CLIENT_VERSION} · 自动上报 · 自动更新",
            bg=BG,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))
        self.status_label = tk.Label(
            header,
            text="● 连接中",
            bg=BG,
            fg=SOFT,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.status_label.pack(side="right", padx=(12, 0))

        info = tk.Frame(
            self.root,
            bg=PANEL,
            highlightbackground=LINE,
            highlightthickness=1,
            padx=18,
            pady=14,
        )
        info.pack(fill="x", padx=22)
        self.info_host = tk.Label(info, text="-", bg=PANEL, fg=TEXT, font=("Microsoft YaHei UI", 10))
        self.info_server = tk.Label(info, text="-", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self.info_store = tk.Label(info, text=str(self.install_root), bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self.info_report = tk.Label(info, text="-", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9))
        for index, (label, widget) in enumerate(
            (
                ("主机", self.info_host),
                ("服务器", self.info_server),
                ("存储位置", self.info_store),
                ("最近上报", self.info_report),
            )
        ):
            tk.Label(
                info,
                text=label,
                width=9,
                anchor="w",
                bg=PANEL,
                fg=SOFT,
                font=("Microsoft YaHei UI", 9),
            ).grid(row=index, column=0, sticky="w", pady=2)
            widget.configure(anchor="w", justify="left")
            widget.grid(row=index, column=1, sticky="w", pady=2, padx=(10, 0))
        info.columnconfigure(1, weight=1)
        self._refresh_info()

        actions = tk.Frame(self.root, bg=BG, padx=22, pady=12)
        actions.pack(fill="x")
        self._button(actions, "立即上报", self.manual_report, primary=True).pack(side="left", padx=(0, 8))
        self._button(actions, "检查更新", self.manual_update).pack(side="left", padx=(0, 8))
        self._button(actions, "打开存储目录", self.open_folder).pack(side="left", padx=(0, 8))
        self._button(actions, "设置", self.open_settings).pack(side="left", padx=(0, 8))
        self._button(actions, "创建桌面快捷方式", self.make_shortcut).pack(side="left")

        log_frame = tk.Frame(self.root, bg=PANEL, padx=12, pady=10)
        log_frame.pack(fill="both", expand=True, padx=22, pady=(0, 10))
        tk.Label(
            log_frame,
            text="运行记录",
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.log_text = tk.Text(
            log_frame,
            bg="#0d0d10",
            fg="#c9c9d1",
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=0,
            font=("Consolas", 9),
            padx=10,
            pady=8,
            state="disabled",
            wrap="word",
        )
        scroll = tk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True, pady=(8, 0))
        scroll.pack(side="right", fill="y", pady=(8, 0))
        footer = tk.Frame(self.root, bg=BG, padx=22, pady=8)
        footer.pack(fill="x")
        self.footer = tk.Label(
            footer,
            text="设备数据只保存在本机和当前工作台。",
            bg=BG,
            fg=SOFT,
            font=("Microsoft YaHei UI", 8),
            anchor="w",
        )
        self.footer.pack(side="left")

    def _button(self, parent, text, command, primary=False):
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=ACCENT if primary else PANEL_2,
            fg="#fff" if primary else TEXT,
            activebackground="#2f9bff" if primary else "#26262d",
            activeforeground="#fff",
            relief="flat",
            bd=0,
            padx=12,
            pady=7,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        )

    def _refresh_info(self) -> None:
        device = self.config.get("device") or {}
        self.info_host.configure(text=device.get("hostname") or os.environ.get("COMPUTERNAME", "-"))
        self.info_server.configure(text=self.config.get("server") or "-")
        self.info_report.configure(text=self.last_report)

    def _append_log(self, text: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] {text}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _start_worker(self) -> None:
        self.stop_event.clear()
        self.worker = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker.start()

    def _worker_loop(self) -> None:
        server = str(self.config.get("server") or "").rstrip("/")
        token = str(self.config.get("token") or "")
        interval = max(30, int(self.config.get("interval") or 120))
        while not self.stop_event.is_set():
            ok = False
            try:
                ok = device_agent.report(
                    server,
                    token,
                    on_log=lambda message: self.events.put(("log", message)),
                )
            except Exception as exc:
                self.events.put(("log", f"上报失败：{exc}"))
            self.events.put(("report", ok))
            try:
                updated = client_main.check_update(
                    self.install_root,
                    self.config_path,
                    self.config,
                    client_main.current_version(),
                )
            except Exception as exc:
                updated = False
                self.events.put(("log", f"检查更新失败：{exc}"))
            if updated:
                self.events.put(("updated", ""))
                return
            if self.stop_event.wait(interval):
                return

    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._append_log(str(payload))
                elif kind == "report":
                    self.connected = bool(payload)
                    self.last_report = time.strftime("%Y-%m-%d %H:%M:%S")
                    self.status_label.configure(
                        text="● 已连接" if self.connected else "● 连接失败",
                        fg=OK if self.connected else BAD,
                    )
                    self.info_report.configure(text=self.last_report)
                elif kind == "updated":
                    self._append_log("已下载新版本，正在切换到新客户端…")
                    self.root.after(500, self._exit_for_update)
                    return
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(250, self._poll_events)

    def _exit_for_update(self) -> None:
        self.stop_event.set()
        try:
            self.root.destroy()
        finally:
            os._exit(0)

    def manual_report(self) -> None:
        def run():
            try:
                ok = device_agent.report(
                    str(self.config.get("server") or ""),
                    str(self.config.get("token") or ""),
                    on_log=lambda message: self.events.put(("log", message)),
                )
                self.events.put(("report", ok))
            except Exception as exc:
                self.events.put(("log", f"手动上报失败：{exc}"))

        threading.Thread(target=run, daemon=True).start()

    def manual_update(self) -> None:
        def run():
            try:
                updated = client_main.check_update(
                    self.install_root,
                    self.config_path,
                    self.config,
                    client_main.current_version(),
                )
                if updated:
                    self.events.put(("updated", ""))
                else:
                    self.events.put(("log", "当前已经是最新版本"))
            except Exception as exc:
                self.events.put(("log", f"检查更新失败：{exc}"))

        threading.Thread(target=run, daemon=True).start()

    def open_folder(self) -> None:
        try:
            os.startfile(str(self.install_root))
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"打开目录失败：{exc}")

    def make_shortcut(self) -> None:
        target = Path(sys.executable if getattr(sys, "frozen", False) else self.install_root / "WorkFlowDeviceClient.exe")
        shortcut = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / "WorkFlow 设备客户端.lnk"
        if create_shortcut(target, shortcut):
            messagebox.showinfo(APP_TITLE, "桌面快捷方式已创建。")
        else:
            messagebox.showerror(APP_TITLE, "创建桌面快捷方式失败。")

    def open_settings(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("客户端设置")
        dialog.geometry("520x330")
        dialog.configure(bg=BG)
        dialog.transient(self.root)
        dialog.grab_set()
        fields = tk.Frame(dialog, bg=BG, padx=20, pady=18)
        fields.pack(fill="both", expand=True)
        tk.Label(fields, text="服务器地址", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        server_entry = tk.Entry(fields, bg=PANEL_2, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Microsoft YaHei UI", 10))
        server_entry.insert(0, str(self.config.get("server") or ""))
        server_entry.pack(fill="x", pady=(4, 12), ipady=6)
        tk.Label(fields, text="设备令牌（一般留空即可）", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        token_entry = tk.Entry(fields, bg=PANEL_2, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Microsoft YaHei UI", 10))
        token_entry.insert(0, str(self.config.get("token") or ""))
        token_entry.pack(fill="x", pady=(4, 12), ipady=6)
        tk.Label(fields, text="上报间隔（秒）", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        interval_entry = tk.Entry(fields, bg=PANEL_2, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Microsoft YaHei UI", 10))
        interval_entry.insert(0, str(self.config.get("interval") or 120))
        interval_entry.pack(fill="x", pady=(4, 16), ipady=6)

        def save():
            server = server_entry.get().strip().rstrip("/")
            token = token_entry.get().strip()
            try:
                interval = max(30, int(interval_entry.get().strip() or "120"))
            except ValueError:
                messagebox.showerror(APP_TITLE, "上报间隔必须是数字。", parent=dialog)
                return
            if not server or not token:
                messagebox.showerror(APP_TITLE, "服务器地址不能为空。", parent=dialog)
                return
            self.config["server"] = server
            self.config["token"] = token
            self.config["interval"] = interval
            write_json(self.config_path, self.config)
            self.stop_event.set()
            self._refresh_info()
            self._start_worker()
            dialog.destroy()
            self._append_log("设置已更新，后台连接已重启")

        ttk.Button(fields, text="保存并重新连接", command=save).pack(side="right")
        ttk.Button(fields, text="取消", command=dialog.destroy).pack(side="right", padx=(0, 8))

    def close(self) -> None:
        self.stop_event.set()
        self.root.destroy()


class SetupWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_TITLE} · 安装")
        self.root.geometry("620x520")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        header = tk.Frame(self.root, bg=BG, padx=28, pady=22)
        header.pack(fill="x")
        tk.Label(header, text="安装 WorkFlow 设备客户端", bg=BG, fg=TEXT, font=("Microsoft YaHei UI", 20, "bold"), anchor="w").pack(fill="x")
        tk.Label(header, text="首次运行只需要设置一次，后续会自动连接和更新。", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", pady=(6, 0))
        form = tk.Frame(self.root, bg=PANEL, highlightbackground=LINE, highlightthickness=1, padx=22, pady=18)
        form.pack(fill="x", padx=28)
        self.server = self._field(form, "服务器地址", DEFAULT_SERVER)
        self.token = self._field(form, "设备令牌", "")
        storage_row = tk.Frame(form, bg=PANEL)
        storage_row.pack(fill="x", pady=(0, 12))
        tk.Label(storage_row, text="安装 / 存储位置", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x")
        storage_line = tk.Frame(storage_row, bg=PANEL)
        storage_line.pack(fill="x", pady=(4, 0))
        self.storage = tk.Entry(storage_line, bg=PANEL_2, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Microsoft YaHei UI", 10))
        self.storage.insert(0, str(DEFAULT_STORAGE))
        self.storage.pack(side="left", fill="x", expand=True, ipady=6)
        tk.Button(storage_line, text="选择", command=self.choose_folder, bg=PANEL_2, fg=TEXT, relief="flat", padx=12, pady=5, cursor="hand2").pack(side="right", padx=(8, 0))
        self.desktop_shortcut = tk.BooleanVar(value=True)
        self.autostart = tk.BooleanVar(value=False)
        tk.Checkbutton(form, text="创建桌面快捷方式", variable=self.desktop_shortcut, bg=PANEL, fg=TEXT, selectcolor=PANEL_2, activebackground=PANEL, activeforeground=TEXT, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(0, 4))
        tk.Checkbutton(form, text="开机自动启动", variable=self.autostart, bg=PANEL, fg=TEXT, selectcolor=PANEL_2, activebackground=PANEL, activeforeground=TEXT, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.status = tk.Label(self.root, text="", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w")
        self.status.pack(fill="x", padx=28, pady=(12, 0))
        actions = tk.Frame(self.root, bg=BG, padx=28, pady=14)
        actions.pack(fill="x")
        tk.Button(actions, text="安装并启动", command=self.install, bg=ACCENT, fg="#fff", relief="flat", padx=20, pady=9, font=("Microsoft YaHei UI", 10, "bold"), cursor="hand2").pack(side="right")
        tk.Button(actions, text="退出", command=self.root.destroy, bg=PANEL_2, fg=TEXT, relief="flat", padx=16, pady=9, font=("Microsoft YaHei UI", 10), cursor="hand2").pack(side="right", padx=(0, 8))

    def _field(self, parent, label, value):
        tk.Label(parent, text=label, bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x")
        entry = tk.Entry(parent, bg=PANEL_2, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Microsoft YaHei UI", 10))
        entry.insert(0, value)
        entry.pack(fill="x", pady=(4, 12), ipady=6)
        return entry

    def choose_folder(self):
        selected = filedialog.askdirectory(initialdir=str(DEFAULT_STORAGE), title="选择安装 / 存储位置")
        if selected:
            self.storage.delete(0, "end")
            self.storage.insert(0, selected)

    def install(self):
        server = self.server.get().strip().rstrip("/")
        token = self.token.get().strip()
        storage = Path(self.storage.get().strip())
        if not server or not token:
            self.status.configure(text="请填写服务器地址和设备令牌", fg=BAD)
            return
        try:
            storage.mkdir(parents=True, exist_ok=True)
            target = storage / "WorkFlowDeviceClient.exe"
            source = source_executable()
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
            config_path = storage / "client_config.json"
            config = {
                "server": server,
                "token": token,
                "interval": 120,
                "version": client_main.CLIENT_VERSION,
            }
            write_json(config_path, config)
            write_json(
                storage / "current.json",
                {"version": client_main.CLIENT_VERSION, "path": "WorkFlowDeviceClient.exe"},
            )
            write_json(
                POINTER,
                {
                    "install_dir": str(storage),
                    "exe": str(target),
                    "config": str(config_path),
                },
            )
            if self.desktop_shortcut.get():
                create_shortcut(
                    target,
                    Path(os.environ.get("USERPROFILE", str(Path.home())))
                    / "Desktop"
                    / "WorkFlow 设备客户端.lnk",
                )
            if self.autostart.get():
                create_shortcut(
                    target,
                    APPDATA
                    / "Microsoft"
                    / "Windows"
                    / "Start Menu"
                    / "Programs"
                    / "Startup"
                    / "WorkFlow 设备客户端.lnk",
                )
            self.status.configure(text="安装完成，正在启动客户端…", fg=OK)
            subprocess.Popen([str(target), "--config", str(config_path)])
            self.root.after(400, self.root.destroy)
        except Exception as exc:
            self.status.configure(text=f"安装失败：{exc}", fg=BAD)


def launch_installed() -> bool:
    pointer = read_json(POINTER)
    target = Path(str(pointer.get("exe") or ""))
    config = Path(str(pointer.get("config") or ""))
    if target.is_file() and config.is_file():
        if target.resolve() != Path(sys.executable).resolve():
            subprocess.Popen([str(target), "--config", str(config)])
            return True
    return False


def main() -> None:
    install_root = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent
    )
    config_path = install_root / "client_config.json"
    config = read_json(config_path, {})
    if not config and launch_installed():
        return
    root = tk.Tk()
    if config:
        active = client_main.active_main(install_root)
        if active:
            subprocess.Popen([str(active), "--config", str(config_path)])
            root.destroy()
            return
        ClientWindow(root, install_root, config_path, config)
    else:
        SetupWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
