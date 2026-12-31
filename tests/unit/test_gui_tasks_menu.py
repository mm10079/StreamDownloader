"""右鍵選單（開啟資料夾 / 移動 / 刪除）、支援頁、帳號清單、畫質與併發設定"""
import json
import time
from pathlib import Path

import pytest

from streamdl_gui import files, tasks

from .test_gui_queue import app, result  # noqa: F401（app 為 fixture）


def pump(window, until, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not until():
        window.update()
        time.sleep(0.02)
    return until()


def make(path: Path, text="x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def with_files(app, tmp_path):
    """一個進行中的任務，回報它建立了備份與輸出檔；另有一個不屬於它的檔案"""
    task = app.add_download("http://h/a.m3u8")
    out = task.base = Path(task.overrides["output"])     # 假的下載執行緒不經過 _start_runner
    backup, video = make(out / "backup" / "media" / "store.json").parent, make(out / "media.mp4")
    other = make(out / "other.mp4")
    task.events.put(("event", {"type": "state", "state": "files", "used": [str(backup)],
                               "created": [str(backup), str(video)], "dirs": [str(out / "backup")]}))
    assert pump(app, lambda: bool(task.created))
    return task, backup, video, other


def answer(app, monkeypatch, value):
    asked = []

    def message(title, text, choices=None, **kwargs):
        asked.append((title, text, choices, list(kwargs.get("lines", ()))))
        return value

    monkeypatch.setattr(app, "_message", message)
    return asked


def fake_recycle(monkeypatch, fail=False):
    removed = []

    def recycle(paths):
        if fail:
            raise files.FileError("回收筒無法使用")
        removed.extend(paths)

    monkeypatch.setattr(files, "recycle", recycle)
    return removed


def test_menu_disables_what_does_not_apply(app):
    task = app.add_download("http://h/a.m3u8")
    app._open_menu(task.id, 10, 10)
    assert [label for label, _, _ in app.menu.items] == ["開啟資料夾", "預覽播放（尚未開始下載）", "移動路徑…", "刪除任務…"]
    task.busy_files = True
    app._open_menu(task.id, 10, 10)
    assert [enabled for _, enabled, _ in app.menu.items[1:]] == [False, False, False]
    app.menu.destroy()


@pytest.mark.parametrize("choice", [None, "keep"])
def test_delete_cancel_and_remove_only(app, tmp_path, monkeypatch, choice):
    task, backup, video, _ = with_files(app, tmp_path)
    removed = fake_recycle(monkeypatch)
    asked = answer(app, monkeypatch, choice)
    app.delete_task(task)
    assert str(video) in asked[0][3] and str(backup) in asked[0][3]        # 刪前列出位置
    if choice is None:
        assert task in app.queue.tasks and not task.runner.calls
    else:
        assert pump(app, lambda: task not in app.queue.tasks) and video.is_file() and not removed


def test_delete_with_files_stops_first_and_only_takes_its_own(app, tmp_path, monkeypatch):
    task, backup, video, other = with_files(app, tmp_path)
    second = app.add_download("http://h/b.m3u8")
    runner = task.runner
    order = []
    monkeypatch.setattr(files, "recycle", lambda paths: order.append((task.running, list(paths))))
    answer(app, monkeypatch, "files")
    app.delete_task(task)
    assert runner.calls == ["soft", "force"] and not order      # 停止事件處理完之前不刪除
    assert pump(app, lambda: task not in app.queue.tasks)
    assert order == [(False, sorted([backup, video]))] and other not in order[0][1]
    assert second.running and not second.runner.calls           # 不影響其他任務與它的瀏覽器


def test_failed_delete_keeps_the_task(app, tmp_path, monkeypatch):
    task, _, video, _ = with_files(app, tmp_path)
    fake_recycle(monkeypatch, fail=True)
    answer(app, monkeypatch, "files")
    app.delete_task(task)
    assert pump(app, lambda: app.notice_window is not None)
    assert task in app.queue.tasks and video.is_file() and not task.locked


def test_move_while_downloading_waits_for_the_end(app, tmp_path, monkeypatch):
    task, backup, video, other = with_files(app, tmp_path)
    destination = tmp_path / "new"
    destination.mkdir()
    monkeypatch.setattr(app, "_system_dialog", lambda *a, **k: str(destination))
    app.move_task(task)
    assert task.pending_move == destination and video.is_file()
    task.events.put(("done", result(False, "中斷")))
    assert pump(app, lambda: task.base == destination)
    assert (destination / "media.mp4").is_file() and (destination / "backup" / "media" / "store.json").is_file()
    assert other.is_file() and not video.exists()
    assert task.overrides["output"] == str(destination)
    app.queue.retry(task)                                       # 續傳到新位置
    assert task.running and task.base == destination


def test_move_conflict_keeps_everything(app, tmp_path, monkeypatch):
    task, _, video, _ = with_files(app, tmp_path)
    task.events.put(("cancelled", None))
    assert pump(app, lambda: task.state == tasks.STOPPED)
    destination = tmp_path / "new"
    make(destination / "media.mp4", "old")
    monkeypatch.setattr(app, "_system_dialog", lambda *a, **k: str(destination))
    app.move_task(task)
    assert video.is_file() and (destination / "media.mp4").read_text(encoding="utf-8") == "old"
    assert task.base != destination and app.notice_window.winfo_exists()


def test_move_queued_task_changes_output(app, tmp_path, monkeypatch):
    app.queue.limit = 1
    app.add_download("http://h/a.m3u8")
    task = app.add_download("http://h/b.m3u8")
    monkeypatch.setattr(app, "_system_dialog", lambda *a, **k: str(tmp_path / "new"))
    app.move_task(task)
    assert task.overrides["output"] == str(tmp_path / "new") and not task.running


def test_quality_waiting_state_and_cancel(app):
    task = app.add_download("http://h/a.m3u8")
    task.events.put(("event", {"type": "state", "state": "choosing"}))
    assert pump(app, lambda: task.state == tasks.CHOOSING)
    assert tasks.STATES[task.state][0] == "等待選擇畫質"
    outcome = result(False, "已取消選擇畫質")
    outcome.cancelled = True
    task.events.put(("done", outcome))
    assert pump(app, lambda: task.state == tasks.STOPPED)


def test_choice_dialog_answers_with_the_index(app):
    import concurrent.futures
    from streamdl.utils.log import AskRequest
    task = app.add_download("http://h/a.m3u8")
    for press, expected in (("下載", "1"), ("取消（停止任務）", None)):
        future = concurrent.futures.Future()
        task.events.put(("ask", AskRequest("選擇畫質", kind="choice", choices=("1080p", "720p"), default="1"), future))
        assert pump(app, lambda: app.ask_window is not None)
        buttons = app.ask_window.winfo_children()[-1].winfo_children()
        next(b for b in buttons if b.cget("text") == press).command()
        assert future.result(0) == expected


def test_support_page_lists_adapters(app):
    app.show_page("支援")
    titles = [card[0] for card in app.support_cards]
    assert {"ZAN-LIVE", "串流網址", "瀏覽器捕捉"} <= set(titles)


def test_account_list_saves_per_site(app, tmp_path):
    app.show_page("設定")
    assert {"zaiko", "zan-live", "singular-live"} <= set(app.account_buttons)
    zaiko = next(s for s in app._sites()[0] if s.name == "zaiko")
    app.open_account(zaiko)
    account, password, remember = app.account_window.fields
    account.set("me"), password.set("pw")
    app.account_window.submit()
    assert app.form_options()["accounts"] == {"zaiko": {"account": "me", "password": "pw"}}
    text = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert json.loads(text)["accounts"] == {"zaiko": {"account": "me"}} and '"pw"' not in text


def test_old_single_account_is_not_applied_until_assigned(tmp_path):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui.app import App
    from .test_gui import dispose
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"options": {"account": "old@x", "quality": 2}}), encoding="utf-8")
    try:
        app = App(settings_path=path)
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    app.withdraw()
    try:
        options = app.form_options()
        assert options["accounts"] == {} and "account" not in options
        assert options["quality_mode"] == "index" and options["quality"] == 2       # 舊設定維持可用
        app.save_settings()
        assert json.loads(path.read_text(encoding="utf-8"))["options"]["account"] == "old@x"    # 指定前不遺失
        app._assign_legacy("zan-live")
        assert app.form_options()["accounts"] == {"zan-live": {"account": "old@x", "password": ""}}
        assert "account" not in json.loads(path.read_text(encoding="utf-8"))["options"]
    finally:
        dispose(app)


def test_quality_and_concurrency_settings(app):
    assert app.vars["quality_mode"].get() == "highest"
    app.vars["concurrency"].set(20)
    options = app.form_options()
    assert options["concurrency"] == options["per_host"] == 20
    app.vars["concurrency"].set(999)
    assert app.form_options()["concurrency"] == 32
    task = app.add_download("http://h/a.m3u8", quality_mode="ask", quality="1")
    assert task.overrides["quality_mode"] == "ask" and task.overrides["quality"] == 1


def test_themed_dialogs_return_the_chosen_value(app):
    def press(label):
        app.after(50, lambda: [w.choices[label].command() for w in app.winfo_children()
                               if hasattr(w, "choices")])

    press("取消")
    assert app._message("t", "x", [("好", "ok", True), ("取消", None, True)]) is None
    press("好")
    assert app._message("t", "x", [("好", "ok", True)], lines=["a"] * 20) == "ok" and app.modal_depth == 0
