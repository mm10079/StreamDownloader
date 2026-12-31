"""預覽播放：播放清單、本機服務、播放器尋找，以及和下載、移動、刪除、更新的配合"""
import asyncio
import json
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from streamdl.postprocess.cleanup import remove_backup
from streamdl_gui import files, preview, tasks

from .test_gui_queue import app, result  # noqa: F401（app 為 fixture）
from .test_gui_tasks_menu import answer, pump


def seg(key, status="done", **change):
    return {"key": key, "status": status, "file": f"{key:010d}.ts", "init": "", "duration": 2.0,
            "discontinuity": False, "method": "", "key_file": "", "iv": "", **change}


def segments_event(folder, items, title="live", track="main"):
    return {"type": "state", "state": "segments", "title": title, "track": track, "folder": str(folder),
            "target": 2.0, "items": items}


def make_streams(folder, items, **kw):
    streams = {}
    preview.record(streams, {"type": "state", "state": "stream", "title": "live", "kind": "hls"})
    preview.record(streams, segments_event(folder, items, **kw))
    return streams


def names(text):
    return [l for l in text.splitlines() if l and not l.startswith("#")]


# ---------------- 播放清單 ----------------
def test_playlist_only_appends_and_skips_failed_segments():
    track = preview.Track("x", 2.0, {k: seg(k) for k in (1, 2)})
    track.segments.update({3: seg(3, "pending"), 4: seg(4)})
    playlist = preview.Playlist(track, "v")
    first = playlist.text(False)
    assert len(names(first)) == 2 and "ENDLIST" not in first       # 第 3 段還在下載：第 4 段先不列

    track.segments[3] = seg(3, "failed")
    second = playlist.text(False)
    assert len(names(second)) == 3 and second.startswith(first)    # 缺口跳過，前面的內容不變

    track.segments[0] = seg(0)                  # 回溯補到較早的片段：本次播放不插入
    track.segments[3] = seg(3)
    track.segments[5] = seg(5, "pending")
    final = playlist.text(True)
    assert len(names(final)) == 3 and final.endswith("#EXT-X-ENDLIST\n") and final.startswith(second)
    assert playlist.text(False) == final        # 結束後不再變動


def test_playlist_keys_init_and_names():
    enc = {"method": "AES-128", "key_file": "key_abc.key", "init": "init_abc.mp4", "file": "secret title.jpg"}
    track = preview.Track("C:/長標題", 2.0, {1: seg(1, **enc, iv="0" * 32),
                                           2: seg(2, **{**enc, "file": "b.m4s"}, iv="1" * 32), 3: seg(3)})
    playlist = preview.Playlist(track, "v")
    text = playlist.text(True)
    assert 'METHOD=AES-128,URI="v000001.key",IV=0x' + "0" * 32 in text and "METHOD=NONE" in text
    assert text.count("EXT-X-MAP") == 1 and names(text)[0] == "v000002.m4s"
    assert "title" not in text and "長標題" not in text          # 網址名稱不含實際檔名與路徑
    assert playlist.files["v000001.key"].endswith("key_abc.key")


def test_record_replaces_stream_on_a_new_run():
    streams = make_streams("x", [seg(1)])
    preview.record(streams, {"type": "state", "state": "output", "title": "live", "path": "C:/o.mp4"})
    assert streams["live"].output == "C:/o.mp4"
    preview.record(streams, {"type": "state", "state": "stream", "title": "live", "kind": "hls"})
    assert streams["live"].output == "" and streams["live"].tracks == {}


# ---------------- 能不能預覽 ----------------
def test_availability_reasons(tmp_path):
    three = [seg(1), seg(2), seg(3)]
    assert preview.sources({}, True) == ([], "尚未開始下載")
    assert preview.sources(make_streams(tmp_path, three[:2]), True)[1] == "片段不足 3 段"
    assert preview.sources(make_streams(tmp_path, three), True)[0][0].merged is False
    assert preview.sources(make_streams(tmp_path, three[:1]), False)[0]          # 已停止的短影片
    assert preview.sources(make_streams(tmp_path / "gone", three), False)[1] == "片段檔案已不存在"
    sample = [seg(1, method="SAMPLE-AES")]
    assert "SAMPLE-AES" in preview.sources(make_streams(tmp_path, sample), False)[1]
    for kind, word in (("dash", "DASH"), ("file", "單一檔案")):
        streams = {"a": preview.Stream("a", kind)}
        assert word in preview.sources(streams, True)[1]
        output = tmp_path / f"{kind}.mp4"
        output.write_bytes(b"x")
        streams["a"].output = str(output)
        assert preview.sources(streams, False)[0][0].merged     # 有合併檔就直接播放
    # 音訊軌還不夠
    streams = make_streams(tmp_path, three)
    preview.record(streams, segments_event(tmp_path, three[:1], track="audio"))
    assert preview.sources(streams, True)[1] == "片段不足 3 段"


