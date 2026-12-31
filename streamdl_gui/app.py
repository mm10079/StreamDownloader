"""StreamDownloader GUI（tkinter）：下載佇列＋分頁設定

常用選項在「設定」分頁，設定值存在「文件\\StreamDownloader\\config.json」，下次開啟自動帶入
（密碼預設不儲存；勾選「記住密碼」時以 Windows DPAPI 加密後儲存）。下載本身呼叫 streamdl.adownload，與 CLI 行為相同。
畫面由 self.vars（表單）與 self.queue（任務）決定，切換配色時整個重建，任務不受影響。
"""
import gc
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from collections import deque
from pathlib import Path
from tkinter import filedialog
from typing import Any, Optional

from streamdl import __release_date__, __version__
from streamdl.core.options import Options
from streamdl.session.cookies import is_cookie_path, load_user_cookies, parse_cookies
from streamdl.utils import runlog
from streamdl.utils.log import AskRequest
from streamdl.utils.paths import default_log_dir, long_path, path_isdir

from . import config, files, plugins, preview, secret, sites, tasks, theme, unlock, update
from .runner import DownloadRunner
from .widgets import (Button, Check, Link, PopupMenu, QueueList, Row, Scrollbar, Segmented, Style, Stepper, TabBar,
                      entry, one_line)

ICON_PATH = Path(__file__).with_name("assets") / "icon.ico"

# (選項名稱, 顯示名稱, 說明)
CHECKS = [
    ("media", "下載影音", "下載影音串流；關閉時只下載活動資訊與圖片"),
    ("attachment", "下載附件", "活動資訊、票券資訊、圖片等"),
    ("backfill", "回溯", "嘗試下載播放清單以外、伺服器上仍存在的較早片段"),
    ("decrypt", "同步解密", "下載中同步解密 AES-128 片段"),
    ("merge", "合併", "完成後以 ffmpeg 合併成單一檔案"),
    ("keep_backup", "保留備份", "保留 backup 資料夾（原始片段、續傳進度）；關閉時在成功完成後刪除，有開同步解密則保留解密後的檔案"),
    ("wait", "等待開播", "直播尚未開始時等待開播"),
]
ADVANCED = [
    ("proxy", "代理伺服器", None),
    ("cookies", "cookies 檔案或內容", "file"),
    ("key", "解密金鑰", None),
    ("ffmpeg", "ffmpeg 路徑", "file"),
]
DEBUG_CHECKS = [
    ("verbose", "顯示詳細除錯訊息", ""),
    ("log_file", "寫入記錄檔（回報問題時附上）", ""),
]
PLUGIN_TAB = "外掛"           # 需解鎖「外掛」才顯示
TABS = ["一般", "下載內容", "網站帳號", "網路與解密", "除錯與記錄", PLUGIN_TAB, "關於與更新"]
PAGES = ["下載佇列", "設定", "支援"]
# 支援頁的小標籤：(文字色, 底色)
TAG_COLORS = {"原生": ("queue", "queue_bg"), "外掛": ("live", "live_bg"), "需要登入": ("wait", "wait_bg")}
QUALITY_MODES = [("highest", "最高"), ("lowest", "最低"), ("index", "輸入次序"), ("ask", "手動選擇")]
MAX_CONCURRENCY = 32
LEVEL_TAGS = {"DEBUG": "debug", "INFO": "info", "WARNING": "warning", "ERROR": "error"}
LOG_COLORS = {"debug": "dim", "info": "text", "warning": "wait", "error": "err", "success": "done"}
LOG_LIMIT = 2000
POLL_MS = 100
EMPTY_TEXT = "佇列是空的\n\n按「新增下載」，或在視窗內按 Ctrl+V 貼上網址\n網址留空會開啟瀏覽器，手動前往播放頁面"


def _modified(item: "plugins.Installed") -> int:
    try:
        return os.stat(long_path(item.path / plugins.MANIFEST)).st_mtime_ns
    except OSError:
        return 0


def _size(value: int) -> str:
    return f"{value / 1024 / 1024:.1f} MB" if value >= 1024 * 1024 else f"{max(value // 1024, 1)} KB"


def _option_default(name: str) -> Any:
    return Options.model_fields[name].get_default(call_default_factory=True)


