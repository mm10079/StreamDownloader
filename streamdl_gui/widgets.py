"""自繪的扁平元件：顏色全部來自 theme 的配色字典，尺寸依螢幕 DPI 縮放

ttk 的標籤卡無法以「…」截斷、清單無法整列填充，因此這兩者以 Canvas 繪製。
"""
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Optional, Sequence

from .layout import ellipsize, fit_widths

FONT_FAMILY = "Microsoft JhengHei UI"


class Style:
    """目前的配色、字型與縮放"""

    def __init__(self, root: tk.Misc, colors: dict[str, str], fonts: dict[str, tkfont.Font]):
        self.c, self.fonts = colors, fonts
        self.scale = max(root.winfo_fpixels("1i") / 96, 1.0)

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    @staticmethod
    def make_fonts(root: tk.Misc) -> dict[str, tkfont.Font]:
        def font(size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(root, family=FONT_FAMILY, size=size, weight=weight)

        return {"body": font(10), "bold": font(10, "bold"), "small": font(9), "nav": font(11),
                "nav_bold": font(11, "bold"), "big": font(13, "bold")}


class Tooltip:
    """滑鼠停留時顯示說明"""

    def __init__(self, widget: tk.Widget, text: str = "", delay_ms: int = 400):
        self.widget, self.text, self.delay_ms = widget, text, delay_ms
        self.tip: Optional[tk.Toplevel] = None
        self.job: Optional[str] = None
        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def schedule(self, _event=None) -> None:
        self.hide()
        if self.text:
            self.job = self.widget.after(self.delay_ms, self.show)

    def show(self) -> None:
        self.job = None
        if self.tip or not self.text or not self.widget.winfo_ismapped():
            return
        x = self.widget.winfo_pointerx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, justify="left", background="#fff7cc", foreground="#17202e",
                 relief="solid", borderwidth=1, padx=6, pady=3, font=(FONT_FAMILY, 9)).pack()

    def hide(self, _event=None) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


class Button(tk.Label):
    def __init__(self, parent, style: Style, text: str, command: Callable[[], None], primary: bool = False, **kw):
        c = style.c
        super().__init__(parent, text=text, font=style.fonts["bold" if primary else "body"], takefocus=1,
                         bg=c["accent" if primary else "panel"], fg=c["on_accent" if primary else "text"],
                         padx=style.px(14), pady=style.px(3), cursor="hand2", highlightthickness=1,
                         highlightbackground=c["accent" if primary else "line"], highlightcolor=c["text"], **kw)
        self.command = command
        for sequence in ("<Button-1>", "<Return>", "<space>"):
            self.bind(sequence, lambda _e: self.command())


class Link(tk.Label):
    def __init__(self, parent, style: Style, text: str, command: Callable[[], None]):
        super().__init__(parent, text=text, font=style.fonts["small"], fg=style.c["accent"], bg=parent["bg"],
                         cursor="hand2", takefocus=1, highlightthickness=1, highlightbackground=parent["bg"],
                         highlightcolor=style.c["text"])
        for sequence in ("<Button-1>", "<Return>", "<space>"):
            self.bind(sequence, lambda _e: command())


# 單行輸入框顯示的上限。Tk 排版單行文字的時間隨長度平方成長，有換行時更慢（4,000 字元就要數秒）
MAX_LINE = 2000


def one_line(text: str) -> str:
    """貼上的內容只取第一個非空行，並去掉控制字元"""
    line = next((l for l in text.splitlines() if l.strip()), "")
    return "".join(ch for ch in line if ch >= " ").strip()


def _unsafe(text: str) -> bool:
    return len(text) > MAX_LINE or any(ch in text for ch in "\r\n\t")


