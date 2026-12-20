"""StreamDownloader 簡易 GUI（tkinter）

取代手寫的 .cmd：常用選項以表單設定，設定值存在「文件\\StreamDownloader\\config.json」，
下次開啟自動帶入（密碼預設不儲存；勾選「記住密碼」時以 Windows DPAPI 加密後儲存）。下載本身呼叫 streamdl.adownload，與 CLI 行為相同。
"""
import os
import queue
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Any, Optional

from streamdl import __version__
from streamdl.core.options import Options
from streamdl.utils import runlog
from streamdl.utils.log import AskRequest
from streamdl.utils.paths import default_log_dir

from . import config, secret, unlock
from .runner import DownloadRunner

ICON_PATH = Path(__file__).with_name("assets") / "icon.ico"

# (選項名稱, 顯示名稱, 滑鼠停留時的說明)
CHECKS = [
    ("media", "下載影音", "下載影音串流；關閉時只下載活動資訊與圖片"),
    ("attachment", "下載附件", "活動資訊、票券資訊、圖片等"),
    ("backfill", "回溯", "嘗試下載播放清單以外、伺服器上仍存在的較早片段"),
    ("decrypt", "同步解密", "下載中同步解密 AES-128 片段"),
    ("merge", "合併", "完成後以 ffmpeg 合併成單一檔案"),
    ("keep_backup", "保留備份", "保留 backup 資料夾（原始片段、續傳進度）；\n"
                              "關閉時在成功完成後刪除，有開同步解密則保留解密後的檔案"),
    ("wait", "等待開播", "直播尚未開始時等待開播"),
]
CHECKS_PER_ROW = len(CHECKS)    # 全部排成一列
ADVANCED = [
    ("proxy", "代理伺服器"),
    ("cookies", "cookies 檔案或字串"),
    ("key", "解密金鑰"),
    ("ffmpeg", "ffmpeg 路徑"),
]
DEBUG_CHECKS = [
    ("verbose", "顯示詳細除錯訊息"),
    ("log_file", "寫入記錄檔（回報問題時附上）"),
]
LEVEL_TAGS ={"DEBUG": "debug", "INFO": "info", "WARNING": "warning", "ERROR": "error"}
POLL_MS = 100


def _option_default(name: str) -> Any:
    return Options.model_fields[name].get_default(call_default_factory=True)