# ---------------- 本機服務 ----------------
def get(url, **headers):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(urllib.request.Request(url, headers=headers), timeout=5) as response:
        return response.status, response.read()


def status_of(url):
    try:
        return get(url)[0]
    except urllib.error.HTTPError as e:
        return e.code


def test_server_serves_only_listed_files_with_token(tmp_path, capsys):
    for k in (1, 2):
        (tmp_path / f"{k:010d}.ts").write_bytes(bytes([k]) * 10)
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    streams = make_streams(tmp_path, [seg(1), seg(2)])
    session = preview.Session(preview.sources(streams, False)[0][0], lambda: True)
    try:
        assert session.url.startswith("http://127.0.0.1:") and session.server.server_address[0] == "127.0.0.1"
        base = session.url.rsplit("/", 1)[0]
        text = get(session.url)[1].decode()
        assert get(f"{base}/{names(text)[1]}")[1] == b"\x02" * 10
        assert get(f"{base}/{names(text)[0]}", Range="bytes=2-4") == (206, b"\x01" * 3)
        for name in ("secret.txt", "0000000001.ts", "../secret.txt", "%2e%2e/secret.txt"):
            assert status_of(f"{base}/{name}") == 404
        assert status_of(session.url.replace(session.server.token, "wrong")) == 404
        port = session.server.server_address[1]
    finally:
        session.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    output = capsys.readouterr()
    assert not output.out and not output.err        # 不記錄任何要求（網址有 token）


def test_separate_audio_uses_a_master_playlist(tmp_path):
    streams = make_streams(tmp_path, [seg(1)])
    preview.record(streams, segments_event(tmp_path, [seg(1)], track="audio"))
    content = preview.Content(preview.sources(streams, False)[0][0], lambda: True)
    assert 'URI="audio.m3u8"' in content.playlist("index.m3u8")
    assert names(content.playlist("video.m3u8")) == ["v000000.ts"]
    assert names(content.playlist("audio.m3u8")) == ["a000000.ts"]


# ---------------- 播放器 ----------------
def test_find_player_prefers_setting_then_mpv(tmp_path, monkeypatch):
    mpv, vlc = tmp_path / "mpv.exe", tmp_path / "vlc.exe"
    mpv.write_bytes(b"x")
    vlc.write_bytes(b"x")
    monkeypatch.setattr(preview, "_candidates", lambda kind: [str(mpv if kind == "mpv" else vlc)])
    assert preview.find_player() == (mpv, "mpv")
    assert preview.find_player(f'"{vlc}"') == (vlc, "vlc")
    mpv.unlink()
    assert preview.find_player() == (vlc, "vlc")
    vlc.unlink()
    with pytest.raises(preview.PreviewError, match="mpv.io"):
        preview.find_player()
    with pytest.raises(preview.PreviewError, match="不存在"):
        preview.find_player(str(vlc))
    (tmp_path / "other.exe").write_bytes(b"x")
    with pytest.raises(preview.PreviewError, match="只支援"):
        preview.find_player(str(tmp_path / "other.exe"))


def test_player_arguments():
    live = preview.command(Path("mpv.exe"), "mpv", "http://u", "t", True)
    assert "--demuxer-lavf-o=live_start_index=0" in live and live[-1] == "http://u"
    assert "--demuxer-lavf-o=live_start_index=0" not in preview.command(Path("mpv.exe"), "mpv", "http://u", "t", False)
    assert "--no-qt-recentplay" in preview.command(Path("vlc.exe"), "vlc", "http://u", "t", True)


