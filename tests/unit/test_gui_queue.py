"""下載佇列：排隊與上限、停止與續傳、事件 → 狀態、同名輸出、版面截斷、介面設定"""
import json
import queue
from pathlib import Path

import pytest

from streamdl.core.result import DownloadResult, StreamOutcome
from streamdl.core.models import StreamKind
from streamdl_gui import config, tasks, theme
from streamdl_gui.layout import ellipsize, fit_widths


class FakeRunner:
    def __init__(self, task):
        self.events, self.calls = task.events, []
        self.thread = self

    def soft_stop(self):
        self.calls.append("soft")

    def force_stop(self):
        self.calls.append("force")
        self.events.put(("cancelled", None))

    def join(self, timeout=None):
        pass


def make_queue(limit=3):
    started = []

    def start(task):
        started.append(task.id)
        return FakeRunner(task)

    return tasks.TaskQueue(start, limit), started


def poll(q):
    seen = []
    q.poll(lambda task, item: seen.append((task.id, item[0])))
    return seen


def result(ok, error=None):
    outcome = StreamOutcome(title="t", kind=StreamKind.HLS, url="u", ok=ok, error=error)
    return DownloadResult(url="u", streams=[outcome], output_dir=Path("out"))


def add(q, n):
    return [q.add(f"http://h/{i}.m3u8", {"output": "out"}) for i in range(n)]


def test_default_limit_is_three_and_others_wait():
    q, started = make_queue(tasks.DEFAULT_LIMIT)
    items = add(q, 5)
    assert tasks.DEFAULT_LIMIT == 3 and started == [1, 2, 3]
    assert [t.state for t in items[3:]] == [tasks.QUEUED] * 2
    items[1].events.put(("done", result(True)))
    poll(q)
    assert started == [1, 2, 3, 4] and items[1].state == tasks.DONE and items[4].state == tasks.QUEUED


def test_changing_limit_starts_more_and_never_interrupts():
    q, started = make_queue(1)
    items = add(q, 3)
    q.limit = 3
    q.schedule()
    assert started == [1, 2, 3]
    q.limit = 1
    q.schedule()
    assert all(t.running for t in items)
    q.limit = 99
    assert q.limit == tasks.MAX_LIMIT


def test_failure_and_stop_do_not_affect_other_tasks():
    q, started = make_queue(2)
    a, b, c = add(q, 3)
    a.events.put(("failed", "RuntimeError: boom"))
    poll(q)
    assert a.state == tasks.FAILED and b.running and c.running and not b.runner.calls
    assert q.stop(b) == 1 and b.state == tasks.STOPPING and b.runner.calls == ["soft"]
    assert c.state == tasks.PREPARING and not c.runner.calls
    assert q.stop(b) == 2
    poll(q)
    assert b.state == tasks.STOPPED and c.running


def test_start_error_marks_only_that_task():
    def start(task):
        if task.id == 1:
            raise OSError("無法建立資料夾")
        return FakeRunner(task)

    q = tasks.TaskQueue(start, 1)
    a, b = add(q, 2)
    q.schedule()
    assert a.state == tasks.FAILED and "無法建立資料夾" in a.message and b.running


def test_stop_then_resume_keeps_url_and_output_name():
    q, started = make_queue(1)
    a, b = add(q, 2)
    q.stop(a)
    q.stop(a)
    poll(q)
    assert a.state == tasks.STOPPED and b.running
    before = dict(a.overrides)
    q.retry(a)
    assert a.state == tasks.QUEUED and a.stop_level == 0 and a.overrides == before    # 名額已滿：排隊
    b.events.put(("done", result(True)))
    poll(q)
    assert a.running and started == [1, 2, 1]