class App(tk.Tk):
    def __init__(self, settings_path: Optional[Path] = None, check_updates: bool = False):
        super().__init__()
        self.settings_path = settings_path or config.config_path()
        self.settings = config.load(self.settings_path)
        self.unlocked: set[str] = set(self.settings.get("unlocked") or [])
        self.fonts = Style.make_fonts(self)
        self.queue = tasks.TaskQueue(self._start_runner, self.settings["ui"]["max_tasks"])
        self.logs: "deque[tuple[Optional[int], str, str]]" = deque(maxlen=LOG_LIMIT)
        self.ui_events: "queue.Queue[tuple]" = queue.Queue()     # 更新檢查 / 下載執行緒 → GUI
        self.asks: "deque[tuple]" = deque()                      # (task, AskRequest, future)
        self.ask_window: Optional[tk.Toplevel] = None
        self.ask_future = None
        self.add_window: Optional[tk.Toplevel] = None
        self.update_window: Optional[tk.Toplevel] = None
        self.notice_window: Optional[tk.Toplevel] = None
        self.confirming_close = False
        self.modal_depth = 0            # 開啟中的對話框數（期間不套用更新）
        self.menu: Optional[PopupMenu] = None
        self.account_window: Optional[tk.Toplevel] = None
        self.previews: dict[int, preview.Session] = {}      # {任務 id: 播放器與本機服務}
        self.accounts: dict[str, dict] = {}     # {網站: {"account", "password", "remember"}}
        self.legacy: Optional[dict] = None      # 舊版的單一帳號：由使用者指定網站後才使用
        self.release: Optional[update.Release] = None
        self.update_state = ""          # "" / checking / available / downloading / ready
        self.update_text = "尚未檢查"
        self.update_percent = 0
        self.page, self.tab = PAGES[0], TABS[0]
        self.selected: Optional[int] = None
        self.log_expanded = False
        self.root: Optional[tk.Frame] = None
        self._init_vars()
        self._init_plugins()

        self.title(f"StreamDownloader {__version__}")
        self._set_icon()
        self.style = self._make_style()
        self.minsize(self.style.px(420), self.style.px(520))
        geometry = self.settings["window"].get("geometry")
        self.geometry(geometry if isinstance(geometry, str) else f"{self.style.px(920)}x{self.style.px(660)}")
        if self.settings["cookies_plaintext"]:      # 舊版存的明文 cookies：立刻改寫成加密的
            try:
                config.save(self.settings, self.settings_path)
            except OSError as e:
                self.settings["cookies_problem"] = f"無法改寫設定檔，舊的明文 cookies 還在：{e}"
        self._load_accounts()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        for sequence in ("<Control-v>", "<Control-V>"):
            self.bind_all(sequence, self._on_paste)
        self.after(POLL_MS, self._poll)
        if self.plugin_loaded:
            self.after(50, self._sites)     # 啟動時就載入已安裝的外掛，失敗原因可在外掛頁看到
        if check_updates and self.settings["ui"]["check_updates"]:
            self.after(800, lambda: self.check_update(manual=False))
        self.after(300, self._warn_output_fallback)
        if self.settings["cookies_problem"]:
            self._append_log(self.settings["cookies_problem"], "warning")
            self.after(400, lambda: self._notice("cookies", self.settings["cookies_problem"], link=False))

    def _warn_output_fallback(self) -> None:
        """程式所在位置不能寫入、因而用回原本的預設位置時提示（同一位置只跳一次視窗）"""
        preferred = config.program_output()
        current = self.vars["output"].get().strip()
        if config.writable(preferred) or (current and not config.same_path(current, config.legacy_output())):
            return
        message = f"無法寫入程式所在位置：\n{preferred.parent}\n\n下載改存到：\n{config.legacy_output()}"
        self._append_log(" ".join(message.split()), "warning")
        if self.settings["output_notice"] != str(preferred):
            self.settings["output_notice"] = str(preferred)
            self._notice("輸出資料夾", message + "\n\n可在「設定 → 一般」改成其他資料夾。", link=False)
            self.save_settings()

    # ================= 狀態 =================
    def _init_vars(self) -> None:
        """表單變數只建立一次（畫面重建時沿用）。self.vars 的名稱就是 adownload 的參數"""
        kinds = {name: tk.BooleanVar for name, _, _ in CHECKS + DEBUG_CHECKS}
        kinds["quality"] = kinds["concurrency"] = tk.IntVar
        for name in ["output", "browser", "quality_mode", "log_dir", "plugins"] + [a[0] for a in ADVANCED]:
            kinds[name] = tk.StringVar
        self.vars: dict[str, tk.Variable] = {name: kind(self) for name, kind in kinds.items()}
        saved = dict(self.settings["options"])
        if "quality_mode" not in saved:         # 舊設定檔只有序號：0 就是最高
            saved["quality_mode"] = "index" if saved.get("quality") else "highest"
        for name, var in self.vars.items():
            value = saved.get(name, _option_default(name))
            try:
                var.set(value if value is not None else "")
            except tk.TclError:
                var.set(_option_default(name))
        ui = self.settings["ui"]
        self.theme_var = tk.StringVar(self, value=ui["theme"])
        self.player_var = tk.StringVar(self, value=ui["player"])
        self.max_tasks_var = tk.StringVar(self, value=str(ui["max_tasks"]))
        self.auto_update_var = tk.BooleanVar(self, value=ui["check_updates"])
        self.max_tasks_var.trace_add("write", lambda *_: self._apply_limit())

    def _init_plugins(self) -> None:
        """啟動時決定這次要載入哪些已安裝的外掛；之後的變更在重新啟動後生效"""
        self.plugins_dir = self.settings_path.parent / "plugins"
        plugins.cleanup(self.plugins_dir)
        self.plugin_loaded: dict[str, tuple[Path, int]] = {}    # {識別碼: (資料夾, plugin.json 修改時間)}
        if "plugins" in self.unlocked:
            self.plugin_loaded = {p.id: (p.path, _modified(p)) for p in plugins.installed(self.plugins_dir)
                                  if p.loadable}

    def _plugin_dirs(self) -> list[str]:
        """要交給核心的外掛資料夾：使用者指定的資料夾 + 啟動時啟用的已安裝外掛"""
        if self.is_locked("plugins"):
            return []
        chosen = [d.strip().strip('"') for d in self.vars["plugins"].get().split(";")]
        return [d for d in chosen if d] + [str(path) for path, _ in self.plugin_loaded.values() if path.is_dir()]

    def _load_accounts(self) -> None:
        def password_of(token, label: str) -> str:
            if not token:
                return ""
            password = secret.decrypt(token)
            if password is None:
                self.logs.append((None, f"{label}已儲存的密碼無法解密（可能換了電腦或 Windows 使用者），請重新輸入", "warning"))
                return ""
            return password

        for site, entry_ in self.settings.get("accounts", {}).items():
            password = password_of(entry_.get("password_dpapi"), f"{site} ")
            self.accounts[site] = {"account": entry_["account"], "password": password, "remember": bool(password)}
        account = str(self.settings["options"].get("account") or "")
        password = password_of(self.settings["credentials"].get("password_dpapi"), "舊版帳號")
        if account or password:
            self.legacy = {"account": account, "password": password, "remember": bool(password)}
            self.logs.append((None, "舊版設定中的帳號尚未指定網站，下載不會使用；請到「設定 → 網站帳號」指定", "warning"))

    def _apply_limit(self) -> None:
        try:
            self.queue.limit = int(self.max_tasks_var.get())
        except ValueError:
            return
        self.queue.schedule()
        self._refresh_queue()

    # ================= 版面 =================
    def _make_style(self) -> Style:
        return Style(self, theme.palette(self.theme_var.get()), self.fonts)

    def _build(self) -> None:
        self.style = self._make_style()
        s, c = self.style, self.style.c
        if self.root is not None:
            self.root.destroy()
        self.configure(bg=c["bg"])
        self.root = root = tk.Frame(self, bg=c["bg"])
        root.pack(fill="both", expand=True)
        self.check_widgets: dict[str, Check] = {}
        self.plugin_widgets: list[tk.Widget] = []

        # --- 標頭 ---
        header = tk.Frame(root, bg=c["panel"])
        header.pack(fill="x")
        self.nav: dict[str, tk.Frame] = {}
        for name in PAGES:
            item = tk.Frame(header, bg=c["panel"])
            item.pack(side="left", padx=(s.px(8), 0))
            label = tk.Label(item, text=name, bg=c["panel"], cursor="hand2", takefocus=1, padx=s.px(8),
                             pady=s.px(9), highlightthickness=1, highlightbackground=c["panel"],
                             highlightcolor=c["accent"])
            label.pack()
            tk.Frame(item, height=s.px(3), bg=c["panel"]).pack(fill="x")
            for sequence in ("<Button-1>", "<Return>", "<space>"):
                label.bind(sequence, lambda _e, n=name: self.show_page(n))
            self.nav[name] = item
        Button(header, s, "＋ 新增下載", self.open_add, primary=True).pack(side="right", padx=s.px(16))
        hint = tk.Label(header, text="Ctrl+V 貼上網址即可新增", font=s.fonts["small"], fg=c["dim"], bg=c["panel"])
        hint.pack(side="right")
        header.bind("<Configure>", lambda e: hint.pack_forget() if e.width < s.px(640)
                    else hint.pack(side="right"))
        tk.Frame(root, height=1, bg=c["line"]).pack(fill="x")

        self.banner = tk.Frame(root, bg=c["wait_bg"])
        self.body = tk.Frame(root, bg=c["bg"])
        self.body.pack(fill="both", expand=True)
        self.pages = {PAGES[0]: self._build_queue(), PAGES[1]: self._build_settings(),
                      PAGES[2]: tk.Frame(self.body, bg=c["bg"])}
        self._apply_locks()
        self.show_page(self.page)
        self._refresh_banner()
        theme.apply_titlebar(self, self.theme_var.get() == "dark")

    def show_page(self, name: str) -> None:
        if self.page == PAGES[1] and name != self.page:
            self.save_settings()
        self.page = name
        if name == PAGES[2]:
            self._render_support()
        elif name == PAGES[1]:
            self._render_accounts()
            self._render_plugins()
        c = self.style.c
        for key, item in self.nav.items():
            label, line = item.winfo_children()
            on = key == name
            label.configure(fg=c["text" if on else "dim"], font=self.fonts["nav_bold" if on else "nav"])
            line.configure(bg=c["accent" if on else "panel"])
        for key, frame in self.pages.items():
            if key == name:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

    def _build_queue(self) -> tk.Frame:
        s, c = self.style, self.style.c
        page = tk.Frame(self.body, bg=c["bg"])
        top = tk.Frame(page, bg=c["bg"])
        top.pack(fill="x", padx=s.px(16), pady=(s.px(8), s.px(6)))
        self.summary = tk.Label(top, font=s.fonts["small"], fg=c["dim"], bg=c["bg"])
        self.summary.pack(side="left")
        Link(top, s, "清除已完成", self._clear_done).pack(side="right")

        panel = tk.Frame(page, bg=c["panel"])
        panel.pack(side="bottom", fill="x")
        tk.Frame(panel, height=1, bg=c["line"]).pack(fill="x")
        head = tk.Frame(panel, bg=c["panel"])
        head.pack(fill="x", padx=s.px(16), pady=(s.px(4), 0))
        self.log_title = tk.Label(head, font=s.fonts["small"], fg=c["text"], bg=c["panel"], anchor="w")
        self.log_title.pack(side="left")
        self.log_toggle = Link(head, s, "", self._toggle_log)
        self.log_toggle.pack(side="right")
        self.log_all = Link(head, s, "顯示全部訊息", lambda: self._select(None))
        self.log = tk.Text(panel, height=3, state="disabled", wrap="char", font=s.fonts["small"], bg=c["panel"],
                           fg=c["text"], relief="flat", highlightthickness=0, padx=s.px(16), pady=s.px(4))
        for tag, color in LOG_COLORS.items():
            self.log.tag_configure(tag, foreground=c[color])
        self.log.pack(fill="x")

        self.list = QueueList(page, s, self._on_action, self._select, EMPTY_TEXT, self._open_menu)
        self.list.pack(fill="both", expand=True, padx=s.px(16), pady=(0, s.px(8)))
        self._render_log()
        self._refresh_queue()
        return page

    def _build_settings(self) -> tk.Frame:
        s, c = self.style, self.style.c
        page = tk.Frame(self.body, bg=c["bg"])
        self.tabbar = TabBar(page, s, TABS, self.tab, self._show_tab)
        self.tabbar.pack(fill="x", padx=s.px(16), pady=(s.px(10), 0))
        foot = tk.Frame(page, bg=c["bg"])
        foot.pack(side="bottom", fill="x", padx=s.px(16), pady=s.px(10))
        Button(foot, s, "開啟設定檔資料夾", lambda: _open_path(self.settings_path.parent)).pack(side="right")
        note = tk.Label(foot, text="離開設定頁或開始下載時自動儲存；新設定套用到之後開始的任務", font=s.fonts["small"],
                        fg=c["dim"], bg=c["bg"], justify="left", anchor="w")
        note.pack(side="left", fill="x", expand=True)
        note.bind("<Configure>", lambda e: note.configure(wraplength=e.width - 4))
        holder = tk.Frame(page, bg=c["panel"], highlightthickness=1, highlightbackground=c["line"])
        holder.pack(fill="both", expand=True, padx=s.px(16))
        self.panels = {}
        builders = (self._tab_general, self._tab_content, self._tab_account, self._tab_network,
                    self._tab_debug, self._tab_plugins, self._tab_about)
        for name, builder in zip(TABS, builders):
            frame = tk.Frame(holder, bg=c["panel"])
            frame.columnconfigure(1, weight=1)
            builder(frame)
            self.panels[name] = frame
        self._show_tab(self.tab)
        return page

    def _show_tab(self, name: str) -> None:
        self.tab = name
        if name == PLUGIN_TAB:
            self._render_plugins()
        for key, frame in self.panels.items():
            if key == name:
                frame.pack(fill="both", expand=True, padx=self.style.px(18), pady=self.style.px(14))
            else:
                frame.pack_forget()

    # ---------------- 表單元件 ----------------
    def _label(self, parent, text: str, row: int) -> tk.Label:
        s = self.style
        label = tk.Label(parent, text=text, font=s.fonts["body"], fg=s.c["text"], bg=parent["bg"], anchor="w")
        label.grid(row=row, column=0, sticky="w", pady=s.px(6), padx=(0, s.px(14)))
        return label

    def _note(self, parent, text: str) -> tk.Label:
        s = self.style
        return tk.Label(parent, text=text, font=s.fonts["small"], fg=s.c["dim"], bg=parent["bg"], anchor="w")

    def _field(self, parent, row: int, label: str, variable: tk.Variable, browse: Optional[str] = None,
               **kw) -> list[tk.Widget]:
        s = self.style
        widgets = [self._label(parent, label, row), entry(parent, s, variable, **kw)]
        widgets[1].grid(row=row, column=1, sticky="ew", ipady=s.px(3))
        if browse:
            button = Button(parent, s, "瀏覽…",
                            lambda: self._browse(variable, browse == "dir", parent.winfo_toplevel()))
            button.grid(row=row, column=2, sticky="w", padx=(s.px(8), 0))
            widgets.append(button)
        return widgets

    def _system_dialog(self, function, **kwargs) -> str:
        """系統的選擇檔案 / 資料夾視窗；開著時不套用更新"""
        self.modal_depth += 1
        try:
            return function(**kwargs)
        finally:
            self.modal_depth -= 1

    def _browse(self, variable: tk.Variable, directory: bool, parent=None) -> None:
        current = variable.get()
        if directory:
            chosen = self._system_dialog(filedialog.askdirectory, initialdir=current or None, parent=parent or self)
        else:
            chosen = self._system_dialog(filedialog.askopenfilename,
                                         initialdir=str(Path(current).parent) if current else None, parent=parent or self)
        if chosen:
            variable.set(str(Path(chosen)))

    def _spin_row(self, parent, row: int, label: str, variable, from_: int, to: int, note: str) -> None:
        self._label(parent, label, row)
        line = tk.Frame(parent, bg=parent["bg"])
        line.grid(row=row, column=1, columnspan=2, sticky="w")
        Stepper(line, self.style, variable, from_, to).pack(side="left")
        self._note(line, note).pack(side="left", padx=self.style.px(10))

    def _segment_row(self, parent, row: int, label: str, variable, choices, note: str = "", command=None) -> None:
        self._label(parent, label, row)
        line = tk.Frame(parent, bg=parent["bg"])
        line.grid(row=row, column=1, columnspan=2, sticky="w")
        Segmented(line, self.style, variable, choices, command).pack(side="left")
        if note:
            self._note(line, note).pack(side="left", padx=self.style.px(10))

    def _quality_rows(self, parent, row: int, mode: tk.Variable, number: tk.Variable, note: str) -> None:
        """畫質方式（占一列）與序號（只在「輸入次序」時顯示，占下一列）"""
        s = self.style
        self._label(parent, "畫質", row)
        choices = Segmented(parent, s, mode, QUALITY_MODES)
        choices.grid(row=row, column=1, columnspan=2, sticky="w")
        label = self._label(parent, "畫質次序", row + 1)
        line = tk.Frame(parent, bg=parent["bg"])
        line.grid(row=row + 1, column=1, columnspan=2, sticky="w")
        Stepper(line, s, number, 0, 20).pack(side="left")
        self._note(line, note).pack(side="left", padx=s.px(10))

        def toggle(*_) -> None:
            if line.winfo_exists():
                for widget in (label, line):
                    widget.grid() if mode.get() == "index" else widget.grid_remove()

        trace = mode.trace_add("write", toggle)
        line.bind("<Destroy>", lambda e: mode.trace_remove("write", trace) if e.widget is line else None)
        toggle()
        parent.bind("<Configure>", lambda e: choices.fit(e.width - label.winfo_reqwidth() - s.px(14)), add="+")

    def _tab_general(self, f) -> None:
        self._field(f, 0, "輸出資料夾", self.vars["output"], browse="dir")
        Link(f, self.style, "開啟輸出資料夾", self._open_output).grid(row=1, column=1, sticky="w")
        self._quality_rows(f, 2, self.vars["quality_mode"], self.vars["quality"], "0 為最高")
        self._segment_row(f, 4, "瀏覽器", self.vars["browser"],
                          [(v, v) for v in ("auto", "always", "never")], "auto：網站需要時才開啟")
        self._spin_row(f, 5, "同時進行任務", self.max_tasks_var, 1, tasks.MAX_LIMIT, "超過的任務排隊")
        self._spin_row(f, 6, "併發下載數", self.vars["concurrency"], 1, MAX_CONCURRENCY, "每個任務同時下載的片段數")
        self._segment_row(f, 7, "配色", self.theme_var, list(theme.THEME_NAMES.items()), command=self._change_theme)
        self._field(f, 8, "播放器", self.player_var, browse="file")
        self._note(f, "預覽播放用的 mpv.exe 或 vlc.exe；空白時自動尋找（mpv 優先）").grid(row=9, column=1,
                                                                             columnspan=2, sticky="w")

    def _tab_content(self, f) -> None:
        for i, (name, label, tip) in enumerate(CHECKS):
            widget = Check(f, self.style, label, self.vars[name], tip)
            widget.grid(row=i, column=0, columnspan=3, sticky="ew", pady=self.style.px(3))
            self.check_widgets[name] = widget

    def _tab_account(self, f) -> None:
        self.account_frame = f
        self._render_accounts()

    def _sites(self) -> tuple[list[sites.Site], dict[str, str]]:
        return sites.load(self._plugin_dirs())

    def _render_accounts(self) -> None:
        f = getattr(self, "account_frame", None)
        if f is None or not f.winfo_exists():
            return
        for child in f.winfo_children():
            child.destroy()
        s, c = self.style, self.style.c
        f.columnconfigure(1, weight=0)
        f.columnconfigure(0, weight=1)
        self.account_buttons: dict[str, dict[str, Button]] = {}

        def text(parent, value: str, font: str = "small", color: str = "dim") -> tk.Label:
            label = tk.Label(parent, text=value, font=s.fonts[font], fg=c[color], bg=parent["bg"], anchor="w",
                             justify="left")
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - 4, 100)))
            return label

        row = 0
        text(f, "每個網站各存一組，只會交給該網站；密碼以 Windows 帳號加密").grid(row=row, column=0, columnspan=2,
                                                                  sticky="ew")
        if self.legacy:
            row += 1
            box = tk.Frame(f, bg=c["wait_bg"])
            box.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(s.px(8), 0))
            Button(box, s, "刪除舊帳號", self._drop_legacy).pack(side="right", padx=s.px(8), pady=s.px(6))
            text(box, f"舊版帳號「{self.legacy['account'] or '（只有密碼）'}」尚未指定網站，下載不會使用", "small",
                 "text").pack(side="left", fill="x", expand=True, padx=s.px(8))
        # 帳密以 name 區分：同名的原生與外掛共用一列（取比對順序在前的），名稱不同的各自一列
        by_name: dict[str, sites.Site] = {}
        for found in self._sites()[0]:
            if found.login:
                by_name.setdefault(found.name, found)
        titles = [x.title for x in by_name.values()]
        for site in by_name.values():
            row += 1
            entry_ = self.accounts.get(site.name)
            info = tk.Frame(f, bg=f["bg"])
            info.grid(row=row, column=0, sticky="ew", pady=s.px(8))
            shown = site.title if titles.count(site.title) == 1 else f"{site.title}（{site.name}）"
            text(info, shown, "bold", "text").pack(fill="x")
            status = "未設定" if not entry_ else entry_["account"] + (
                "（密碼已記住）" if entry_["remember"] and entry_["password"] else
                "（密碼只保留到關閉程式）" if entry_["password"] else "（沒有密碼）")
            text(info, status).pack(fill="x")
            buttons = tk.Frame(f, bg=f["bg"])
            buttons.grid(row=row, column=1, sticky="e")
            made = {}
            if self.legacy:
                made["legacy"] = Button(buttons, s, "套用舊帳號", lambda n=site.name: self._assign_legacy(n))
            made["edit"] = Button(buttons, s, "設定", lambda x=site: self.open_account(x))
            if entry_:
                made["clear"] = Button(buttons, s, "清除", lambda n=site.name: self._set_account(n, None))
            for button in made.values():
                button.pack(side="left", padx=(s.px(6), 0))
            self.account_buttons[site.name] = made

    def _set_account(self, site: str, value: Optional[dict]) -> None:
        if value and value["account"]:
            self.accounts[site] = value
        else:
            self.accounts.pop(site, None)
        self.save_settings()
        self._render_accounts()

    def _assign_legacy(self, site: str) -> None:
        legacy, self.legacy = self.legacy, None
        self._set_account(site, legacy)

    def _drop_legacy(self) -> None:
        if self._message("刪除舊帳號", "確定刪除舊版設定中的帳號與密碼？",
                         [("刪除", True, True), ("取消", False, True)], cancel=False):
            self.legacy = None
            self.save_settings()
            self._render_accounts()

    def open_account(self, site: sites.Site) -> None:
        if self.account_window is not None and self.account_window.winfo_exists():
            self.account_window.destroy()
        s = self.style
        window, body, buttons = self._dialog(f"{site.title} 帳號")
        self.account_window = window
        body.columnconfigure(1, weight=1)
        current = self.accounts.get(site.name) or {"account": "", "password": "", "remember": False}
        account = tk.StringVar(window, current["account"])
        password = tk.StringVar(window, current["password"])
        remember = tk.BooleanVar(window, current["remember"])
        first = self._field(body, 0, "帳號", account, width=36)[1]
        self._field(body, 1, "密碼", password, show="●")
        text = "記住密碼（以 Windows 帳號加密）" if secret.available() else "記住密碼（此系統不支援）"
        Check(body, s, text, remember, enabled=secret.available()).grid(row=2, column=1, sticky="w", pady=s.px(6))

        def submit(_event=None) -> None:
            value = {"account": account.get().strip(), "password": password.get(), "remember": remember.get()}
            window.destroy()
            self._set_account(site.name, value)

        Button(buttons, s, "儲存", submit, primary=True).pack(side="right")
        Button(buttons, s, "取消", window.destroy).pack(side="right", padx=s.px(8))
        window.bind("<Return>", submit)
        window.bind("<Escape>", lambda _e: window.destroy())
        window.submit = submit
        window.fields = (account, password, remember)
        first.focus_set()

    def _tab_network(self, f) -> None:
        row = 0
        for name, label, browse in ADVANCED:
            extra = {}
            if name == "cookies":
                extra = {"paste": _cookies_paste, "describe": _cookies_summary,
                         "on_content": lambda text: self._check_cookies(text)}
            self._field(f, row, label, self.vars[name], browse=browse, **extra)
            row += 1
            if name == "cookies":
                line = tk.Frame(f, bg=f["bg"])
                line.grid(row=row, column=1, columnspan=2, sticky="w")
                self._note(line, "可貼上 JSON 等內容（加密儲存）").pack(side="left")
                Link(line, self.style, "清除", lambda: self.vars["cookies"].set("")).pack(side="left",
                                                                                       padx=self.style.px(10))
                row += 1

    def _check_cookies(self, source: str, parent=None) -> bool:
        """cookies 無法使用時說明原因（訊息不含內容）"""
        try:
            load_user_cookies(source)
        except (ValueError, OSError) as e:
            self._message("cookies 無法使用", str(e), parent=parent)
            return False
        return True

    def _tab_debug(self, f) -> None:
        for i, (name, label, _) in enumerate(DEBUG_CHECKS):
            Check(f, self.style, label, self.vars[name]).grid(row=i, column=0, columnspan=3, sticky="w",
                                                              pady=self.style.px(4))
        self._field(f, 2, "記錄檔資料夾", self.vars["log_dir"], browse="dir")
        Link(f, self.style, "開啟記錄資料夾", self._open_logs).grid(row=3, column=1, sticky="w")
        self.plugin_widgets = [
            self._label(f, "外掛資料夾", 4),
            entry(f, self.style, self.vars["plugins"]),
            Button(f, self.style, "新增…", self._add_plugin_dir),
        ]
        self.plugin_widgets[1].grid(row=4, column=1, sticky="ew", ipady=self.style.px(3))
        self.plugin_widgets[2].grid(row=4, column=2, sticky="w", padx=(self.style.px(8), 0))

    def _tab_about(self, f) -> None:
        s = self.style
        self._label(f, "目前版本", 0)
        line = tk.Frame(f, bg=f["bg"])
        line.grid(row=0, column=1, sticky="w")
        tk.Label(line, text=__version__, font=s.fonts["body"], fg=s.c["text"], bg=f["bg"]).pack(side="left")
        tk.Label(line, text=f"更新日期 {__release_date__}", font=s.fonts["small"], fg=s.c["dim"], bg=f["bg"]).pack(
            side="left", padx=(s.px(10), 0))
        self._label(f, "更新狀態", 1)
        self.update_label = tk.Label(f, font=s.fonts["bold"], fg=s.c["text"], bg=f["bg"], justify="left", anchor="w")
        self.update_label.grid(row=1, column=1, sticky="w")
        line = tk.Frame(f, bg=f["bg"])      # 按鈕獨立一列：和版本、日期同列時窄視窗會被擠掉
        line.grid(row=2, column=1, sticky="w", pady=s.px(4))
        Button(line, s, "立即檢查更新", self.check_update).pack(side="left")
        self.update_button = Button(line, s, "查看更新", self.open_update, primary=True)
        Check(f, s, "啟動時自動檢查更新", self.auto_update_var,
              "向本專案的 GitHub Releases 查詢最新版本；只通知，按下「下載更新」才會下載").grid(
            row=3, column=0, columnspan=3, sticky="ew", pady=s.px(10))
        Button(f, s, "解鎖測試功能…", self._unlock).grid(row=4, column=0, sticky="w", pady=s.px(10))

    def _change_theme(self) -> None:
        for window in (self.add_window, self.update_window, self.account_window, self.menu):
            if window is not None and window.winfo_exists():
                window.destroy()
        self.add_window = self.update_window = self.account_window = self.menu = None
        self._build()
        self.save_settings()

    def _set_icon(self) -> None:
        """視窗與工作列圖示（exe 內由 spec 的 datas 帶入；找不到時沿用預設圖示）"""
        if ICON_PATH.is_file() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(ICON_PATH))      # default：對話框等子視窗也使用
            except tk.TclError:
                pass

    # ================= 代碼解鎖 =================
    def is_locked(self, feature: str) -> bool:
        return feature in unlock.FEATURES and feature not in self.unlocked

    def _apply_locks(self) -> None:
        """依解鎖狀態顯示 / 隱藏功能"""
        widgets = [self.check_widgets["backfill"]] if "backfill" in self.check_widgets else []
        for widget in widgets:
            widget.grid_remove() if self.is_locked("backfill") else widget.grid()
        for widget in self.plugin_widgets:
            widget.grid_remove() if self.is_locked("plugins") else widget.grid()
        locked = self.is_locked("plugins")
        self.tabbar.labels = [t for t in TABS if not (locked and t == PLUGIN_TAB)]
        if locked and self.tab == PLUGIN_TAB:
            self.tabbar.select(TABS[0])
        self.tabbar.redraw()

    def _unlock(self) -> None:
        code = self._ask_string("解鎖測試功能", "請輸入代碼：")
        if not code:
            return
        features = unlock.features_for(code)
        if not features:
            self._message("解鎖測試功能", "代碼不正確")
            return
        new = [f for f in features if f not in self.unlocked]
        self.unlocked.update(features)
        self._apply_locks()
        self.save_settings()
        names = "、".join(unlock.FEATURES[f] for f in features)
        self._message("解鎖測試功能", f"已解鎖：{names}" if new else f"已經解鎖過：{names}")

    def _add_plugin_dir(self) -> None:
        chosen = self._system_dialog(filedialog.askdirectory, parent=self, title="選擇外掛資料夾")
        if not chosen:
            return
        dirs = [d for d in self.vars["plugins"].get().split(";") if d.strip()]
        if str(Path(chosen)) not in dirs:
            dirs.append(str(Path(chosen)))
        self.vars["plugins"].set(";".join(dirs))

    # ================= 設定 ⇄ 表單 =================
    def form_options(self) -> dict[str, Any]:
        """表單內容 → adownload 參數；空白的文字欄位使用預設值"""
        options: dict[str, Any] = {}
        for name, var in self.vars.items():
            try:
                value = var.get()
            except tk.TclError:     # 數字欄位內容不是數字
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
        options["concurrency"] = max(1, min(int(options["concurrency"]), MAX_CONCURRENCY))
        options["per_host"] = options["concurrency"]        # 單一主機的上限不可低於併發數，否則調高沒有效果
        options["accounts"] = {site: {"account": a["account"], "password": a["password"]}
                               for site, a in self.accounts.items()}
        return options

    def save_settings(self) -> None:
        options = self.form_options()
        options.pop("accounts")
        options.pop("per_host")
        self.settings["window"] = {**self.settings["window"], "geometry": self.geometry()}
        self.settings["ui"] = {**self.settings["ui"], "theme": self.theme_var.get(), "max_tasks": self.queue.limit,
                               "check_updates": self.auto_update_var.get(), "player": self.player_var.get().strip()}
        self.settings["unlocked"] = sorted(self.unlocked)

        def encrypted(value: dict) -> dict:
            if not (value["remember"] and value["password"] and secret.available()):
                return {}
            try:
                return {"password_dpapi": secret.encrypt(value["password"])}
            except OSError as e:
                self._append_log(f"密碼加密失敗，未儲存：{e}", "warning")
                return {}

        self.settings["accounts"] = {site: {"account": a["account"], **encrypted(a)}
                                     for site, a in self.accounts.items()}
        self.settings["credentials"] = encrypted(self.legacy) if self.legacy else {}
        if self.legacy and self.legacy["account"]:      # 指定網站前保留舊欄位
            options["account"] = self.legacy["account"]
        self.settings["options"] = options
        try:
            config.save(self.settings, self.settings_path)
        except OSError as e:
            self._append_log(f"無法儲存設定檔：{e}", "warning")

    # ================= 對話框 =================
    def _dialog(self, title: str, modal: bool = True) -> tuple[tk.Toplevel, tk.Frame, tk.Frame]:
        s, c = self.style, self.style.c
        window = tk.Toplevel(self, bg=c["panel"])
        window.title(title)
        window.transient(self)
        window.resizable(False, False)
        body = tk.Frame(window, bg=c["panel"])
        body.pack(fill="both", expand=True, padx=s.px(18), pady=(s.px(14), s.px(6)))
        tk.Frame(window, height=1, bg=c["line"]).pack(fill="x")
        buttons = tk.Frame(window, bg=c["panel"])
        buttons.pack(fill="x", padx=s.px(18), pady=s.px(10))
        theme.apply_titlebar(window, self.theme_var.get() == "dark")

        def collect(event) -> None:
            # 對話框的變數與元件互相參照；在 GUI 執行緒回收，避免之後在下載執行緒被回收（tkinter 不允許）
            if event.widget is window and self.winfo_exists():
                self.after_idle(gc.collect)
        window.bind("<Destroy>", collect, add="+")

        def place() -> None:
            if not window.winfo_exists():
                return
            window.update_idletasks()
            x = self.winfo_rootx() + max((self.winfo_width() - window.winfo_width()) // 2, 0)
            y = self.winfo_rooty() + s.px(80)
            window.geometry(f"+{x}+{y}")
            if modal and window.winfo_viewable():
                window.grab_set()
        window.after(10, place)
        return window, body, buttons

    def _message(self, title: str, text: str, choices: Optional[list] = None, *, cancel=None, lines=(),
                 parent=None):
        """跟著配色的對話框，關閉前不返回（事件迴圈照常執行）。
        choices：[(按鈕文字, 回傳值, 是否可按)]，第一個是主要按鈕；直接關閉視窗回傳 cancel。lines：可捲動的清單"""
        s, c = self.style, self.style.c
        previous = self.grab_current()
        window, body, buttons = self._dialog(title)
        if parent is not None:
            window.transient(parent)
        result = [cancel]

        def finish(value) -> None:
            result[0] = value
            window.destroy()

        tk.Label(body, text=text, font=s.fonts["body"], fg=c["text"], bg=body["bg"], justify="left",
                 wraplength=s.px(460)).pack(anchor="w")
        if lines:
            holder = tk.Frame(body, bg=c["panel"])
            holder.pack(fill="x", pady=(s.px(8), 0))
            box = tk.Text(holder, height=max(4, min(len(lines) * 3, 10)), width=58, wrap="char", font=s.fonts["small"],
                          bg=c["input"], fg=c["text"], relief="flat", padx=s.px(8), pady=s.px(6),
                          highlightthickness=1, highlightbackground=c["line"])
            box.insert("1.0", "\n".join(lines))
            box.configure(state="disabled")
            bar = Scrollbar(holder, s, box.yview)
            box.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            box.pack(side="left", fill="both", expand=True)
        window.choices = {}
        for index, (label, value, enabled) in enumerate(choices or [("確定", True, True)]):
            button = Button(buttons, s, label, (lambda v=value: finish(v)) if enabled else (lambda: None),
                            primary=index == 0 and enabled)
            if not enabled:
                button.configure(fg=c["dim"], cursor="")
            button.pack(side="right", padx=(s.px(8), 0))
            window.choices[label] = button
        window.bind("<Escape>", lambda _e: finish(cancel))
        window.protocol("WM_DELETE_WINDOW", lambda: finish(cancel))
        window.focus_set()
        self._wait_dialog(window, previous)
        return result[0]

    def _ask_string(self, title: str, prompt: str) -> Optional[str]:
        """輸入一行文字（遮蔽顯示）；取消時回傳 None"""
        s, c = self.style, self.style.c
        previous = self.grab_current()
        window, body, buttons = self._dialog(title)
        value = tk.StringVar(window)
        result: list[Optional[str]] = [None]

        def finish(ok: bool) -> None:
            result[0] = value.get() if ok else None
            window.destroy()

        tk.Label(body, text=prompt, font=s.fonts["body"], fg=c["text"], bg=body["bg"]).pack(anchor="w")
        box = entry(body, s, value, width=36, show="●")
        box.pack(fill="x", pady=s.px(8), ipady=s.px(3))
        Button(buttons, s, "確定", lambda: finish(True), primary=True).pack(side="right")
        Button(buttons, s, "取消", lambda: finish(False)).pack(side="right", padx=s.px(8))
        window.bind("<Return>", lambda _e: finish(True))
        window.bind("<Escape>", lambda _e: finish(False))
        box.focus_set()
        self._wait_dialog(window, previous)
        return result[0]

    def _wait_dialog(self, window: tk.Toplevel, previous) -> None:
        self.modal_depth += 1
        try:
            self.wait_window(window)
        finally:
            self.modal_depth -= 1
        if previous is not None and previous.winfo_exists() and previous is not self:
            previous.grab_set()

    # ---------------- 新增下載 ----------------
    def _on_paste(self, event=None) -> Optional[str]:
        focus = self.focus_get()
        if isinstance(focus, tk.Entry) or (isinstance(focus, tk.Text) and str(focus["state"]) == "normal"):
            return None      # 輸入框中維持一般貼上
        if self.modal_depth or any(w is not None and w.winfo_exists() for w in (
                self.add_window, self.ask_window, self.update_window, self.account_window)):
            return None
        try:
            url = tasks.url_from_text(self.clipboard_get())
        except tk.TclError:
            url = ""
        if url:
            self.open_add(url, pasted=True)
        else:
            self._append_log("剪貼簿中沒有網址", "warning")
        return "break"

    def open_add(self, url: str = "", pasted: bool = False) -> None:
        if self.add_window is not None and self.add_window.winfo_exists():
            self.add_window.lift()
            return
        s = self.style
        window, body, buttons = self._dialog("新增下載")
        self.add_window = window
        body.columnconfigure(1, weight=1)
        fields = {
            "url": tk.StringVar(window, url),
            "title": tk.StringVar(window, tasks.DEFAULT_TITLE),
            "output": tk.StringVar(window, self.vars["output"].get()),
            "quality": tk.StringVar(window, str(self.form_options().get("quality", 0))),
            "quality_mode": tk.StringVar(window, self.vars["quality_mode"].get()),
        }
        url_entry = self._field(body, 0, "網址", fields["url"], width=58, paste=_url_paste)[1]
        if pasted:
            kind = "・串流網址（DASH）" if ".mpd" in url.lower() else "・串流網址（HLS）" if ".m3u8" in url.lower() else ""
            hint = f"已從剪貼簿帶入{kind}"
        else:
            hint = "網址留空：開啟瀏覽器，手動前往播放頁面"
        self._note(body, hint).grid(row=1, column=1, sticky="w")
        self._field(body, 2, "檔名標題", fields["title"])
        self._note(body, "網站未提供標題時使用").grid(row=3, column=1, sticky="w")
        self._field(body, 4, "輸出資料夾", fields["output"], browse="dir")
        self._quality_rows(body, 5, fields["quality_mode"], fields["quality"], "0 為最高")
        self._note(body, "畫質只套用到這個任務；其他選項沿用設定頁").grid(row=7, column=1, columnspan=2, sticky="w")

        def submit(_event=None) -> None:
            if self.add_download(fields["url"].get(), title=fields["title"].get(), output=fields["output"].get(),
                                 quality=fields["quality"].get(), quality_mode=fields["quality_mode"].get(),
                                 parent=window):
                window.destroy()

        Button(buttons, s, "開始下載", submit, primary=True).pack(side="right")
        Button(buttons, s, "取消", window.destroy).pack(side="right", padx=s.px(8))
        window.bind("<Return>", submit)
        window.bind("<Escape>", lambda _e: window.destroy())
        url_entry.focus_set()
        url_entry.icursor("end")

    def add_download(self, url: str, title: str = "", output: str = "", quality: Any = None,
                     quality_mode: str = "", parent=None) -> Optional[tasks.Task]:
        """檢查設定後加入佇列；失敗時顯示原因並回傳 None"""
        url = url.strip()
        overrides: dict[str, Any] = {"title": title.strip() or tasks.DEFAULT_TITLE}
        overrides["output"] = output.strip() or self.form_options().get("output") or str(config.default_output())
        if quality not in (None, ""):
            overrides["quality"] = quality
        if quality_mode:
            overrides["quality_mode"] = quality_mode
        try:
            Options(url=url, **{**self.form_options(), **overrides})     # 先檢查（例如金鑰格式），錯誤直接顯示
            if "quality" in overrides:
                overrides["quality"] = int(overrides["quality"])
        except Exception as e:
            self._message("設定有誤", _validation_message(e), parent=parent)
            return None
        if not self._check_cookies(self.form_options().get("cookies", ""), parent=parent):
            return None
        self.save_settings()
        try:
            task = self.queue.add(url, overrides)
        except tasks.DuplicateTask as e:
            self._message("新增下載", str(e), parent=parent)
            return None
        if task.overrides["title"] != overrides["title"]:
            self._append_log(f"「{overrides['title']}」已被其他下載使用，改用「{task.overrides['title']}」",
                             "warning", task.id)
        shown = url if len(url) <= 200 else url[:200] + "…"
        self._append_log(f"加入佇列：{shown or '（開啟瀏覽器捕捉）'}", "info", task.id)
        self.show_page(PAGES[0])
        self._refresh_queue()
        return task

    def _start_runner(self, task: tasks.Task) -> DownloadRunner:
        options = {**self.form_options(), **task.overrides}
        if self.plugin_loaded:
            options["plugins"] = self._plugin_dirs()
        output = Path(options.get("output") or config.default_output())
        output.mkdir(parents=True, exist_ok=True)
        task.output_dir = output
        task.base = Path(os.path.abspath(output))
        runner = DownloadRunner(task.url, options, task.events)
        runner.start()
        return runner

    # ---------------- 詢問 ----------------
    def _next_ask(self) -> None:
        if self.ask_future is not None and self.ask_future.done():      # 任務已停止，詢問作廢
            self._close_ask()
        while self.ask_window is None and self.asks:
            task, request, future = self.asks.popleft()
            if not future.done():
                self._open_ask(task, request, future)

    def _close_ask(self) -> None:
        if self.ask_window is not None and self.ask_window.winfo_exists():
            self.ask_window.destroy()
        self.ask_window = self.ask_future = None

    def _open_ask(self, task: tasks.Task, request: AskRequest, future) -> None:
        s = self.style
        self.bell()
        window, body, buttons = self._dialog(f"詢問 – {task.name}"[:60], modal=False)
        self.ask_window, self.ask_future = window, future
        tk.Label(body, text=request.prompt, font=s.fonts["body"], fg=s.c["text"], bg=body["bg"], justify="left",
                 wraplength=s.px(460)).pack(anchor="w")

        def answer(value: Optional[str]) -> None:
            if not future.done():
                future.set_result(value)
            self._close_ask()

        if request.kind == "choice":
            picked = tk.StringVar(window, request.default or "0")
            options = tk.Frame(body, bg=body["bg"])
            options.pack(fill="x", pady=s.px(8))
            choices = Segmented(options, s, picked, [(str(i), label) for i, label in enumerate(request.choices)])
            choices.arrange(1)
            choices.pack(fill="x")
            choices.columnconfigure(0, weight=1)
            window.picked = picked
            Button(buttons, s, "下載", lambda: answer(picked.get()), primary=True).pack(side="right")
            Button(buttons, s, "取消（停止任務）", lambda: answer(None)).pack(side="right", padx=s.px(8))
            window.bind("<Return>", lambda _e: answer(picked.get()))
            window.bind("<Escape>", lambda _e: answer(None))
            window.protocol("WM_DELETE_WINDOW", lambda: answer(None))
        elif request.kind == "confirm":
            Button(buttons, s, "是", lambda: answer("y"), primary=True).pack(side="right")
            Button(buttons, s, "否", lambda: answer("n")).pack(side="right", padx=s.px(8))
            window.protocol("WM_DELETE_WINDOW", lambda: answer("n"))
        else:
            value = tk.StringVar(window, "" if request.secret else request.default)
            box = entry(body, s, value, width=50, show="●" if request.secret else "")
            box.pack(fill="x", pady=s.px(8), ipady=s.px(3))
            box.focus_set()
            Button(buttons, s, "確定", lambda: answer(value.get()), primary=True).pack(side="right")
            Button(buttons, s, "取消", lambda: answer(None)).pack(side="right", padx=s.px(8))
            window.bind("<Return>", lambda _e: answer(value.get()))
            window.protocol("WM_DELETE_WINDOW", lambda: answer(None))

    # ================= 佇列 =================
    def _row(self, task: tasks.Task) -> Row:
        label, color = tasks.STATES[task.state]
        ratio, progress = task.summary()
        if task.locked:
            actions = []
        elif task.state == tasks.QUEUED:
            actions = [("remove", "移除")]
        elif task.state == tasks.BROWSER:
            actions = [("close", "關瀏覽器")]
        elif task.running:
            actions = [("stop", "強制停止" if task.stop_level else "停止")] if task.stop_level < 2 else []
        elif task.state == tasks.DONE:
            actions = [("remove", "移除"), ("open", "開啟資料夾")]
        else:
            actions = [("remove", "移除"), ("retry", "續傳" if task.state == tasks.STOPPED else "重試")]
        return Row(task.id, color, ratio, task.name, task.detail(), label, progress, actions)

    def _refresh_queue(self) -> None:
        if not hasattr(self, "list") or not self.list.winfo_exists():
            return
        self.list.set_rows([self._row(t) for t in self.queue.tasks], self.selected)
        states = [t.state for t in self.queue.tasks]
        self.summary.configure(text="　".join([
            f"進行中 {len(self.queue.active())}", f"排隊 {states.count(tasks.QUEUED)}",
            f"完成 {states.count(tasks.DONE)}",
            f"需要處理 {states.count(tasks.FAILED) + states.count(tasks.STOPPED)}",
            f"同時上限 {self.queue.limit}"]))

    def _on_action(self, task_id: int, action: str) -> None:
        task = self.queue.get(task_id)
        if task is None:
            return
        if action == "stop":
            level = self.queue.stop(task)
            if level == 1:
                self._append_log("停止追蹤新片段，等待進行中的下載完成並合併（再按一次強制停止）", "warning", task.id)
            elif level == 2:
                self._append_log("強制停止；已下載的片段會保留，之後可續傳", "warning", task.id)
        elif action == "retry":
            self.queue.retry(task)
        elif action == "remove":
            self.queue.remove(task)
            if self.selected == task_id:
                self._select(None)
        elif action == "open":
            _open_path(self._folder(task))
        elif action == "close" and task.linger_future is not None:
            if not task.linger_future.done():
                task.linger_future.set_result("")
        self._refresh_queue()

    # ---------------- 預覽播放 ----------------
    def _preview_sources(self, task: tasks.Task) -> tuple[list[preview.Source], str]:
        if task.locked:
            return [], "正在移動或刪除"
        return preview.sources(task.streams, task.writing)

    def preview_task(self, task: tasks.Task) -> None:
        found, reason = self._preview_sources(task)
        if not found:
            self._message("預覽播放", f"目前無法預覽：{reason}")
            return
        source = found[0]
        if len(found) > 1:      # 多視角 / 多場次：選一個
            source = self._message("預覽播放", "要播放哪一個？",
                                   [*((s.label[:50], s, True) for s in found), ("取消", None, True)])
        if source is None or task not in self.queue.tasks or task.locked:
            return
        try:
            player, kind = preview.find_player(self.player_var.get())
            self.stop_preview(task.id)
            live = not source.merged and task.writing
            session = preview.Session(source, lambda: not task.writing)
            try:
                session.play(player, kind, source.label, live)
            except Exception:
                session.close()
                raise
        except (preview.PreviewError, OSError) as e:
            self._message("無法預覽", str(e))
            return
        self.previews[task.id] = session
        self._append_log(f"已用 {'mpv' if kind == 'mpv' else 'VLC'} 開啟預覽"
                         + ("（合併檔）" if source.merged else "（已下載的片段）"), "info", task.id)
        if live and kind == "vlc":
            self._notice("預覽播放", "VLC 播放下載中的任務時無法從頭看，會從接近最新的位置開始。\n安裝 mpv 可以從頭播放。",
                         link=False)

    def stop_preview(self, task_id: int, reason: str = "") -> None:
        session = self.previews.pop(task_id, None)
        if session is None:
            return
        if reason and session.alive:
            self._append_log(f"已結束預覽（{reason}）", "warning", task_id)
        try:
            session.close()
        except Exception as e:      # 預覽的問題不影響下載與其他操作
            self._append_log(f"結束預覽時發生錯誤：{type(e).__name__}", "warning", task_id)

    def _check_previews(self) -> None:
        """播放器被關閉、或任務已從佇列移除時，停掉對應的服務"""
        for task_id, session in list(self.previews.items()):
            code = session.process.poll() if session.process else 0
            if code is not None or self.queue.get(task_id) is None:
                if code:
                    self._append_log(f"播放器結束（代碼 {code}）", "warning", task_id)
                self.stop_preview(task_id)
            elif not session.lost and session.files_removed():
                session.lost = True
                self._preview_lost(task_id)

    def _preview_lost(self, task_id: int) -> None:
        """不關閉播放器（已緩衝的部分還能看），只說明原因與替代方式"""
        task = self.queue.get(task_id)
        merged = task is not None and any(s.merged for s in self._preview_sources(task)[0])
        text = "預覽用的片段已被刪除，之後的播放可能中斷。\n原因：片段資料夾已不存在（「保留備份」關閉時，下載完成後會刪除）。"
        if merged:
            text += "\n\n要看完整內容，請在任務上按右鍵再選一次「預覽播放」，會改播合併檔。"
        self._append_log(" ".join(text.split()), "warning", task_id)
        self._notice("預覽播放", text, link=False)

    def destroy(self) -> None:
        for task_id in list(getattr(self, "previews", {})):
            session = self.previews.pop(task_id)
            try:
                session.close()
            except Exception:
                pass
        super().destroy()

    # ---------------- 右鍵選單：開啟資料夾 / 移動 / 刪除 ----------------
    def _base(self, task: tasks.Task) -> Path:
        return task.base or Path(os.path.abspath(task.overrides.get("output") or config.default_output()))

    def _folder(self, task: tasks.Task) -> Path:
        return Path(task.output_dir or self._base(task))

    def _open_menu(self, task_id: int, x: int, y: int) -> None:
        task = self.queue.get(task_id)
        if task is None:
            return
        if self.menu is not None and self.menu.winfo_exists():
            self.menu.destroy()
        self._select(task_id)
        playable, reason = self._preview_sources(task)
        self.menu = PopupMenu(self, self.style, [
            ("開啟資料夾", path_isdir(self._folder(task)), lambda: _open_path(self._folder(task))),
            ("預覽播放" if playable else f"預覽播放（{reason}）", bool(playable), lambda: self.preview_task(task)),
            ("移動路徑…", not task.locked, lambda: self.move_task(task)),
            ("刪除任務…", not task.locked, lambda: self.delete_task(task)),
        ], x, y)

    def _owned(self, task: tasks.Task) -> list[Path]:
        base = self._base(task)
        return files.top_level(p for p in task.created if files.within(p, base))

    def delete_task(self, task: tasks.Task) -> None:
        owned = self._owned(task)
        others = [p for p in files.top_level(task.used) if p not in owned and not any(o in p.parents for o in owned)]
        text = f"刪除任務「{task.name[:40]}」"
        if task.writing:
            text += "\n任務仍在下載，會先停止並關閉它的瀏覽器。"
        lines = []
        if owned:
            lines += ["連同檔案刪除：以下項目移到資源回收筒", *map(str, owned)]
            if task.writing:
                lines.append("（停止前由這個任務新產生的檔案也會一併移除）")
        else:
            lines.append("沒有由這個任務產生的檔案")
        if others:
            lines += ["", "以下不是這個任務建立的，不會刪除：", *map(str, others)]
        choice = self._message("刪除任務", text, [
            ("只移除任務", "keep", True), ("連同檔案刪除", "files", bool(owned) or task.writing), ("取消", None, True)],
            lines=lines)
        if choice is None or task not in self.queue.tasks or task.locked:
            return
        self.stop_preview(task.id)
        task.pending_delete, task.pending_move = choice == "files", None
        if task.running:
            task.stop_level, task.state = 2, tasks.STOPPING
            task.runner.soft_stop()         # 先設定停止旗標（不保留瀏覽器），再中斷
            task.runner.force_stop()
        else:
            self._finish_delete(task)
        self._refresh_queue()

    def _forget(self, task: tasks.Task) -> None:
        self.stop_preview(task.id)
        self.queue.remove(task)
        if self.selected == task.id:
            self._select(None)

    def _finish_delete(self, task: tasks.Task) -> None:
        self.stop_preview(task.id)      # 等播放器和本機服務放開檔案
        with_files, task.pending_delete = task.pending_delete, None
        if not with_files:
            self._forget(task)
            return
        task.busy_files = True
        paths, dirs, events = self._owned(task), list(task.created_dirs), self.ui_events

        def work() -> None:
            try:
                files.recycle(paths)
                files.prune(dirs)
                events.put(("deleted", task.id, ""))
            except Exception as e:
                events.put(("deleted", task.id, str(e)))

        threading.Thread(target=work).start()

    def move_task(self, task: tasks.Task) -> None:
        chosen = self._system_dialog(filedialog.askdirectory, parent=self, title="選擇新的輸出資料夾",
                                     initialdir=str(self._base(task)))
        if not chosen or task not in self.queue.tasks or task.locked:
            return
        destination = Path(os.path.abspath(chosen))
        if destination == self._base(task):
            task.pending_move = None
        elif task.writing:
            task.pending_move = destination
            self._append_log(f"下載結束後移到 {destination}（下載中移動可能漏掉直播片段）", "warning", task.id)
        else:
            self._do_move(task, destination)
        self._refresh_queue()

    def _do_move(self, task: tasks.Task, destination: Path) -> None:
        task.pending_move = None
        self.stop_preview(task.id, "移動檔案")
        source = self._base(task)
        title = task.overrides.get("title", tasks.DEFAULT_TITLE).casefold()
        try:
            if any(t is not task and t.overrides.get("title", tasks.DEFAULT_TITLE).casefold() == title
                   and self._base(t) == destination for t in self.queue.tasks):
                raise files.FileError(f"佇列中另一個任務使用相同的標題與資料夾：{destination}")
            pairs = files.plan_move(task.used | task.created, source, destination)
        except (files.FileError, OSError) as e:
            self._move_failed(task, str(e))
            return
        if not pairs:
            self._relocate(task, destination, pairs)
            return
        task.busy_files = True
        dirs, events = list(task.created_dirs), self.ui_events

        def work() -> None:
            try:
                files.move(pairs)
                files.prune(dirs)
                events.put(("moved", task.id, "", destination, pairs))
            except Exception as e:
                events.put(("moved", task.id, str(e), destination, pairs))

        threading.Thread(target=work).start()

    def _move_failed(self, task: tasks.Task, reason: str) -> None:
        self._append_log(f"移動失敗：{reason}", "error", task.id)
        self._notice("移動路徑", reason, link=False)

    def _relocate(self, task: tasks.Task, destination: Path, pairs) -> None:
        source = self._base(task)

        def moved(path) -> Path:
            path = Path(os.path.abspath(path))
            return destination / path.relative_to(source) if files.within(path, source) else path

        task.used = {str(moved(p)) for p in task.used}
        task.created = {str(moved(p)) for p in task.created}
        task.created_dirs = {str(moved(p)) for p in task.created_dirs}
        if task.output_dir:
            folder = Path(os.path.abspath(task.output_dir))
            task.output_dir = destination if folder == source else moved(folder)
        for stream in task.streams.values():
            if stream.output:
                stream.output = str(moved(stream.output))
            for track in stream.tracks.values():
                track.folder = str(moved(track.folder))
        task.base = destination
        task.overrides["output"] = str(destination)
        self._append_log(f"已移到 {destination}" if pairs else f"輸出資料夾改為 {destination}", "success", task.id)

    def _on_file_event(self, item: tuple) -> None:
        kind, task_id, error = item[:3]
        task = self.queue.get(task_id)
        if task is None:
            return
        task.busy_files = False
        if kind == "deleted":
            if error:
                self._append_log(f"刪除失敗，任務保留：{error}", "error", task.id)
                self._notice("刪除任務", error, link=False)
            else:
                self._append_log(f"已刪除「{task.name[:40]}」，檔案在資源回收筒", "success")
                self._forget(task)
        elif error:
            self._move_failed(task, error)
        else:
            self._relocate(task, item[3], item[4])
        self.queue.schedule()
        self._refresh_queue()

    def _scroll_area(self, parent, bg: str, **pack):
        """可捲動的區域：回傳 (內容框, 滾輪處理函式)；放得下時不顯示捲軸"""
        s = self.style
        canvas = tk.Canvas(parent, bg=bg, highlightthickness=0, width=1, height=1, yscrollincrement=s.px(20))
        bar = Scrollbar(parent, s, canvas.yview)
        inner = tk.Frame(canvas, bg=bg)
        window = canvas.create_window(0, 0, window=inner, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True, **pack)

        def fit(_event=None) -> None:
            canvas.itemconfigure(window, width=canvas.winfo_width())
            canvas.configure(scrollregion=(0, 0, 0, max(inner.winfo_reqheight(), canvas.winfo_height())))
            if inner.winfo_reqheight() <= canvas.winfo_height():
                bar.pack_forget()           # 放得下時不顯示捲軸
                canvas.yview_moveto(0)
            elif not bar.winfo_manager():
                bar.pack(side="right", fill="y", pady=pack.get("pady", 0), before=canvas)

        canvas.bind("<Configure>", fit)
        inner.bind("<Configure>", fit)

        def wheel(event) -> None:
            if inner.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(-int(event.delta / 40), "units")

        canvas.bind("<MouseWheel>", wheel)
        inner.bind("<MouseWheel>", wheel)
        return inner, wheel

    # ---------------- 外掛 ----------------
    def _tab_plugins(self, f) -> None:
        self.plugin_frame = f
        self._render_plugins()

    def _plugin_state(self, item: plugins.Installed, errors: dict[str, str]) -> tuple[str, bool, str]:
        """(狀態文字, 是否等待重新啟動, 顏色)"""
        loaded = self.plugin_loaded.get(item.id)
        if loaded and not item.loadable:
            return "重新啟動後停止載入", True, "text"
        if item.error:
            return f"無法讀取：{item.error}", False, "err"
        if not item.info.compatible:
            return f"不相容：需要程式版本 {item.info.requirement}，目前是 {__version__}", False, "err"
        if not item.enabled:
            return "已停用", False, "dim"
        if loaded is None:
            return "重新啟動後啟用", True, "text"
        if loaded[1] != _modified(item):
            return "重新啟動後套用新版本", True, "text"
        package = item.info.package
        failed = [r for name, r in errors.items() if name == package or name.startswith(package + ".")]
        return (f"載入失敗：{failed[0]}", False, "err") if failed else ("已啟用", False, "dim")

    def _render_plugins(self) -> None:
        f = getattr(self, "plugin_frame", None)
        if f is None or not f.winfo_exists() or self.is_locked("plugins"):
            return
        for child in f.winfo_children():
            child.destroy()
        s, c = self.style, self.style.c
        errors = self._sites()[1]
        items = plugins.installed(self.plugins_dir)
        states = [self._plugin_state(item, errors) for item in items]
        pending = any(state[1] for state in states) or bool(set(self.plugin_loaded) - {i.id for i in items})

        def text(parent, value: str, font: str = "small", color: str = "dim") -> tk.Label:
            label = tk.Label(parent, text=value, font=s.fonts[font], fg=c[color], bg=parent["bg"], anchor="w",
                             justify="left")
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - 4, 100)))
            return label

        top = tk.Frame(f, bg=f["bg"])
        top.pack(fill="x")
        self.plugin_import = Button(top, s, "匯入 ZIP…", self._import_plugin, primary=True)
        self.plugin_import.pack(side="right", padx=(s.px(8), 0))
        text(top, "外掛可以執行任何程式碼，只安裝信任的來源").pack(side="left", fill="x", expand=True)
        self.plugin_pending = None
        if pending:
            self.plugin_pending = text(f, "外掛有變更，重新啟動程式後生效", "bold", "text")
            self.plugin_pending.configure(bg=c["wait_bg"], padx=s.px(8), pady=s.px(5))
            self.plugin_pending.pack(fill="x", pady=(s.px(8), 0))
        holder = tk.Frame(f, bg=f["bg"])
        holder.pack(fill="both", expand=True, pady=(s.px(8), 0))
        inner, wheel = self._scroll_area(holder, f["bg"])
        self.plugin_rows: dict[str, dict] = {}
        if not items:
            text(inner, "尚未安裝任何外掛").pack(fill="x", pady=s.px(10))
        for item, (status, _, color) in zip(items, states):
            box = tk.Frame(inner, bg=f["bg"], highlightthickness=1, highlightbackground=c["line"])
            box.pack(fill="x", pady=(0, s.px(6)))
            buttons = tk.Frame(box, bg=f["bg"])
            buttons.pack(side="right", padx=s.px(8))
            made = {}
            if item.info is not None:
                made["toggle"] = Button(buttons, s, "停用" if item.enabled else "啟用",
                                        lambda i=item: self._toggle_plugin(i))
            made["remove"] = Button(buttons, s, "刪除", lambda i=item: self._remove_plugin(i))
            for button in made.values():
                button.pack(side="left", padx=(s.px(6), 0))
            info = tk.Frame(box, bg=f["bg"])
            info.pack(side="left", fill="x", expand=True, padx=s.px(10), pady=s.px(5))
            title = f"{item.info.name}　{item.info.version}" if item.info else item.id
            text(info, title, "bold", "text").pack(fill="x")
            text(info, f"識別碼 {item.id}").pack(fill="x")
            text(info, status, color=color).pack(fill="x")
            for widget in (box, info, buttons, *info.winfo_children(), *buttons.winfo_children()):
                widget.bind("<MouseWheel>", wheel, add="+")
            self.plugin_rows[item.id] = {"status": status, **made}

    def _plugin_in_use(self, plugin_id: str) -> bool:
        """已載入的外掛在下載進行中不可更換或刪除檔案"""
        if plugin_id in self.plugin_loaded and self.queue.busy():
            self._message("外掛使用中", "有任務進行中，請等任務結束後再更新或刪除已載入的外掛。")
            return True
        return False

    def _import_plugin(self) -> None:
        chosen = self._system_dialog(filedialog.askopenfilename, parent=self, title="匯入外掛",
                                     filetypes=[("外掛包 (ZIP)", "*.zip")])
        if chosen:
            self.import_plugin(Path(chosen))

    def import_plugin(self, path: Path) -> None:
        """檢查 ZIP、顯示資訊，確認後才安裝（不執行外掛的程式碼）"""
        try:
            archive = plugins.read_archive(path)
            current = plugins.check_conflict(self.plugins_dir, archive.info)
        except plugins.PluginError as e:
            self._message("無法匯入外掛", str(e))
            return
        info = archive.info
        if not info.compatible:
            self._message("無法匯入外掛", f"「{info.name}」需要程式版本 {info.requirement}，目前是 {__version__}。")
            return
        lines = [f"名稱：{info.name}", f"識別碼：{info.id}", f"版本：{info.version}",
                 f"相容的程式版本：{info.requirement}", f"套件：{info.package}",
                 f"內容：{len(archive.files)} 個檔案，{_size(archive.size)}", f"SHA-256：{archive.digest}"]
        action = f"要更新「{info.name}」嗎？（{current.version} → {info.version}）" if current else f"要安裝「{info.name}」嗎？"
        warning = "外掛可以執行任何程式碼，包括讀取已儲存的帳號密碼。只安裝你信任來源的外掛。"
        label = "更新" if current else "安裝"
        if not self._message(f"{label}外掛", f"{action}\n\n{warning}",
                             [(label, True, True), ("取消", False, True)], cancel=False, lines=lines):
            return
        if current and self._plugin_in_use(info.id):
            return
        try:
            plugins.install(self.plugins_dir, archive)
        except plugins.PluginError as e:
            self._message("無法匯入外掛", str(e))
            return
        self._render_plugins()
        self._message(f"已{label}外掛", f"「{info.name}」{info.version} 已{label}。重新啟動程式後生效。")

    def _toggle_plugin(self, item: plugins.Installed) -> None:
        try:
            plugins.set_enabled(self.plugins_dir, item.id, not item.enabled)
        except plugins.PluginError as e:
            self._message("外掛", str(e))
        self._render_plugins()

    def _remove_plugin(self, item: plugins.Installed) -> None:
        name = item.info.name if item.info else item.id
        if self._plugin_in_use(item.id):
            return
        loaded = "\n已載入的部分在重新啟動程式後移除。" if item.id in self.plugin_loaded else ""
        if not self._message("刪除外掛", f"確定刪除「{name}」？外掛檔案會直接刪除，需要時重新匯入 ZIP。{loaded}",
                             [("刪除", True, True), ("取消", False, True)], cancel=False):
            return
        try:
            plugins.remove(self.plugins_dir, item.id)
        except plugins.PluginError as e:
            self._message("外掛", str(e))
        self._render_plugins()

    # ---------------- 支援列表 ----------------
    def _render_support(self) -> None:
        page = self.pages[PAGES[2]]
        for child in page.winfo_children():
            child.destroy()
        s, c = self.style, self.style.c
        loaded, errors = self._sites()
        inner, wheel = self._scroll_area(page, c["bg"], padx=(s.px(16), s.px(6)), pady=s.px(10))

        def small(parent, value: str, color: str = "text", bg: str = "panel") -> tk.Label:
            return tk.Label(parent, text=value, font=s.fonts["small"], fg=c[color], bg=c[bg], justify="left",
                            anchor="w")

        def chips(parent, tags: list[str], side: str) -> None:
            for tag in (tags[::-1] if side == "right" else tags):
                fg, bg = TAG_COLORS[tag]
                chip = small(parent, tag, fg, bg)
                chip.configure(anchor="center")
                chip.pack(side=side, anchor="n", ipadx=s.px(5),
                          padx=(s.px(6), 0) if side == "right" else (0, s.px(6)))

        def wrapping(label: tk.Label, **pack) -> None:
            label.pack(**pack)
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - 4, 100)))

        def heading(value: str) -> None:
            label = small(inner, value, "text", "queue_bg")
            label.configure(anchor="center")
            label.pack(anchor="w", ipadx=s.px(8), ipady=s.px(1), pady=(s.px(4), s.px(6)))

        def card(title: str, tags: list[str], color: str = "line") -> tk.Frame:
            box = tk.Frame(inner, bg=c["panel"], highlightthickness=1, highlightbackground=c[color])
            box.pack(fill="x", pady=(0, s.px(6)))
            head = tk.Frame(box, bg=c["panel"])
            head.pack(fill="x", padx=s.px(12), pady=s.px(6))
            chips(head, tags, "right")      # 先放標籤：視窗很窄時換行的是名稱
            label = tk.Label(head, text=title, font=s.fonts["bold"], fg=c["text"], bg=c["panel"], anchor="w",
                             justify="left")
            wrapping(label, side="left", fill="x", expand=True)
            return box

        groups = sites.group(loaded)
        self.support_cards = []
        for section in sites.SECTIONS:
            members = [g for g in groups if g.section == section]
            if not members:
                continue
            heading(section)
            for entry_ in members:
                tags = entry_.origins + ([sites.LOGIN] if entry_.login else [])
                box = card(entry_.title, tags)
                lines = []
                for site, note in zip(entry_.items, entry_.notes):
                    row = tk.Frame(box, bg=c["panel"])
                    row.pack(fill="x", padx=s.px(12), pady=(0, s.px(6)))
                    sub_tags = []
                    if len(entry_.items) > 1:       # 只有一個子功能時，標籤已經在標題列
                        sub_tags = ["外掛" if site.plugin else "原生"] + ([sites.LOGIN] if site.requires_login else [])
                        chips(row, sub_tags, "left")
                    detail = (f"{site.title}　" if len(entry_.items) > 1 else "") + "支援：" + site.url_types
                    body = tk.Frame(row, bg=c["panel"])
                    body.pack(side="left", fill="x", expand=True)
                    wrapping(small(body, detail), fill="x")
                    if note:
                        wrapping(small(body, note, "stop" if "不" in note else "done"), fill="x")
                    limits = [f"限制：{value}" for value in site.limitations]
                    for value in limits:
                        wrapping(small(body, value, "wait"), fill="x")
                    lines.append((detail, sub_tags, note, limits))
                self.support_cards.append((entry_.title, section, tags, lines))
        if errors:
            heading("載入失敗")
            for name, reason in errors.items():
                box = card(name, [], "err")
                row = tk.Frame(box, bg=c["panel"])
                row.pack(fill="x", padx=s.px(12), pady=(0, s.px(6)))
                wrapping(small(row, reason or name), fill="x")
                self.support_cards.append((name, "載入失敗", [], [(reason or name, [], "", [])]))

        def bind_wheel(widget) -> None:
            widget.bind("<MouseWheel>", wheel)
            for child in widget.winfo_children():
                bind_wheel(child)

        bind_wheel(inner)

    def _clear_done(self) -> None:
        self.queue.clear_done()
        if self.selected is not None and self.queue.get(self.selected) is None:
            self.selected = None
            self._render_log()
        self._refresh_queue()

    def _select(self, task_id: Optional[int]) -> None:
        self.selected = task_id
        self._render_log()
        self._refresh_queue()

    # ================= 訊息 =================
    def _visible(self, task_id: Optional[int]) -> bool:
        return self.selected is None or task_id == self.selected

    def _line(self, task_id: Optional[int], message: str) -> str:
        task = self.queue.get(task_id) if task_id is not None and self.selected is None else None
        if task is None or message.startswith(f"[{task.file_title}]"):
            return message
        return f"[{task.file_title}] {message}"

    def _append_log(self, message: str, tag: str = "info", task_id: Optional[int] = None) -> None:
        self.logs.append((task_id, message, tag))
        if not (hasattr(self, "log") and self.log.winfo_exists()) or not self._visible(task_id):
            return
        self.log.configure(state="normal")
        self.log.insert("end", ("\n" if self.log.get("1.0", "end-1c") else "") + self._line(task_id, message), tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _render_log(self) -> None:
        task = self.queue.get(self.selected) if self.selected is not None else None
        self.log_title.configure(text=f"訊息（{task.name[:40]}）" if task else "訊息（全部）")
        if task:
            self.log_all.pack(side="right", padx=self.style.px(12))
        else:
            self.log_all.pack_forget()
        self.log_toggle.configure(text="收合 ▼" if self.log_expanded else "展開 ▲")
        self.log.configure(state="normal", height=14 if self.log_expanded else 3)
        self.log.delete("1.0", "end")
        first = True
        for task_id, message, tag in self.logs:
            if self._visible(task_id):
                self.log.insert("end", ("" if first else "\n") + self._line(task_id, message), tag)
                first = False
        self.log.see("end")
        self.log.configure(state="disabled")

    def _toggle_log(self) -> None:
        self.log_expanded = not self.log_expanded
        self._render_log()

    # ================= 背景事件 =================
    def _poll(self) -> None:
        try:
            if self.queue.poll(self._on_task_item):
                self._refresh_queue()
            self._next_ask()
            while not self.ui_events.empty():
                item = self.ui_events.get_nowait()
                if item[0] in ("deleted", "moved"):
                    self._on_file_event(item)
                else:
                    self._on_update_event(item)
            self._check_previews()
            self._apply_update_when_idle()
        finally:
            if self.winfo_exists():
                self.after(POLL_MS, self._poll)

    def _on_task_item(self, task: tasks.Task, item: tuple) -> None:
        kind = item[0]
        self._apply_pending(task, kind)
        if kind == "event":
            self._handle_event(item[1], task)
        elif kind == "ask":
            request, future = item[1], item[2]
            if task.lingering:      # 「按 Enter 關閉瀏覽器」改由該列的按鈕回答
                task.linger_future = future
            else:
                self.asks.append((task, request, future))
        elif kind == "done":
            self._show_result(task, item[1])
        elif kind == "cancelled":
            self._append_log("已中斷", "warning", task.id)
        elif kind == "failed":
            self._append_log(f"發生未預期的錯誤：{item[1]}", "error", task.id)
            if runlog.LAST_PATH:
                self._append_log(f"詳細記錄資料夾：{runlog.LAST_PATH.parent}（回報問題時請附上）", "warning", task.id)

    def _apply_pending(self, task: tasks.Task, kind: str) -> None:
        """下載結束（或只剩瀏覽器開著）時，執行等待中的刪除 / 移動"""
        ended = kind in ("done", "cancelled", "failed")
        if task.pending_delete is not None:
            if ended:
                self._finish_delete(task)
        elif task.pending_move is not None and (ended or task.lingering) and not task.busy_files:
            self._do_move(task, task.pending_move)

    def _handle_event(self, event: dict[str, Any], task: Optional[tasks.Task] = None) -> None:
        task_id = task.id if task else None
        if event["type"] == "log":
            if event["level"] == "DEBUG" and not self.vars["verbose"].get():
                return
            self._append_log(event["message"], LEVEL_TAGS.get(event["level"], "info"), task_id)
        elif event["type"] == "progress" and event["status"] in ("finished", "error"):
            self._append_log(event.get("description") or "",
                             "success" if event["status"] == "finished" else "error", task_id)

    def _show_result(self, task: tasks.Task, result) -> None:
        if result.ok:
            self._append_log("全部完成", "success", task.id)
            for path in result.files:
                self._append_log(f"  {path}", "success", task.id)
            return
        self._append_log(task.message, "error", task.id)
        self._append_log("未完成；按「重試」或重新下載相同網址可續傳", "warning", task.id)

    # ================= 更新 =================
    def check_update(self, manual: bool = True) -> None:
        if self.update_state in ("checking", "downloading", "ready"):
            return
        self.update_state, self.update_text = "checking", "檢查中…"
        self._refresh_banner()
        proxy = self.vars["proxy"].get().strip()
        events = self.ui_events

        def work() -> None:
            try:
                events.put(("checked", update.fetch_latest(proxy), manual))
            except Exception as e:
                events.put(("check_failed", str(e), manual))

        threading.Thread(target=work, daemon=True).start()

    def _download_update(self) -> None:
        exe = update.running_exe()
        if exe is None or self.release is None or not self.release.verifiable:
            webbrowser.open(update.PAGE_URL)
            return
        self.update_state, self.update_percent = "downloading", 0
        self._refresh_banner()
        release, events = self.release, self.ui_events
        proxy = self.vars["proxy"].get().strip()

        def work() -> None:
            last = [0]

            def progress(done: int, total: int) -> None:
                percent = done * 100 // total
                if percent != last[0]:
                    last[0] = percent
                    events.put(("progress", percent))

            try:
                update.download(release, exe, progress, proxy=proxy)
                events.put(("ready",))
            except Exception as e:
                events.put(("download_failed", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _on_update_event(self, item: tuple) -> None:
        kind = item[0]
        if kind == "checked":
            release, manual = item[1], item[2]
            if update.is_newer(release.version, __version__):
                self.release = release
                skipped = release.version == self.settings["ui"]["skip_version"] and not manual
                self.update_state = "" if skipped else "available"
                self.update_text = f"有新版本 {_release_name(release)}"
            else:
                self.release, self.update_state, self.update_text = None, "", f"已是最新版本（{__version__}）"
        elif kind == "check_failed":
            self.update_state, self.update_text = "", "檢查失敗"
            self._append_log(item[1], "warning" if item[2] else "debug")
        elif kind == "progress":
            self.update_percent = item[1]
        elif kind == "ready":
            self.update_state, self.update_text = "ready", "更新已下載並驗證"
        elif kind == "download_failed":
            self.update_state = "available"
            self._append_log(f"更新失敗，保留目前的程式：{item[1]}", "error")
            self._notice("程式更新", f"{item[1]}\n\n目前的程式沒有變動。也可以到下載頁面手動下載後替換。")
        self._refresh_banner()

    def _refresh_banner(self) -> None:
        if self.root is None or not hasattr(self, "update_label"):
            return
        s, c = self.style, self.style.c
        for child in self.banner.winfo_children():
            child.destroy()
        texts = {
            "available": f"有新版本 {_release_name(self.release)}　目前使用 {__version__}" if self.release else "",
            "downloading": f"下載更新中… {self.update_percent}%",
            "ready": "更新已下載；所有任務結束、預覽關閉後會重新啟動套用",
        }
        text = texts.get(self.update_state, "")
        if text:
            if self.update_state == "available":        # 按鈕先放：視窗很窄時換行的是文字
                Button(self.banner, s, "稍後", self._later).pack(side="right", padx=(s.px(8), s.px(16)))
                Button(self.banner, s, "查看更新內容", self.open_update).pack(side="right")
            label = tk.Label(self.banner, text=text, font=s.fonts["bold"], fg=c["text"], bg=c["wait_bg"],
                             anchor="w", justify="left")
            label.pack(side="left", fill="x", expand=True, padx=s.px(16), pady=s.px(8))
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - 4, 100)))
            self.banner.pack(fill="x", before=self.body)
        else:
            self.banner.pack_forget()
        self.update_label.configure(text=self.update_text)
        if self.update_state == "available":
            self.update_button.pack(side="left", padx=s.px(14))
        else:
            self.update_button.pack_forget()

    def _later(self) -> None:
        self.update_state = ""
        self._refresh_banner()

    def open_update(self) -> None:
        release = self.release
        if release is None or (self.update_window is not None and self.update_window.winfo_exists()):
            return
        s, c = self.style, self.style.c
        window, body, buttons = self._dialog("程式更新")
        self.update_window = window
        tk.Label(body, text=f"StreamDownloader {release.version} 可以更新", font=s.fonts["big"], fg=c["text"],
                 bg=body["bg"]).pack(anchor="w")
        tk.Label(body, text=(f"發布日期 {release.published or '未知'}\n"
                             f"目前版本 {__version__}（{__release_date__}）・來源：GitHub Releases"), justify="left", font=s.fonts["small"], fg=c["dim"],
                 bg=body["bg"]).pack(anchor="w", pady=(0, s.px(8)))
        notes = tk.Text(body, height=10, width=60, wrap="word", font=s.fonts["small"], bg=c["input"], fg=c["text"],
                        relief="flat", padx=s.px(10), pady=s.px(8), highlightthickness=1,
                        highlightbackground=c["line"])
        notes.insert("1.0", release.notes.strip() or "（沒有更新說明）")
        notes.configure(state="disabled")
        notes.pack(fill="both")
        automatic = update.running_exe() is not None and release.verifiable
        if automatic:
            explain = ("下載新版後需要重新啟動。會等所有任務（含排隊中）結束後才套用，不會中斷下載。\n"
                       "重新啟動後清單會清空；已停止的任務可用相同網址續傳。")
        else:
            explain = "目前的執行方式無法自動更新，請到下載頁面取得新版後手動替換。"
        tk.Label(body, text=explain, font=s.fonts["small"], fg=c["text"], bg=body["bg"], justify="left",
                 wraplength=s.px(470)).pack(anchor="w", pady=s.px(8))

        def skip() -> None:
            self.settings["ui"]["skip_version"] = release.version
            self.save_settings()
            window.destroy()
            self._later()

        def start() -> None:
            window.destroy()
            self._download_update()

        Button(buttons, s, "下載更新" if automatic else "開啟下載頁面", start, primary=True).pack(side="right")
        Button(buttons, s, "稍後", window.destroy).pack(side="right", padx=s.px(8))
        Button(buttons, s, "略過此版本", skip).pack(side="left")

    def _notice(self, title: str, message: str, link: bool = True) -> None:
        """不阻塞的提示：在輪詢中開啟原生訊息框會讓進度與排隊停住"""
        if self.notice_window is not None and self.notice_window.winfo_exists():
            self.notice_window.destroy()
        s, c = self.style, self.style.c
        window, body, buttons = self._dialog(title, modal=False)
        self.notice_window = window
        tk.Label(body, text=message, font=s.fonts["body"], fg=c["text"], bg=body["bg"], justify="left",
                 wraplength=s.px(460)).pack(anchor="w")
        Button(buttons, s, "確定", window.destroy, primary=True).pack(side="right")
        if link:
            Button(buttons, s, "開啟下載頁面", lambda: webbrowser.open(update.PAGE_URL)).pack(side="right",
                                                                                      padx=s.px(8))
        window.bind("<Escape>", lambda _e: window.destroy())

    def _apply_update_when_idle(self) -> None:
        if self.update_state != "ready" or self.confirming_close or self.modal_depth or self.queue.busy():
            return
        if self.previews:       # 正在看預覽：播放器關閉後才套用（重新啟動會中斷播放）
            return
        if any(w is not None and w.winfo_exists() for w in (self.add_window, self.ask_window, self.account_window)):
            return
        exe = update.running_exe()
        self.save_settings()
        try:
            update.apply(self.release, exe)
        except update.UpdateError as e:
            self.update_state, self.update_text = "", "套用失敗"
            self._refresh_banner()
            self._notice("程式更新", f"{e}\n\n可以到下載頁面手動下載後替換。")
            return
        self.destroy()

    # ================= 其他 =================
    def log_dir(self) -> Path:
        return Path(self.vars["log_dir"].get().strip() or default_log_dir())

    def _open_logs(self) -> None:
        _open_path(self.log_dir())

    def _open_output(self) -> None:
        _open_path(Path(self.vars["output"].get() or config.default_output()))

    def _on_close(self) -> None:
        if self.confirming_close:
            return
        if any(t.busy_files for t in self.queue.tasks):
            self._notice("StreamDownloader", "正在移動或刪除檔案，完成後再關閉", link=False)
            return
        if self.queue.busy():
            text = "還有任務進行中或排隊中，確定要結束嗎？\n已下載的片段會保留，之後可續傳。"
            if any(t.pending_move or t.pending_delete for t in self.queue.tasks):
                text += "\n等待中的移動 / 刪除不會執行。"
            self.confirming_close = True        # 確認期間任務可能剛好全部結束：不可套用更新並重啟
            try:
                confirmed = self._message("StreamDownloader", text,
                                          [("結束", True, True), ("取消", False, True)], cancel=False)
            finally:
                self.confirming_close = False
            if not confirmed:
                return
            self.queue.shutdown()
        self.save_settings()
        self.destroy()