# ---------------- 介面 ----------------
FAKE = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def fake_player(monkeypatch):
    monkeypatch.setattr(preview, "find_player", lambda chosen="": (Path("mpv.exe"), "mpv"))
    monkeypatch.setattr(preview, "command", lambda *a: list(FAKE))
    monkeypatch.setattr(preview, "launch", lambda args: __import__("subprocess").Popen(args))


def with_segments(app, tmp_path, count=3):
    task = app.add_download("http://h/a.m3u8")
    out = task.base = Path(task.overrides["output"])
    folder = out / "backup" / "media" / "fragments"
    folder.mkdir(parents=True)
    for k in range(1, count + 1):
        (folder / f"{k:010d}.ts").write_bytes(b"x")
    task.events.put(("event", {"type": "state", "state": "files", "used": [str(folder.parent)],
                               "created": [str(folder.parent)], "dirs": []}))
    task.events.put(("event", segments_event(folder, [seg(k) for k in range(1, count + 1)])))
    assert pump(app, lambda: bool(task.streams))
    return task, folder


def test_menu_shows_why_preview_is_unavailable(app, tmp_path):
    task, _ = with_segments(app, tmp_path, count=2)
    app._open_menu(task.id, 10, 10)
    assert app.menu.items[1][:2] == ("預覽播放（片段不足 3 段）", False)
    app.menu.destroy()


@pytest.mark.parametrize("action", ["delete", "move", "forget", "player-closed", "close-app"])
def test_preview_stops_with_the_task(app, tmp_path, monkeypatch, fake_player, action):
    task, folder = with_segments(app, tmp_path)
    app.preview_task(task)
    session = app.previews[task.id]
    process, port = session.process, session.server.server_address[1]
    seen = []
    monkeypatch.setattr(files, "recycle", lambda paths: seen.append(process.poll()))
    real_move = files.move
    monkeypatch.setattr(files, "move", lambda pairs: (seen.append(process.poll()), real_move(pairs)))
    if action == "delete":
        answer(app, monkeypatch, "files")
        app.delete_task(task)
        assert pump(app, lambda: bool(seen))
    elif action == "move":
        monkeypatch.setattr(type(task), "writing", property(lambda self: False))
        app._do_move(task, tmp_path / "new")
        assert pump(app, lambda: bool(seen) and not task.busy_files)
        assert task.streams["live"].tracks["main"].folder.startswith(str(tmp_path / "new"))
    elif action == "forget":
        app.queue.tasks.remove(task)
    elif action == "player-closed":
        process.kill()
    else:                   # 只驗證本程式的收尾；視窗本身留給 fixture 銷毀
        import tkinter
        with monkeypatch.context() as m:
            m.setattr(tkinter.Tk, "destroy", lambda self: None)
            app.destroy()
    if action != "close-app":
        assert pump(app, lambda: task.id not in app.previews)
    assert process.wait(5) is not None and all(code is not None for code in seen)     # 動檔案前播放器已結束
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()


def test_update_waits_for_the_preview_to_close(app, tmp_path, monkeypatch, fake_player):
    from streamdl_gui import update
    task, _ = with_segments(app, tmp_path)
    app.queue.tasks[0].state = tasks.STOPPED
    monkeypatch.setattr(app.queue, "busy", lambda: False)
    applied = []
    monkeypatch.setattr(update, "apply", lambda *a: applied.append(a) or (_ for _ in ()).throw(update.UpdateError("x")))
    monkeypatch.setattr(app, "_notice", lambda *a, **k: None)
    app.preview_task(task)
    app.update_state = "ready"
    app._apply_update_when_idle()
    assert not applied
    app.stop_preview(task.id)
    app._apply_update_when_idle()
    assert applied


def test_preview_problems_are_reported_without_touching_the_task(app, tmp_path, monkeypatch):
    task, _ = with_segments(app, tmp_path)
    state = task.state

    def missing(chosen=""):
        raise preview.PreviewError(preview.PLAYER_HELP)

    monkeypatch.setattr(preview, "find_player", missing)
    asked = answer(app, monkeypatch, True)
    app.preview_task(task)
    assert "mpv.io" in asked[0][1] and app.previews == {} and task.state == state