class LineEntry(tk.Entry):
    """單行輸入框：不適合直接顯示的值（很長、多行，或 describe 回傳摘要）只顯示摘要，完整值留在 variable。

    摘要狀態為唯讀，按 Delete / Backspace 清除，貼上則整個取代。
    paste：貼上的文字先經過它；describe(值)：回傳要顯示的摘要，None 表示照原樣顯示。
    """

    def __init__(self, parent, variable: tk.Variable, paste: Callable[[str], str] = one_line,
                 describe: Optional[Callable[[str], Optional[str]]] = None,
                 on_content: Optional[Callable[[str], None]] = None, **kw):
        self.value, self.paste, self.describe, self.on_content = variable, paste, describe, on_content
        self.mask = kw.get("show", "")
        self.shown = tk.StringVar(parent)
        super().__init__(parent, textvariable=self.shown, **kw)
        self.summary = False
        self._syncing = False
        self._traces = [(self.value, self.value.trace_add("write", lambda *_: self._from_value())),
                        (self.shown, self.shown.trace_add("write", lambda *_: self._to_value()))]
        self.bind("<<Paste>>", self._on_paste)
        for key in ("<Delete>", "<BackSpace>"):
            self.bind(key, self._clear_summary)
        self._from_value()

    def _from_value(self) -> None:
        if self._syncing:
            return
        value = str(self.value.get())
        text = self.describe(value) if self.describe else None
        if text is None and _unsafe(value):
            text = f"內容太長，不直接顯示（{len(value):,} 字元）"
        self._syncing = True
        try:
            if (text is not None) != self.summary:
                self.summary = text is not None
                self.configure(state="readonly" if self.summary else "normal", show="" if self.summary else self.mask)
            self.shown.set(value if text is None else text)
        finally:
            self._syncing = False

    def _to_value(self) -> None:
        if self._syncing or self.summary:
            return
        self._syncing = True
        try:
            self.value.set(self.shown.get())
        finally:
            self._syncing = False

    def _on_paste(self, _event=None) -> str:
        if str(self["state"]) == "disabled":
            return "break"
        try:
            text = self.paste(self.clipboard_get())
        except tk.TclError:
            return "break"
        if not text:
            return "break"
        content = bool(self.describe and self.describe(text) is not None)
        if content or self.summary:
            self.value.set(text)
        else:
            start, end = self.index("insert"), self.index("insert")
            if self.selection_present():
                start, end = self.index("sel.first"), self.index("sel.last")
            current = self.shown.get()
            new = current[:start] + text + current[end:]
            if _unsafe(new):
                self.value.set(new)
            else:
                self.shown.set(new)
                self.icursor(start + len(text))
                self.selection_clear()
        if content and self.on_content:
            self.on_content(text)
        return "break"

    def _clear_summary(self, _event=None) -> Optional[str]:
        if not self.summary or str(self["state"]) == "disabled":
            return None
        self.value.set("")
        return "break"

    def destroy(self) -> None:
        for variable, trace in self._traces:
            try:
                variable.trace_remove("write", trace)
            except tk.TclError:
                pass
        self._traces = []
        super().destroy()


def entry(parent, style: Style, variable: tk.Variable, **kw) -> LineEntry:
    c = style.c
    return LineEntry(parent, variable, font=style.fonts["body"], bg=c["input"], fg=c["text"],
                     insertbackground=c["text"], disabledbackground=c["input"], readonlybackground=c["input"],
                     relief="flat", highlightthickness=1, highlightbackground=c["line"], highlightcolor=c["accent"],
                     **kw)