def test_soft_stop_that_completes_is_done_and_incomplete_is_stopped():
    q, _ = make_queue(2)
    a, b = add(q, 2)
    q.stop(a)
    q.stop(b)
    a.events.put(("done", result(True)))
    b.events.put(("done", result(False, "合併失敗")))
    poll(q)
    assert a.state == tasks.DONE and b.state == tasks.STOPPED and "合併失敗" in b.message


def test_queued_task_is_removed_by_stop_and_duplicate_url_rejected():
    q, _ = make_queue(1)
    a, b = add(q, 2)
    with pytest.raises(tasks.DuplicateTask):
        q.add(a.url)
    assert q.stop(b) == 0 and q.tasks == [a]


def test_lingering_browser_does_not_use_a_slot():
    q, started = make_queue(1)
    a, b = add(q, 2)
    a.events.put(("event", {"type": "state", "state": "lingering"}))
    poll(q)
    assert a.state == tasks.BROWSER and b.running and q.busy()


def progress(pid, stage, completed, total, status="running"):
    return {"type": "progress", "id": pid, "status": status, "stage": stage, "completed": completed,
            "total": total, "description": ""}


def test_events_drive_one_row_through_its_stages():
    task = tasks.Task(1, "http://h/a.m3u8", {"title": "media"}, state=tasks.PREPARING)
    task.handle_event({"type": "state", "state": "job", "title": "公演", "extractor": "zaiko"})
    task.handle_event({"type": "state", "state": "waiting"})
    assert task.state == tasks.WAITING and task.name == "公演" and task.summary() == (0.0, "—")
    task.handle_event(progress(1, "download", 45, 90, "started"))
    task.handle_event(progress(2, "download", 45, 90, "started"))
    assert task.state == tasks.DOWNLOADING and task.summary() == (0.5, "片段 90 / 180（50%）")
    assert "2 個串流" in task.detail()
    task.handle_event(progress(1, "download", 90, 90, "finished"))
    task.handle_event(progress(2, "download", 90, 90, "finished"))
    task.handle_event(progress(3, "decrypt", 1024, 2048))
    assert task.state == tasks.DECRYPTING and task.summary()[1] == "1.0KB / 2.0KB（50%）"
    task.handle_event(progress(3, "decrypt", 2048, 2048, "finished"))
    task.handle_event(progress(4, "merge", 60, 120))
    assert task.state == tasks.MERGING and task.summary() == (0.5, "0:01:00 / 0:02:00（50%）")
    task.finish("done", result(True))
    assert task.state == tasks.DONE and task.summary()[0] == 1.0


def test_live_stream_shows_count_without_percent():
    task = tasks.Task(1, "http://h/a.m3u8", state=tasks.PREPARING)
    task.handle_event(progress(1, "live", 1204, 1206))
    assert task.state == tasks.LIVE and task.summary() == (1.0, "已下載 1,204 片段")


def test_default_title_never_shares_backup_with_another_source(tmp_path):
    out = str(tmp_path)
    store = tmp_path / "backup" / "media" / "video"
    store.mkdir(parents=True)
    (store / "store.json").write_text(json.dumps({"source_url": "http://h/old.m3u8?sig=1"}), encoding="utf-8")
    q, _ = make_queue()
    assert q.add("http://h/old.m3u8?sig=2", {"output": out}).overrides["title"] == "media"      # 續傳
    q2, _ = make_queue()
    assert q2.add("http://h/new.m3u8", {"output": out}).overrides["title"] == "media (2)"
    assert q2.add("http://h/more.m3u8", {"output": out}).overrides["title"] == "media (3)"
    assert q2.add("http://h/x.m3u8", {"output": out, "title": "自訂"}).overrides["title"] == "自訂"
    assert q2.add("http://h/y.m3u8", {"output": out, "title": "自訂"}).overrides["title"] == "自訂 (2)"
    assert q2.add("http://h/z.m3u8", {"output": out + "-b"}).overrides["title"] == "media"