# ---------------- 下載器回報 ----------------
def test_downloader_reports_segments_and_output(tmp_path):
    """實際下載本機 HLS：片段與金鑰檔都會回報（含續傳時已完成的），金鑰內容不在事件中"""
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    from streamdl import adownload

    origin, key = tmp_path / "origin", bytes(range(16))
    origin.mkdir()
    (origin / "k.key").write_bytes(key)
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:2", '#EXT-X-KEY:METHOD=AES-128,URI="k.key"']
    for n in range(3):
        (origin / f"{n}.ts").write_bytes(bytes(32))
        lines += ["#EXTINF:2.0,", f"{n}.ts"]
    (origin / "index.m3u8").write_text("\n".join([*lines, "#EXT-X-ENDLIST"]), encoding="utf-8")

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(origin)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/index.m3u8"
        for _ in range(2):          # 第二次是續傳：片段都已存在
            events = []
            asyncio.run(adownload(url, output=str(tmp_path / "out"), progress_hook=events.append, merge=False,
                                  log_file=False))
            streams = {}
            for event in events:
                if event["type"] == "state" and event["state"] in ("stream", "segments", "output"):
                    preview.record(streams, event)
            source = preview.sources(streams, False)[0][0]
            content = preview.Content(source, lambda: True)
            text = content.playlist("index.m3u8")
            assert len(names(text)) == 3 and "METHOD=AES-128" in text
            assert all(Path(content.path(n)).is_file() for n in names(text))
            assert key.hex() not in json.dumps([e for e in events if e['type'] == 'state'])
    finally:
        server.shutdown()
        server.server_close()


def test_stalled_player_does_not_block_removing_backup(tmp_path):
    """播放器緩衝滿而暫停讀取時，本機服務不可佔著片段檔（--no-keep-backup 要能整個刪除備份）"""
    backup = tmp_path / "backup" / "media"
    fragments = backup / "fragments"
    fragments.mkdir(parents=True)
    items = []
    for i in range(5):
        (fragments / f"{i}.ts").write_bytes(b"\x47" * (4 << 20))
        items.append({"key": str(i), "status": "done", "file": f"{i}.ts", "init": "", "duration": 2.0,
                      "discontinuity": False, "method": "", "key_file": "", "iv": ""})
    streams = {}
    preview.record(streams, {"state": "segments", "title": "media", "track": "main", "folder": str(fragments),
                             "target": 2, "items": items})
    session = preview.Session(preview.Source(streams["media"], False), lambda: True)
    stalled = []
    try:
        session.content.playlist("index.m3u8")
        port, token = session.server.server_address[1], session.server.token
        for name in ("v000000.ts", "v000001.ts"):
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.connect(("127.0.0.1", port))
            sock.sendall(f"GET /{token}/{name} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            stalled.append(sock)
        time.sleep(0.5)      # 服務端的送出緩衝已滿、停在寫入
        remove_backup(backup, False)
        assert not backup.exists()
    finally:
        for sock in stalled:
            sock.close()
        session.close()


def test_removed_backup_is_explained_once(app, tmp_path, monkeypatch, fake_player):
    task, folder = with_segments(app, tmp_path)
    notices = []
    monkeypatch.setattr(app, "_notice", lambda title, text, link=True: notices.append(text))
    app.preview_task(task)
    merged = tmp_path / "live.mp4"
    merged.write_bytes(b"v")
    task.events.put(("event", {"type": "state", "state": "output", "title": "live", "path": str(merged)}))
    shutil.rmtree(folder)
    assert pump(app, lambda: bool(notices))
    app._check_previews()
    assert len(notices) == 1 and "保留備份" in notices[0] and "合併檔" in notices[0]
    assert task.id in app.previews      # 不替使用者關閉播放器


def test_backup_removal_retries_a_file_in_use(tmp_path, monkeypatch):
    from streamdl.core import pipeline
    calls = []

    def busy_once(backup, keep):
        calls.append(backup)
        if len(calls) == 1:
            raise PermissionError("使用中")
        return False

    monkeypatch.setattr(pipeline, "remove_backup", busy_once)
    outcome = type("Outcome", (), {"output": tmp_path / "a.mp4", "backup": tmp_path})()
    fake = type("Fake", (), {"options": type("Opts", (), {"decrypt": False})()})()
    stream = type("Spec", (), {"title": "a"})()
    asyncio.run(pipeline.Pipeline._remove_backup(fake, stream, tmp_path, outcome))
    assert len(calls) == 2 and outcome.backup is None