class Stepper(tk.Frame):
    """數字欄位＋扁平的上下箭頭（tk.Spinbox 的箭頭固定是系統的立體樣式）"""

    def __init__(self, parent, style: Style, variable: tk.Variable, from_: int, to: int):
        c = style.c
        super().__init__(parent, bg=c["input"], highlightthickness=1, highlightbackground=c["line"],
                         highlightcolor=c["accent"])
        self.variable, self.from_, self.to = variable, from_, to
        self.entry = tk.Entry(self, textvariable=variable, width=4, font=style.fonts["body"], bg=c["input"],
                              fg=c["text"], insertbackground=c["text"], relief="flat", highlightthickness=0, bd=0)
        self.entry.pack(side="left", padx=(style.px(6), 0), ipady=style.px(3))
        self.entry.bind("<Up>", lambda _e: self.step(1))
        self.entry.bind("<Down>", lambda _e: self.step(-1))
        self.entry.bind("<<Paste>>", self._paste)
        arrows = tk.Frame(self, bg=c["input"])
        arrows.pack(side="right", fill="y")
        w, h = style.px(20), style.px(13)
        for delta, points in ((1, (.3, .65, .5, .35, .7, .65)), (-1, (.3, .35, .5, .65, .7, .35))):
            arrow = tk.Canvas(arrows, width=w, height=h, bg=c["panel"], highlightthickness=0, cursor="hand2")
            arrow.create_polygon([v * (w if i % 2 == 0 else h) for i, v in enumerate(points)], fill=c["text"])
            arrow.pack(expand=True, fill="both", pady=(0, 0 if delta < 0 else 1))
            arrow.bind("<Button-1>", lambda _e, d=delta: self.step(d))

    def _paste(self, _event=None) -> str:
        try:
            digits = "".join(ch for ch in self.clipboard_get()[:100] if ch in "0123456789")[:6]
        except tk.TclError:
            digits = ""
        if digits:
            self.variable.set(digits)
        return "break"

    def step(self, delta: int) -> str:
        try:
            value = int(self.variable.get()) + delta
        except (tk.TclError, ValueError):       # 欄位內容不是數字
            value = self.from_
        self.variable.set(max(self.from_, min(value, self.to)))
        return "break"


class Scrollbar(tk.Canvas):
    """跟著配色的扁平捲軸（tk.Scrollbar 在 Windows 上無法改色）"""

    def __init__(self, parent, style: Style, command: Callable[..., None]):
        c = style.c
        super().__init__(parent, width=style.px(10), height=1, bg=c["bg"], highlightthickness=0)
        self.style, self.command = style, command
        self.first, self.last = 0.0, 1.0
        self.grab_offset: Optional[int] = None
        self.hover = False
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Button-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))

    def set(self, first, last) -> None:
        self.first, self.last = float(first), float(last)
        self.redraw()

    def thumb(self) -> tuple[int, int]:
        height = self.winfo_height()
        length = max(int((self.last - self.first) * height), self.style.px(24))
        top = min(int(self.first * height), max(height - length, 0))
        return top, top + length

    def redraw(self) -> None:
        self.delete("all")
        top, bottom = self.thumb()
        active = self.hover or self.grab_offset is not None
        self.create_rectangle(self.style.px(2), top, self.style.px(9), bottom, outline="",
                              fill=self.style.c["dim" if active else "thumb"])

    def press(self, event) -> None:
        top, bottom = self.thumb()
        if top <= event.y <= bottom:
            self.grab_offset = event.y - top
        else:
            self.command("scroll", 1 if event.y > bottom else -1, "pages")

    def drag(self, event) -> None:
        if self.grab_offset is not None:
            self.command("moveto", (event.y - self.grab_offset) / max(self.winfo_height(), 1))

    def release(self, _event=None) -> None:
        self.grab_offset = None
        self.redraw()

    def _hover(self, on: bool) -> None:
        self.hover = on
        self.redraw()


class _Bound(tk.Frame):
    """跟著變數重畫的元件；銷毀時解除監看（畫面切換配色時會整個重建）"""

    def __init__(self, parent, variable: tk.Variable):
        super().__init__(parent, bg=parent["bg"])
        self.variable = variable
        self._trace = variable.trace_add("write", lambda *_: self.redraw())

    def redraw(self) -> None:
        raise NotImplementedError

    def destroy(self) -> None:
        try:
            self.variable.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        super().destroy()