def test_url_from_clipboard_text():
    assert tasks.url_from_text("看這個 https://h/a.m3u8?t=1&e=2 謝謝") == "https://h/a.m3u8?t=1&e=2"
    assert tasks.url_from_text("沒有網址") == "" and tasks.url_from_text("") == ""


# ---------------- 版面 ----------------
def test_tabs_use_all_width_before_truncating():
    naturals = [50, 90, 90, 100]
    assert fit_widths(naturals, 400) == naturals and fit_widths(naturals, 330) == naturals
    widths = fit_widths(naturals, 300)
    assert sum(widths) == 300 and widths[0] == 50 and max(widths) - min(widths[1:]) <= 1
    assert sum(fit_widths(naturals, 120)) == 120


def test_ellipsize_only_when_it_does_not_fit():
    measure = len
    assert ellipsize("網路與解密", 5, measure) == "網路與解密"
    assert ellipsize("網路與解密", 4, measure) == "網路與…"
    assert ellipsize("網路與解密", 1, measure) == "…"


# ---------------- 介面設定 ----------------
def test_old_config_file_still_loads_and_gets_ui_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 1, "options": {"quality": 2, "output": "D:/v"},
                                "window": {"geometry": "920x820", "advanced": True}}), encoding="utf-8")
    settings = config.load(path)
    assert settings["options"]["quality"] == 2 and settings["window"]["advanced"] is True
    assert settings["ui"] == {"theme": "dark", "max_tasks": 3, "check_updates": True, "skip_version": "", "player": ""}


def test_ui_settings_roundtrip_and_bad_values(tmp_path):
    path = tmp_path / "config.json"
    config.save({"ui": {"theme": "light", "max_tasks": 5, "check_updates": False, "skip_version": "9.0", "player": "C:/p/mpv.exe"}}, path)
    assert config.load(path)["ui"] == {"theme": "light", "max_tasks": 5, "check_updates": False, "skip_version": "9.0", "player": "C:/p/mpv.exe"}
    path.write_text(json.dumps({"ui": {"theme": "pink", "max_tasks": 0, "check_updates": "yes"}}), encoding="utf-8")
    assert config.load(path)["ui"] == config.default_ui()
    assert set(theme.DARK) == set(theme.LIGHT)


# ---------------- 視窗 ----------------
@pytest.fixture
def app(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui import app as app_mod
    try:
        window = app_mod.App(settings_path=tmp_path / "config.json")
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    window.withdraw()
    window.queue.start_runner = FakeRunner
    window.vars["output"].set(str(tmp_path / "out"))
    yield window
    monkeypatch.undo()          # 先還原測試換掉的方法，dispose 之後就無法還原
    from .test_gui import dispose
    dispose(window)


def test_theme_switch_is_saved_and_keeps_running_tasks(app, tmp_path):
    task = app.add_download("http://h/a.m3u8")
    runner = task.runner
    app.theme_var.set("light")
    app._change_theme()
    assert app.queue.tasks == [task] and task.runner is runner and not runner.calls
    assert app.list.rows[0].name == "h/a.m3u8" and app["bg"] == theme.LIGHT["bg"]
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["ui"]["theme"] == "light"


def test_close_asks_while_tasks_are_active(app, monkeypatch):
    from streamdl_gui import app as app_mod
    task = app.add_download("http://h/a.m3u8")
    asked = []
    monkeypatch.setattr(app, "_message", lambda *a, **k: asked.append(a[1]) and False)
    app._on_close()
    assert asked and app.winfo_exists() and task.running and not task.runner.calls


def test_each_download_gets_its_own_options(app):
    seen = []

    def start(task):
        seen.append({**app.form_options(), **task.overrides})
        return FakeRunner(task)

    app.queue.start_runner = start
    app.add_download("http://h/a.m3u8", title="甲", quality="2")
    app.add_download("http://h/b.m3u8")
    assert [(o["title"], o["quality"]) for o in seen] == [("甲", 2), ("media", 0)]
