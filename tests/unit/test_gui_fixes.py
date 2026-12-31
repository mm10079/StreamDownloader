"""更新提示不阻塞佇列、關閉確認期間不套用更新、窄視窗的列版面、扁平捲軸與數字欄位"""
import time
import tkinter as tk

import pytest

from streamdl_gui import tasks, update, widgets

from .test_gui_queue import FakeRunner, app, result  # noqa: F401（app 為 fixture）
from .test_gui_update import release


def pump(window, until, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not until():
        window.update()
        time.sleep(0.02)
    return until()


def forbid_blocking_boxes(monkeypatch):
    from streamdl_gui import app as app_mod

    def blocked(*args, **kwargs):
        raise AssertionError("在輪詢中開啟阻塞的訊息框，佇列會停住")

    for name in ("showwarning", "showerror", "showinfo"):
        monkeypatch.setattr(app_mod.messagebox, name, blocked)


def texts(widget):
    found = [widget.cget("text")] if isinstance(widget, tk.Label) else []
    for child in widget.winfo_children():
        found += texts(child)
    return found


def queue_keeps_running(app):
    app.queue.limit = 1
    first, second = app.add_download("http://h/a.m3u8"), app.add_download("http://h/b.m3u8")
    assert second.state == tasks.QUEUED
    first.events.put(("done", result(True)))
    return pump(app, lambda: first.state == tasks.DONE and second.running)


def test_failed_download_of_update_does_not_stall_the_queue(app, monkeypatch):
    forbid_blocking_boxes(monkeypatch)
    app.release, app.update_state = release(), "downloading"
    app.ui_events.put(("download_failed", "檔案驗證失敗（SHA-256 不符）"))
    assert pump(app, lambda: app.notice_window is not None)
    assert any("SHA-256" in t for t in texts(app.notice_window))
    assert queue_keeps_running(app) and app.notice_window.winfo_exists()


def test_failed_apply_of_update_does_not_stall_the_queue(app, tmp_path, monkeypatch):
    forbid_blocking_boxes(monkeypatch)

    def fail(*args, **kwargs):
        raise update.UpdateError("無法替換程式")

    monkeypatch.setattr(update, "apply", fail)
    monkeypatch.setattr(update, "running_exe", lambda: tmp_path / "x.exe")
    app.release, app.update_state = release(), "ready"
    assert pump(app, lambda: app.notice_window is not None)
    assert queue_keeps_running(app)


@pytest.mark.parametrize("answer", [False, True])
def test_update_is_not_applied_while_close_is_being_confirmed(app, tmp_path, monkeypatch, answer):
    from streamdl_gui import app as app_mod
    applied, closed = [], []
    monkeypatch.setattr(update, "apply", lambda *a, **k: applied.append(a))
    monkeypatch.setattr(update, "running_exe", lambda: tmp_path / "x.exe")
    monkeypatch.setattr(app, "destroy", lambda: closed.append(True))
    task = app.add_download("http://h/a.m3u8")
    app.release, app.update_state = release(), "ready"

    def confirm(*args, **kwargs):       # 確認視窗開著時任務剛好結束，事件迴圈仍在執行
        task.events.put(("done", result(True)))
        assert pump(app, lambda: task.state == tasks.DONE)
        pump(app, lambda: False, timeout=0.4)
        assert not applied and not closed
        return answer

    monkeypatch.setattr(app_mod.messagebox, "askyesno", confirm)
    app._on_close()
    if answer:      # 確定結束：直接關閉，不套用更新
        assert closed == [True] and not applied
    else:           # 取消關閉：恢復自動套用
        assert pump(app, lambda: bool(applied))
    monkeypatch.undo()


# ---------------- 窄視窗的列 ----------------
def drawn(app, width, rows):
    app.list.canvas.winfo_width = lambda: width
    app.list.set_rows(rows, None)
    canvas = app.list.canvas
    return [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]


def row(progress, actions, name="春季公演 第一日 夜場", detail="ZAN-LIVE"):
    return widgets.Row(1, "run", 0.5, name, detail, "下載中", progress, actions)


ONE = [("stop", "停止")]
TWO = [("remove", "移除"), ("retry", "重試")]


@pytest.mark.parametrize("width", [360, 378, 480, 610, 640, 750, 900])
@pytest.mark.parametrize("actions", [ONE, TWO])
def test_percentage_is_never_cut(app, width, actions):
    for progress in ("片段 414 / 900（46%）", "片段 12,056 / 14,200（85%）", "0:56:42 / 1:30:00（63%）"):
        percent = progress[progress.index("（"):]
        assert any(percent in text for text in drawn(app, width, [row(progress, actions)])), progress


def test_row_with_one_button_uses_the_free_space(app):
    name = "深夜聊天室特別版含幕後花絮與演出者訪談完整收錄上下集合併版"
    for width in (378, 900):
        shown = [next(t for t in drawn(app, width, [row("—", actions, name=name)]) if t.startswith("深夜"))
                 for actions in (ONE, TWO)]
        assert len(shown[0]) > len(shown[1]), (width, shown)


# ---------------- 扁平元件 ----------------
def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def test_no_native_scrollbar_or_spinbox(app):
    app.open_add("http://h/a.m3u8")
    assert not [w for w in walk(app) if isinstance(w, (tk.Scrollbar, tk.Spinbox))]
    app.add_window.destroy()


def test_stepper_clamps_and_recovers_from_bad_text(app):
    variable = tk.StringVar(app, "3")
    stepper = widgets.Stepper(app, app.style, variable, 1, 10)
    stepper.step(1)
    assert variable.get() == "4"
    for _ in range(20):
        stepper.step(1)
    assert variable.get() == "10"
    variable.set("abc")
    stepper.step(-1)
    assert variable.get() == "1"
    stepper.destroy()


def test_scrollbar_drag_and_page(app):
    calls = []
    bar = widgets.Scrollbar(app, app.style, lambda *a: calls.append(a))
    bar.winfo_height = lambda: 200
    bar.set("0.0", "0.25")
    assert bar.thumb() == (0, 50)
    bar.press(type("E", (), {"y": 150})())
    bar.press(type("E", (), {"y": 10})())
    bar.drag(type("E", (), {"y": 110})())
    assert calls == [("scroll", 1, "pages"), ("moveto", 0.5)]
    bar.destroy()