def _url_paste(text: str) -> str:
    """多行內容（例如整段聊天訊息）取其中的網址"""
    return (tasks.url_from_text(text) if "\n" in text.strip() else "") or one_line(text)


def _cookies_paste(text: str) -> str:
    text = text.strip().lstrip("\ufeff")
    quoted = len(text) > 2 and text[0] == text[-1] == '"' and "\n" not in text       # 檔案總管的「複製為路徑」
    return text[1:-1] if quoted else text


def _cookies_summary(value: str) -> Optional[str]:
    """貼上的 cookies 不顯示內容；檔案路徑照原樣顯示"""
    if not value or is_cookie_path(value):
        return None
    try:
        return f"已貼上 {len(parse_cookies(value))} 筆 cookies"
    except ValueError as e:
        return f"無法使用：{e}"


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


def _release_name(release: "update.Release") -> str:
    return release.version + (f"（{release.published} 發布）" if release.published else "")


def main() -> None:
    _prepare_windowed_process()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # 高解析度螢幕下文字不模糊
        except Exception:
            pass
    exe = update.running_exe()
    if exe is not None:      # 清除上次更新留下的舊版
        threading.Thread(target=update.cleanup, args=(exe,), daemon=True).start()
    App(check_updates=True).mainloop()


if __name__ == "__main__":
    main()