class Check(_Bound):
    def __init__(self, parent, style: Style, text: str, variable: tk.BooleanVar, tip: str = "", enabled: bool = True):
        super().__init__(parent, variable)
        c, self.style, self.enabled = style.c, style, enabled
        size = style.px(18)
        self.box = tk.Canvas(self, width=size, height=size, bg=self["bg"], takefocus=int(enabled),
                             highlightthickness=1, highlightbackground=self["bg"], highlightcolor=c["text"])
        self.box.grid(row=0, column=0, sticky="n", pady=(style.px(2), 0))
        label = tk.Label(self, text=text, font=style.fonts["body"], bg=self["bg"],
                         fg=c["text" if enabled else "dim"])
        label.grid(row=0, column=1, sticky="w", padx=style.px(6))
        widgets = [self.box, label]
        if tip:
            note = tk.Label(self, text=tip, font=style.fonts["small"], bg=self["bg"], fg=c["dim"],
                            justify="left", anchor="w")
            note.grid(row=1, column=1, sticky="w", padx=style.px(6))
            # 依所在分頁的寬度換行（元件本身的寬度會跟著長說明撐大）
            parent.bind("<Configure>", lambda e: note.configure(wraplength=max(e.width - size * 3, 200)), add="+")
            widgets.append(note)
        for widget in widgets:
            widget.configure(cursor="hand2" if enabled else "")
            widget.bind("<Button-1>", self.toggle)
        self.box.bind("<space>", self.toggle)
        self.redraw()

    def toggle(self, _event=None) -> None:
        if self.enabled:
            self.variable.set(not self.variable.get())

    def redraw(self) -> None:
        c, s = self.style.c, self.style.px(18)
        on = bool(self.variable.get())
        self.box.delete("all")
        self.box.create_rectangle(1, 1, s - 1, s - 1, outline=c["accent" if on else "dim"],
                                  fill=c["accent"] if on else c["input"])
        if on:
            self.box.create_line(s * .22, s * .52, s * .43, s * .72, s * .8, s * .3,
                                 fill=c["on_accent"], width=self.style.px(2))


