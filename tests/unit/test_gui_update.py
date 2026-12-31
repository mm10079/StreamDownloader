"""程式更新：版本比較、只收本專案的下載、驗證失敗與替換失敗時保留原本的程式（不連網路）"""
import hashlib
import os

import httpx
import pytest

from streamdl_gui import update

NEW = b"MZ" + b"new version" * 100
URL = update.DOWNLOAD_PREFIX + "v9.0.0/StreamDownloaderGUI.exe"


def release(**kw):
    base = dict(version="9.0.0", notes="", page_url=update.PAGE_URL, asset_url=URL, size=len(NEW),
                sha256=hashlib.sha256(NEW).hexdigest())
    return update.Release(**{**base, **kw})


def client(body=NEW, status=200):
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, content=body)))


@pytest.fixture
def exe(tmp_path):
    path = tmp_path / "程式.exe"
    path.write_bytes(b"MZ old")
    return path


@pytest.mark.parametrize("latest,current,newer", [
    ("0.7.0", "0.6.0", True), ("v0.10.0", "0.9.9", True), ("1.0", "0.9.0", True),
    ("0.6.0", "0.6.0", False), ("0.5.9", "0.6.0", False), ("0.7.0-rc1", "0.6.0", False), ("", "0.6.0", False),
])
def test_version_compare(latest, current, newer):
    assert update.is_newer(latest, current) is newer


def api(assets, tag="v9.0.0"):
    def handler(request):
        assert str(request.url) == update.API_URL
        return httpx.Response(200, json={"tag_name": tag, "body": "說明", "assets": assets})
    return httpx.Client(transport=httpx.MockTransport(handler))


def asset(url=URL, digest="sha256:" + "a" * 64, name=update.ASSET_NAME):
    return {"name": name, "browser_download_url": url, "size": 5, "digest": digest}


def test_fetch_latest_picks_the_gui_exe_of_this_repo():
    found = update.fetch_latest(client=api([asset(name="StreamDownloader.exe"), asset()]))
    assert found.version == "9.0.0" and found.notes == "說明" and found.verifiable
    for bad in (asset(url="https://evil.example/StreamDownloaderGUI.exe"), asset(digest="")):
        assert not update.fetch_latest(client=api([bad])).verifiable
    with pytest.raises(update.UpdateError):
        update.fetch_latest(client=api([], tag="nightly"))


def test_download_verifies_then_keeps_new_file(exe):
    seen = []
    new = update.download(release(), exe, lambda d, t: seen.append(d / t), client=client())
    assert new.read_bytes() == NEW and seen[-1] == 1 and exe.read_bytes() == b"MZ old"


@pytest.mark.parametrize("info,body,status", [
    ({}, NEW[:-5], 200),                                            # 不完整
    ({}, NEW + b"x", 200),                                          # 過大
    ({"sha256": "0" * 64}, NEW, 200),                               # 雜湊不符
    ({"size": 4, "sha256": hashlib.sha256(b"oops").hexdigest()}, b"oops", 200),   # 不是執行檔
    ({}, NEW, 404),
    ({"sha256": ""}, NEW, 200),                                     # 沒有可驗證的雜湊
    ({"asset_url": "https://evil.example/a.exe"}, NEW, 200),
])
def test_failed_download_leaves_program_untouched(exe, info, body, status):
    with pytest.raises(update.UpdateError):
        update.download(release(**info), exe, client=client(body, status))
    assert exe.read_bytes() == b"MZ old" and [p.name for p in exe.parent.iterdir()] == [exe.name]


def test_apply_swaps_and_launches_then_cleanup(exe):
    update.download(release(), exe, client=client())
    launched = []
    update.apply(release(), exe, launch=lambda args, **kw: launched.append((args, kw["env"])))
    assert exe.read_bytes() == NEW and launched[0][0] == [str(exe)]
    assert launched[0][1]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    update.cleanup(exe)
    assert [p.name for p in exe.parent.iterdir()] == [exe.name]


def test_apply_restores_old_program_when_launch_fails(exe):
    update.download(release(), exe, client=client())

    def fail(*args, **kwargs):
        raise OSError("blocked")

    with pytest.raises(update.UpdateError, match="已還原"):
        update.apply(release(), exe, launch=fail)
    assert exe.read_bytes() == b"MZ old"


def test_apply_restores_when_second_rename_fails(exe, monkeypatch):
    update.download(release(), exe, client=client())
    real = os.replace

    def replace(src, dst):
        if str(src).endswith(".new"):
            raise OSError("locked")
        real(src, dst)

    monkeypatch.setattr(update.os, "replace", replace)
    with pytest.raises(update.UpdateError):
        update.apply(release(), exe, launch=lambda *a, **k: None)
    assert exe.read_bytes() == b"MZ old"


def test_apply_rechecks_the_downloaded_file(exe):
    update.download(release(), exe, client=client()).write_bytes(b"MZ tampered")
    with pytest.raises(update.UpdateError):
        update.apply(release(), exe, launch=lambda *a, **k: None)
    assert exe.read_bytes() == b"MZ old"


def test_update_waits_until_all_tasks_end(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui import app as app_mod
    from .test_gui import dispose
    from .test_gui_queue import FakeRunner
    try:
        app = app_mod.App(settings_path=tmp_path / "config.json")
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    app.withdraw()
    applied = []
    monkeypatch.setattr(app_mod.update, "apply", lambda *a, **k: applied.append(a))
    monkeypatch.setattr(app_mod.update, "running_exe", lambda: tmp_path / "x.exe")
    monkeypatch.setattr(app, "destroy", lambda: None)
    app.queue.start_runner = FakeRunner
    app.vars["output"].set(str(tmp_path / "out"))
    task = app.add_download("http://h/a.m3u8")
    app.release, app.update_state = release(), "ready"
    app._apply_update_when_idle()
    assert not applied and task.running
    task.events.put(("done", type("R", (), {"ok": True, "output_dir": None, "files": []})()))
    app.queue.poll(app._on_task_item)
    app._apply_update_when_idle()
    assert len(applied) == 1
    monkeypatch.undo()
    dispose(app)