class App(tk.Tk):
    def __init__(self, settings_path: Optional[Path] = None):
        super().__init__()
        self.settings_path = settings_path or config.config_path()
        self.settings = config.load(self.settings_path)
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.runner: Optional[DownloadRunner] = None
        self.rows: dict[int, str] = {}      # 進度 id → Treeview item
        self.vars: dict[str, tk.Variable] = {}
        self.unlocked: set[str] = set(self.settings.get("unlocked") or [])
        self.check_widgets: dict[str, ttk.Checkbutton] = {}
        self.plugin_widgets: list[tk.Widget] = []

        self.title(f"StreamDownloader {__version__}")
        self._set_icon()
        self.minsize(840, 600)
        geometry = self.settings["window"].get("geometry")
        self.geometry(geometry if isinstance(geometry, str) else "920x820")
        self._build()
        self._load_into_form()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(POLL_MS, self._poll)

    # ================= 版面 =================
    def _build(self) -> None:
        pad = {"padx": 6, "pady": 3}
        root = ttk.Frame(self, padding=8)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)

        # --- 網址列 ---
        top = ttk.Frame(root)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="網址").grid(row=0, column=0, **pad)
        self.url_var = tk.StringVar()
        url_entry = ttk.Entry(top, textvariable=self.url_var)
        url_entry.grid(row=0, column=1, sticky="ew", **pad)
        url_entry.bind("<Return>", lambda _e: self._start())
        url_entry.focus_set()
        self.start_btn = ttk.Button(top, text="開始下載", command=self._start)
        self.start_btn.grid(row=0, column=2, **pad)
        self.stop_btn = ttk.Button(top, text="停止", command=self._stop, state="disabled")
        self.stop_btn.grid(row=0, column=3, **pad)
        ttk.Label(top, text="網址留空：開啟瀏覽器，手動前往播放頁面", foreground="gray").grid(
            row=1, column=1, sticky="w", padx=6)

        # --- 基本設定 ---
        basic = ttk.LabelFrame(root, text="設定", padding=6)
        basic.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        basic.columnconfigure(1, weight=1)

        self._path_row(basic, 0, "output", "輸出資料夾", directory=True)
        ttk.Label(basic, text="畫質").grid(row=1, column=0, sticky="w", **pad)
        quality_frame = ttk.Frame(basic)
        quality_frame.grid(row=1, column=1, columnspan=2, sticky="w")
        self.vars["quality"] = tk.IntVar()
        ttk.Spinbox(quality_frame, from_=0, to=20, width=5, textvariable=self.vars["quality"]).pack(side="left", **pad)
        ttk.Label(quality_frame, text="0 為最高").pack(side="left")
        ttk.Label(quality_frame, text="    瀏覽器").pack(side="left")
        self.vars["browser"] = tk.StringVar()
        ttk.Combobox(quality_frame, values=["auto", "always", "never"], state="readonly", width=8,
                     textvariable=self.vars["browser"]).pack(side="left", **pad)

        checks = ttk.Frame(basic)
        checks.grid(row=2, column=0, columnspan=3, sticky="w")
        for name, label, tip in CHECKS:
            self.vars[name] = tk.BooleanVar()
            self.check_widgets[name] = ttk.Checkbutton(checks, text=label, variable=self.vars[name])
            Tooltip(self.check_widgets[name], tip)

        ttk.Label(basic, text="網站帳號").grid(row=3, column=0, sticky="w", **pad)
        account_frame = ttk.Frame(basic)
        account_frame.grid(row=3, column=1, columnspan=2, sticky="ew")
        account_frame.columnconfigure(0, weight=1)
        account_frame.columnconfigure(2, weight=1)
        self.vars["account"] = tk.StringVar()
        ttk.Entry(account_frame, textvariable=self.vars["account"]).grid(row=0, column=0, sticky="ew", **pad)
        ttk.Label(account_frame, text="密碼").grid(row=0, column=1)
        self.password_var = tk.StringVar()
        ttk.Entry(account_frame, textvariable=self.password_var, show="●").grid(row=0, column=2, sticky="ew", **pad)
        self.remember_password = tk.BooleanVar(value=False)
        ttk.Checkbutton(account_frame, text="記住密碼（以 Windows 帳號加密）" if secret.available() else "記住密碼（此系統不支援）",
                        variable=self.remember_password,
                        state="normal" if secret.available() else "disabled").grid(row=0, column=3, **pad)

        # --- 進階（可收合）---
        self.advanced_shown = tk.BooleanVar(value=False)
        ttk.Checkbutton(root, text="顯示進階設定", variable=self.advanced_shown,
                        command=self._toggle_advanced).grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.advanced = ttk.Frame(root, padding=(6, 0))
        self.advanced.columnconfigure(1, weight=1)
        for i, (name, label) in enumerate(ADVANCED):
            if name in ("cookies", "ffmpeg"):
                self._path_row(self.advanced, i, name, label, directory=False)
            else:
                self.vars[name] = tk.StringVar()
                ttk.Label(self.advanced, text=label).grid(row=i, column=0, sticky="w", **pad)
                ttk.Entry(self.advanced, textvariable=self.vars[name]).grid(row=i, column=1, sticky="ew", **pad)
        row = len(ADVANCED)
        debug = ttk.Frame(self.advanced)
        debug.grid(row=row, column=0, columnspan=3, sticky="w")
        for name, label in DEBUG_CHECKS:
            self.vars[name] = tk.BooleanVar()
            ttk.Checkbutton(debug, text=label, variable=self.vars[name]).pack(side="left", **pad)
        self._path_row(self.advanced, row + 1, "log_dir", "記錄檔資料夾", directory=True)
        self.vars["plugins"] = tk.StringVar()
        self.plugin_widgets = [
            ttk.Label(self.advanced, text="外掛資料夾"),
            ttk.Entry(self.advanced, textvariable=self.vars["plugins"]),
            ttk.Button(self.advanced, text="新增…", command=self._add_plugin_dir),
        ]
        for col, widget in enumerate(self.plugin_widgets):
            widget.grid(row=row + 2, column=col, sticky="ew" if col == 1 else "w", **pad)
        ttk.Button(self.advanced, text="解鎖功能…", command=self._unlock).grid(row=row + 3, column=0, sticky="w", **pad)
        self._apply_locks()

        # --- 進度 ---
        body = ttk.PanedWindow(root, orient="vertical")
        body.grid(row=4, column=0, sticky="nsew", pady=(6, 0))
        tree_frame = ttk.Frame(body)
        self.tree = ttk.Treeview(tree_frame, columns=("progress", "status"), height=5)
        self.tree.heading("#0", text="項目")
        self.tree.heading("progress", text="進度")
        self.tree.heading("status", text="狀態")
        self.tree.column("#0", width=520, stretch=True)
        self.tree.column("progress", width=160, stretch=False, anchor="e")
        self.tree.column("status", width=80, stretch=False, anchor="center")
        self.tree.pack(fill="both", expand=True)
        body.add(tree_frame, weight=1)

        self.log = ScrolledText(body, height=10, state="disabled", wrap="char")
        self.log.tag_configure("debug", foreground="gray")
        self.log.tag_configure("warning", foreground="#b8860b")
        self.log.tag_configure("error", foreground="red")
        self.log.tag_configure("success", foreground="green")
        body.add(self.log, weight=2)

        # --- 底部 ---
        bottom = ttk.Frame(root)
        bottom.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(bottom, text="開啟輸出資料夾", command=self._open_output).pack(side="left")
        ttk.Button(bottom, text="開啟設定檔資料夾", command=lambda: _open_path(self.settings_path.parent)).pack(
            side="left", padx=6)
        ttk.Button(bottom, text="開啟記錄資料夾", command=self._open_logs).pack(side="left")
        ttk.Label(bottom, text=f"設定檔：{self.settings_path}", foreground="gray").pack(side="left", padx=6)

    def _path_row(self, parent, row: int, name: str, label: str, directory: bool) -> None:
        self.vars[name] = tk.StringVar()
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=3)
        ttk.Entry(parent, textvariable=self.vars[name]).grid(row=row, column=1, sticky="ew", padx=6, pady=3)

        def browse():
            current = self.vars[name].get()
            if directory:
                chosen = filedialog.askdirectory(initialdir=current or None, parent=self)
            else:
                chosen = filedialog.askopenfilename(initialdir=str(Path(current).parent) if current else None,
                                                    parent=self)
            if chosen:
                self.vars[name].set(str(Path(chosen)))
        ttk.Button(parent, text="瀏覽…", command=browse).grid(row=row, column=2, padx=6, pady=3)

    def _set_icon(self) -> None:
        """視窗與工作列圖示（exe 內由 spec 的 datas 帶入；找不到時沿用預設圖示）"""
        icon = ICON_PATH
        if icon.is_file() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(icon))      # default：對話框等子視窗也使用
            except tk.TclError:
                pass

    # ================= 代碼解鎖 =================
    def is_locked(self, feature: str) -> bool:
        return feature in unlock.FEATURES and feature not in self.unlocked

    def _apply_locks(self) -> None:
        """依解鎖狀態顯示 / 隱藏功能"""
        for widget in self.check_widgets.values():
            widget.grid_forget()
        visible = [w for name, w in self.check_widgets.items() if not self.is_locked(name)]
        for i, widget in enumerate(visible):
            widget.grid(row=i // CHECKS_PER_ROW, column=i % CHECKS_PER_ROW, sticky="w", padx=6, pady=3)
        for widget in self.plugin_widgets:
            if self.is_locked("plugins"):
                widget.grid_remove()
            else:
                widget.grid()

    def _unlock(self) -> None:
        code = simpledialog.askstring("解鎖功能", "請輸入代碼：", parent=self)
        if not code:
            return
        features = unlock.features_for(code)
        if not features:
            messagebox.showerror("解鎖功能", "代碼不正確", parent=self)
            return
        new = [f for f in features if f not in self.unlocked]
        self.unlocked.update(features)
        self._apply_locks()
        self.save_settings()
        names = "、".join(unlock.FEATURES[f] for f in features)
        messagebox.showinfo("解鎖功能", f"已解鎖：{names}" if new else f"已經解鎖過：{names}", parent=self)

    def _toggle_advanced(self) -> None:
        if self.advanced_shown.get():
            self.advanced.grid(row=3, column=0, sticky="ew")
        else:
            self.advanced.grid_remove()

    def _add_plugin_dir(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="選擇外掛資料夾")
        if not chosen:
            return
        dirs = [d for d in self.vars["plugins"].get().split(";") if d.strip()]
        if str(Path(chosen)) not in dirs:
            dirs.append(str(Path(chosen)))
        self.vars["plugins"].set(";".join(dirs))

    # ================= 設定 ⇄ 表單 =================
    def _load_into_form(self) -> None:
        saved = self.settings["options"]
        for name, var in self.vars.items():
            value = saved.get(name, _option_default(name))
            try:
                var.set(value if value is not None else "")
            except tk.TclError:
                var.set(_option_default(name))
        if self.settings["window"].get("advanced"):
            self.advanced_shown.set(True)
            self._toggle_advanced()
        token = self.settings["credentials"].get("password_dpapi")
        if token:
            password = secret.decrypt(token)
            if password is None:
                self.settings["credentials"] = {}
                self.after(0, lambda: self._append_log(
                    "已儲存的密碼無法解密（可能換了電腦或 Windows 使用者），請重新輸入", "warning"))
            else:
                self.password_var.set(password)
                self.remember_password.set(True)

    def form_options(self) -> dict[str, Any]:
        """表單內容 → adownload 參數；空白的文字欄位使用預設值"""
        options: dict[str, Any] = {}
        for name, var in self.vars.items():
            try:
                value = var.get()
            except tk.TclError:     # Spinbox 內容不是數字
                value = _option_default(name)
            if isinstance(value, str):
                value = value.strip()
                if not value and _option_default(name) not in ("", None):
                    continue
            options[name] = value
        if options.get("proxy") == "":
            options.pop("proxy")
        if self.is_locked("backfill"):
            options["backfill"] = False
        if self.is_locked("plugins"):
            options["plugins"] = ""
        if self.password_var.get():
            options["password"] = self.password_var.get()
        return options

    def save_settings(self) -> None:
        options = self.form_options()
        password = options.pop("password", "")
        self.settings["options"] = options
        self.settings["window"] = {"geometry": self.geometry(), "advanced": self.advanced_shown.get()}
        self.settings["unlocked"] = sorted(self.unlocked)
        self.settings["credentials"] = {}
        if self.remember_password.get() and password and secret.available():
            try:
                self.settings["credentials"] = {"password_dpapi": secret.encrypt(password)}
            except OSError as e:
                self._append_log(f"密碼加密失敗，未儲存：{e}", "warning")
        try:
            config.save(self.settings, self.settings_path)
        except OSError as e:
            self._append_log(f"無法儲存設定檔：{e}", "warning")

    # ================= 下載 =================
    def _start(self) -> None:
        if self.runner and self.runner.is_alive():
            return
        options = self.form_options()
        try:
            Options(url=self.url_var.get().strip(), **options)     # 先檢查（例如金鑰格式），錯誤直接顯示
        except Exception as e:
            messagebox.showerror("設定有誤", _validation_message(e), parent=self)
            return
        self.save_settings()
        Path(options.get("output", "downloads")).mkdir(parents=True, exist_ok=True)
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        url = self.url_var.get().strip()
        self._append_log(f"開始：{url or '（開啟瀏覽器監控）'}", "info")
        self.runner = DownloadRunner(url, options, self.events)
        self.runner.start()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal", text="停止")

    def _stop(self) -> None:
        if not (self.runner and self.runner.is_alive()):
            return
        if self.stop_btn.cget("text") == "停止":
            self.runner.soft_stop()
            self._append_log("停止追蹤新片段，等待進行中的下載完成並合併（再按一次強制停止）", "warning")
            self.stop_btn.configure(text="強制停止")
        else:
            self.runner.force_stop()
            self._append_log("強制停止；已下載的片段會保留，重新下載相同網址可續傳", "warning")
            self.stop_btn.configure(state="disabled")

    def _finished(self) -> None:
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled", text="停止")

    # ================= 背景事件 =================
    def _poll(self) -> None:
        try:
            while True:
                item = self.events.get_nowait()
                self._handle(item)
        except queue.Empty:
            pass
        self.after(POLL_MS, self._poll)

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "event":
            self._handle_event(item[1])
        elif kind == "ask":
            self._handle_ask(item[1], item[2])
        elif kind == "done":
            self._show_result(item[1])
            self._finished()
        elif kind == "cancelled":
            self._append_log("已中斷", "warning")
            self._finished()
        elif kind == "failed":
            self._append_log(f"發生未預期的錯誤：{item[1]}", "error")
            if runlog.LAST_PATH:
                self._append_log(f"詳細記錄（含完整錯誤追蹤）：{runlog.LAST_PATH}（回報問題時請附上）", "warning")
            self._finished()

    def _handle_event(self, event: dict[str, Any]) -> None:
        if event["type"] == "log":
            if event["level"] == "DEBUG" and not self.vars["verbose"].get():
                return
            self._append_log(event["message"], LEVEL_TAGS.get(event["level"], "info"))
            return
        pid, status = event["id"], event["status"]
        text = event.get("description") or ""
        row = self.rows.get(pid)
        if row is None:
            row = self.tree.insert("", "end", text=text)
            self.rows[pid] = row
        values = {"started": "進行中", "running": "進行中", "finished": "完成", "error": "失敗"}
        if status in ("started", "running"):
            self.tree.item(row, text=text, values=(_progress_text(event), values[status]))
        else:
            self.tree.item(row, values=(self.tree.set(row, "progress"), values[status]))
            self._append_log(text, "success" if status == "finished" else "error")
        self.tree.see(row)

    def _handle_ask(self, request: AskRequest, future) -> None:
        if future.done():       # 下載已停止，詢問已取消
            return
        self.bell()
        if request.kind == "confirm":
            answer = "y" if messagebox.askyesno("StreamDownloader", request.prompt, parent=self) else "n"
        else:
            answer = simpledialog.askstring("StreamDownloader", request.prompt, parent=self,
                                            show="●" if request.secret else None,
                                            initialvalue=None if request.secret else request.default)
        if not future.done():
            future.set_result(answer)

    def _show_result(self, result) -> None:
        if result.ok:
            self._append_log("全部完成", "success")
            for path in result.files:
                self._append_log(f"  {path}", "success")
            return
        if result.error:
            self._append_log(result.error, "error")
        for stream in result.streams:
            if not stream.ok:
                reason = stream.error or f"{len(stream.failed)} 個片段失敗"
                self._append_log(f"未完成：{stream.title}（{reason}）", "warning")
        self._append_log("部分項目未完成；重新下載相同網址可續傳", "warning")

    def _append_log(self, message: str, tag: str = "info") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    # ================= 其他 =================
    def log_dir(self) -> Path:
        return Path(self.vars["log_dir"].get().strip() or default_log_dir())

    def _open_logs(self) -> None:
        _open_path(self.log_dir())

    def _open_output(self) -> None:
        output = Path(self.vars["output"].get() or "downloads")
        output.mkdir(parents=True, exist_ok=True)
        _open_path(output)

    def _on_close(self) -> None:
        if self.runner and self.runner.is_alive():
            if not messagebox.askyesno("StreamDownloader", "下載進行中，確定要結束嗎？\n已下載的片段會保留，之後可續傳。",
                                       parent=self):
                return
            self.runner.force_stop()
            self.runner.thread.join(timeout=5)
        self.save_settings()
        self.destroy()


class Tooltip:
    """滑鼠停留時顯示說明"""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 400):
        self.widget, self.text, self.delay_ms = widget, text, delay_ms
        self.tip: Optional[tk.Toplevel] = None
        self.job: Optional[str] = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self.job = self.widget.after(self.delay_ms, self._show)

    def _cancel(self) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None

    def _show(self) -> None:
        if self.tip or not self.widget.winfo_ismapped():
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, justify="left", background="#ffffe0", relief="solid",
                 borderwidth=1, padx=6, pady=3).pack()

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self.tip:
            self.tip.destroy()
            self.tip = None