class Segmented(_Bound):
    def __init__(self, parent, style: Style, variable: tk.StringVar, choices: Sequence[tuple[str, str]],
                 command: Optional[Callable[[], None]] = None):
        super().__init__(parent, variable)
        self.style, self.command, self.buttons = style, command, {}
        for value, text in choices:
            button = Button(self, style, text, lambda v=value: self.choose(v))
            self.buttons[value] = button
        self.columns = 0
        self.arrange(len(self.buttons))
        self.redraw()

    def arrange(self, columns: int) -> None:
        if columns == self.columns:
            return
        self.columns = columns
        for i, button in enumerate(self.buttons.values()):
            button.grid(row=i // columns, column=i % columns, sticky="ew")

    def fit(self, width: int) -> None:
        """寬度放不下一排時改成兩欄"""
        need = sum(button.winfo_reqwidth() for button in self.buttons.values())
        self.arrange(len(self.buttons) if need <= width else 2)

    def choose(self, value: str) -> None:
        if value == self.variable.get():
            return
        self.variable.set(value)
        if self.command:
            self.after_idle(self.command)

    def redraw(self) -> None:
        c = self.style.c
        for value, button in self.buttons.items():
            on = value == self.variable.get()
            button.configure(bg=c["accent" if on else "input"], fg=c["on_accent" if on else "text"],
                             highlightbackground=c["accent" if on else "line"])


class TabBar(tk.Canvas):
    """標籤卡：先用完可用寬度，放不下才把較長的名稱以「…」截斷（停留時顯示全名）"""

    def __init__(self, parent, style: Style, labels: Sequence[str], selected: str, command: Callable[[str], None]):
        self.style, self.labels, self.selected, self.command = style, list(labels), selected, command
        super().__init__(parent, bg=style.c["bg"], height=style.px(38), highlightthickness=1,
                         highlightbackground=style.c["bg"], highlightcolor=style.c["accent"], takefocus=1, width=1)
        self.shown: list[str] = []
        self.bounds: list[tuple[int, int]] = []
        self.tooltip = Tooltip(self)
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Left>", lambda _e: self._step(-1))
        self.bind("<Right>", lambda _e: self._step(1))

    def redraw(self) -> None:
        c, s = self.style.c, self.style
        width, height = self.winfo_width(), self.winfo_height()
        regular, bold = s.fonts["body"], s.fonts["bold"]
        pad = s.px(14)
        naturals = [bold.measure(t) + pad * 2 for t in self.labels]
        widths = fit_widths(naturals, width - 2)
        self.delete("all")
        self.shown, self.bounds, x = [], [], 1
        self.create_line(0, height - 1, width, height - 1, fill=c["line"])
        for label, natural, w in zip(self.labels, naturals, widths):
            on = label == self.selected
            font = bold if on else regular
            inner = w - pad * 2
            if w < natural:     # 截斷時縮小左右留白，多顯示一些字
                inner = w - s.px(8)
            text = ellipsize(label, inner, font.measure)
            if on:
                self.create_rectangle(x, s.px(2), x + w, height, fill=c["panel"], outline=c["line"])
                self.create_rectangle(x, s.px(2), x + w + 1, s.px(5), fill=c["accent"], outline="")
            self.create_text(x + w / 2, height / 2 + s.px(2), text=text, font=font,
                             fill=c["text" if on else "dim"])
            self.shown.append(text)
            self.bounds.append((x, x + w))
            x += w

    def _index(self, x: int) -> Optional[int]:
        return next((i for i, (a, b) in enumerate(self.bounds) if a <= x < b), None)

    def _motion(self, event) -> None:
        i = self._index(event.x)
        text = self.labels[i] if i is not None and self.shown[i] != self.labels[i] else ""
        self.configure(cursor="hand2" if i is not None else "")
        if text != self.tooltip.text:
            self.tooltip.text = text
            self.tooltip.schedule()

    def _click(self, event) -> None:
        self.focus_set()
        i = self._index(event.x)
        if i is not None:
            self.select(self.labels[i])

    def _step(self, delta: int) -> None:
        self.select(self.labels[(self.labels.index(self.selected) + delta) % len(self.labels)])

    def select(self, label: str) -> None:
        self.selected = label
        self.redraw()
        self.command(label)


class Row:
    """清單一列要顯示的內容"""

    def __init__(self, key: int, color: str, ratio: float, name: str, detail: str, state: str, progress: str,
                 actions: Sequence[tuple[str, str]]):
        self.key, self.color, self.ratio = key, color, ratio
        self.name, self.detail, self.state, self.progress = name, detail, state, progress
        self.actions = list(actions)        # [(動作代號, 按鈕文字)]


class QueueList(tk.Frame):
    """下載佇列：整列依進度填色，左側色條與文字同時標示狀態"""

    def __init__(self, parent, style: Style, on_action: Callable[[int, str], None],
                 on_select: Callable[[Optional[int]], None], empty_text: str,
                 on_menu: Optional[Callable[[int, int, int], None]] = None):
        super().__init__(parent, bg=style.c["bg"])
        self.style, self.on_action, self.on_select, self.empty_text = style, on_action, on_select, empty_text
        self.on_menu = on_menu
        self.rows: list[Row] = []
        self.selected: Optional[int] = None
        self.canvas = tk.Canvas(self, bg=style.c["bg"], highlightthickness=0, width=1, height=1,
                                yscrollincrement=style.px(20))
        self.scrollbar = Scrollbar(self, style, self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.tooltip = Tooltip(self.canvas)
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Button-3>", self._menu)
        self.hits: list[tuple[int, int, int, int, int, str]] = []       # x1, y1, x2, y2, key, action
        self.tips: list[tuple[int, int, int, int, str]] = []

    def set_rows(self, rows: list[Row], selected: Optional[int]) -> None:
        self.rows, self.selected = rows, selected
        self.redraw()

    def redraw(self) -> None:
        s, c, cv = self.style, self.style.c, self.canvas
        width = cv.winfo_width()
        cv.delete("all")
        self.hits, self.tips = [], []
        if not self.rows:
            cv.create_text(width / 2, max(cv.winfo_height() / 2 - s.px(10), s.px(40)), text=self.empty_text,
                           font=s.fonts["body"], fill=c["dim"], justify="center", width=max(width - s.px(40), 100))
        height, gap = s.px(56), s.px(6)
        small, body, bold = s.fonts["small"], s.fonts["body"], s.fonts["bold"]
        compact = width < s.px(620)       # 很窄時進度併到第二行，按鈕縮小
        button_w, button_h = s.px(62 if compact else 86), s.px(28)
        buttons_w = 2 * (button_w + s.px(6)) + s.px(6)
        narrow = width < s.px(760)
        state_w = s.px(96 if narrow else 120)
        # 進度欄至少放得下最長的進度文字，百分比不會被截掉
        progress_w = max([s.px(150 if narrow else 220), *(body.measure(r.progress) + s.px(8) for r in self.rows)])
        name_x = s.px(18)
        for index, row in enumerate(self.rows):
            y = index * (height + gap)
            x2 = width - 1
            cv.create_rectangle(0, y, x2, y + height, fill=c["panel"],
                                outline=c["accent" if row.key == self.selected else "line"])
            if row.ratio > 0:
                cv.create_rectangle(1, y + 1, max(x2 * min(row.ratio, 1), 2), y + height,
                                    fill=c[f"{row.color}_bg"], outline="")
            cv.create_rectangle(0, y, s.px(5), y + height + 1, fill=c[row.color], outline="")
            # 可用寬度依這一列實際的按鈕數
            slot = button_w + s.px(6)
            buttons_x = x2 - (len(row.actions) * slot + s.px(6))
            if compact:     # 第一行：名稱與狀態；第二行整行給進度與說明
                right = buttons_x - s.px(8)
                detail_w = max(right - name_x, s.px(40))
                name_w = max(detail_w - bold.measure(row.state) - s.px(8), s.px(40))
                shown_progress = row.progress
                if body.measure(shown_progress) > detail_w and "（" in shown_progress:
                    shown_progress = shown_progress[shown_progress.index("（"):]
                full_detail = row.detail if row.progress == "—" else f"{shown_progress}　{row.detail}"
                state_x, state_y, anchor, tip_right = right, y + s.px(18), "e", buttons_x
            else:           # 狀態與進度欄對齊；名稱放不下時才往右使用沒有按鈕的空位
                full_detail = row.detail
                aligned = x2 - (2 * slot + s.px(6))
                text_w = aligned - s.px(8) - progress_w - state_w - name_x - s.px(10)
                if bold.measure(row.name) > text_w or small.measure(row.detail) > text_w:
                    aligned = max(aligned, buttons_x)
                state_x = aligned - s.px(8) - progress_w - state_w
                name_w = detail_w = max(state_x - name_x - s.px(10), s.px(40))
                state_y, anchor, tip_right = y + height / 2, "w", state_x
                cv.create_text(aligned - s.px(8), y + height / 2, text=row.progress, font=body,
                               fill=c["text"], anchor="e")
            name = ellipsize(row.name, name_w, bold.measure)
            detail = ellipsize(full_detail, detail_w, small.measure)
            cv.create_text(name_x, y + s.px(18), text=name, font=bold, fill=c["text"], anchor="w")
            cv.create_text(name_x, y + s.px(40), text=detail, font=small, fill=c["text"], anchor="w")
            if name != row.name or detail != full_detail:
                self.tips.append((0, y, tip_right, y + height, f"{row.name}\n{full_detail}"))
            cv.create_text(state_x, state_y, text=row.state, font=bold, fill=c[row.color], anchor=anchor)
            bx = x2 - s.px(8) - button_w
            for action, label in reversed(row.actions):
                by = y + (height - button_h) // 2
                cv.create_rectangle(bx, by, bx + button_w, by + button_h, fill=c["panel"], outline=c["line"])
                cv.create_text(bx + button_w / 2, by + button_h / 2, text=label, font=small, fill=c["text"])
                self.hits.append((bx, by, bx + button_w, by + button_h, row.key, action))
                bx -= button_w + s.px(6)
        total = len(self.rows) * (height + gap)
        cv.configure(scrollregion=(0, 0, width, max(total, cv.winfo_height())))
        if total > cv.winfo_height() > 1:
            if not self.scrollbar.winfo_manager():
                self.scrollbar.pack(side="right", fill="y")
        elif self.scrollbar.winfo_manager():
            self.scrollbar.pack_forget()
            cv.yview_moveto(0)

    def _hit(self, event) -> Optional[tuple[int, str]]:
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        return next(((key, a) for x1, y1, x2, y2, key, a in self.hits if x1 <= x <= x2 and y1 <= y <= y2), None)

    def _click(self, event) -> None:
        hit = self._hit(event)
        if hit:
            self.on_action(*hit)
            return
        self.on_select(self._row_at(event.y))

    def _row_at(self, y: int) -> Optional[int]:
        index = int(self.canvas.canvasy(y) // self.style.px(62))
        return self.rows[index].key if 0 <= index < len(self.rows) else None

    def _menu(self, event) -> None:
        key = self._row_at(event.y)
        if key is not None and self.on_menu:
            self.tooltip.hide()
            self.on_menu(key, event.x_root, event.y_root)

    def _motion(self, event) -> None:
        self.canvas.configure(cursor="hand2" if self._hit(event) else "")
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        text = next((t for x1, y1, x2, y2, t in self.tips if x1 <= x <= x2 and y1 <= y <= y2), "")
        if text != self.tooltip.text:
            self.tooltip.text = text
            self.tooltip.schedule()

    def _wheel(self, event) -> None:
        if self.scrollbar.winfo_manager():
            self.canvas.yview_scroll(-int(event.delta / 40), "units")


class PopupMenu(tk.Toplevel):
    """跟著配色的右鍵選單（tk.Menu 在 Windows 上大部分顏色改不了）。items：[(文字, 是否可用, 動作)]"""

    def __init__(self, parent, style: Style, items: Sequence[tuple[str, bool, Callable[[], None]]], x: int, y: int):
        c = style.c
        super().__init__(parent, bg=c["line"])
        self.withdraw()
        self.wm_overrideredirect(True)
        self.items = list(items)
        body = tk.Frame(self, bg=c["panel"])
        body.pack(padx=1, pady=1)
        for text, enabled, command in self.items:
            label = tk.Label(body, text=text, font=style.fonts["body"], anchor="w", padx=style.px(18),
                             pady=style.px(5), bg=c["panel"], fg=c["text" if enabled else "dim"],
                             cursor="hand2" if enabled else "")
            label.pack(fill="x")
            if enabled:
                label.bind("<Enter>", lambda _e, w=label: w.configure(bg=c["accent"], fg=c["on_accent"]))
                label.bind("<Leave>", lambda _e, w=label: w.configure(bg=c["panel"], fg=c["text"]))
                label.bind("<ButtonRelease-1>", lambda _e, f=command: self.choose(f))
        self.update_idletasks()
        x = min(x, self.winfo_screenwidth() - self.winfo_reqwidth())
        y = min(y, self.winfo_screenheight() - self.winfo_reqheight())
        self.geometry(f"+{x}+{y}")
        self.deiconify()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<FocusOut>", lambda _e: self.destroy())
        self.bind("<ButtonPress>", self._outside)
        self.after(10, self._capture)

    def _capture(self) -> None:
        if self.winfo_exists() and self.winfo_viewable():
            self.grab_set()         # 點選單以外的地方時收起
            self.focus_force()

    def _outside(self, event) -> None:
        x, y = event.x_root - self.winfo_rootx(), event.y_root - self.winfo_rooty()
        if not (0 <= x < self.winfo_width() and 0 <= y < self.winfo_height()):
            self.destroy()

    def choose(self, command: Callable[[], None]) -> None:
        self.destroy()
        command()
