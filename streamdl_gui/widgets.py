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


def entry(parent, style: Style, variable: tk.Variable, **kw) -> tk.Entry:
    c = style.c
    return tk.Entry(parent, textvariable=variable, font=style.fonts["body"], bg=c["input"], fg=c["text"],
                    insertbackground=c["text"], disabledbackground=c["input"], relief="flat",
                    highlightthickness=1, highlightbackground=c["line"], highlightcolor=c["accent"], **kw)


def spinbox(parent, style: Style, variable: tk.Variable, from_: int, to: int) -> tk.Spinbox:
    c = style.c
    return tk.Spinbox(parent, textvariable=variable, from_=from_, to=to, width=5, font=style.fonts["body"],
                      bg=c["input"], fg=c["text"], insertbackground=c["text"], buttonbackground=c["panel"],
                      relief="flat", highlightthickness=1, highlightbackground=c["line"], highlightcolor=c["accent"])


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
            button.pack(side="left")
            self.buttons[value] = button
        self.redraw()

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
                 on_select: Callable[[Optional[int]], None], empty_text: str):
        super().__init__(parent, bg=style.c["bg"])
        self.style, self.on_action, self.on_select, self.empty_text = style, on_action, on_select, empty_text
        self.rows: list[Row] = []
        self.selected: Optional[int] = None
        self.canvas = tk.Canvas(self, bg=style.c["bg"], highlightthickness=0, width=1, height=1,
                                yscrollincrement=style.px(20))
        self.scrollbar = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.tooltip = Tooltip(self.canvas)
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Motion>", self._motion)
        self.canvas.bind("<MouseWheel>", self._wheel)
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
        state_w = s.px(66 if compact else 96 if narrow else 120)
        progress_w = 0 if compact else s.px(150 if narrow else 220)
        for index, row in enumerate(self.rows):
            y = index * (height + gap)
            x2 = width - 1
            cv.create_rectangle(0, y, x2, y + height, fill=c["panel"],
                                outline=c["accent" if row.key == self.selected else "line"])
            if row.ratio > 0:
                cv.create_rectangle(1, y + 1, max(x2 * min(row.ratio, 1), 2), y + height,
                                    fill=c[f"{row.color}_bg"], outline="")
            cv.create_rectangle(0, y, s.px(5), y + height + 1, fill=c[row.color], outline="")
            name_x = s.px(18)
            buttons_x = x2 - buttons_w
            progress_right = buttons_x - s.px(8)
            state_x = progress_right - progress_w - state_w
            name_w = max(state_x - name_x - s.px(10), s.px(40))
            full_detail = row.detail
            if compact and row.progress != "—":
                full_detail = f"{row.progress}　{row.detail}"
            name = ellipsize(row.name, name_w, bold.measure)
            detail = ellipsize(full_detail, name_w, small.measure)
            cv.create_text(name_x, y + s.px(18), text=name, font=bold, fill=c["text"], anchor="w")
            cv.create_text(name_x, y + s.px(40), text=detail, font=small, fill=c["text"], anchor="w")
            if name != row.name or detail != full_detail:
                self.tips.append((0, y, state_x, y + height, f"{row.name}\n{full_detail}"))
            cv.create_text(state_x, y + height / 2, text=row.state, font=bold, fill=c[row.color], anchor="w")
            if progress_w:
                cv.create_text(progress_right, y + height / 2,
                               text=ellipsize(row.progress, progress_w, body.measure), font=body,
                               fill=c["text"], anchor="e")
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
        index = int(self.canvas.canvasy(event.y) // self.style.px(62))
        self.on_select(self.rows[index].key if 0 <= index < len(self.rows) else None)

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