def _progress_text(event: dict[str, Any]) -> str:
    completed, total = event.get("completed"), event.get("total")
    if completed is None:
        return ""
    if not total:
        return f"{completed:g}"
    return f"{completed:g}/{total:g}（{min(completed / total, 1):.0%}）"


def _validation_message(e: Exception) -> str:
    errors = getattr(e, "errors", None)
    if callable(errors):
        return "\n".join(str(err["msg"]).removeprefix("Value error, ") for err in errors())
    return str(e)


def _open_path(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)      # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _prepare_windowed_process() -> None:
    """沒有主控台時（pythonw、視窗版 exe）的處理

    - sys.stdout / stderr 為 None：部分套件直接寫入會出錯，改導向 devnull
    - 子程序（ffmpeg、chromedriver、PowerShell）會各自跳出黑色主控台視窗：預設加上 CREATE_NO_WINDOW
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.platform != "win32":
        return
    import ctypes
    if ctypes.windll.kernel32.GetConsoleWindow():
        return      # 從終端機啟動：子程序共用這個主控台，不會跳出新視窗
    original_init = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        flags = kwargs.get("creationflags", 0)
        if not flags & (subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS):
            kwargs["creationflags"] = flags | subprocess.CREATE_NO_WINDOW
        original_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = init


def main() -> None:
    _prepare_windowed_process()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # 高解析度螢幕下文字不模糊
        except Exception:
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
