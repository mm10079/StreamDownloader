"""多個下載同時進行：事件欄位、同名輸出保護、瀏覽器啟動互斥、記錄檔名稱"""
import asyncio
import functools
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from streamdl.api import adownload
from streamdl.core import claims
from streamdl.core.options import Options
from streamdl.extractor._extractor import ExtractContext
from streamdl.session import SessionManager
from streamdl.utils import log, runlog
from streamdl.utils.console import CURRENT_PUSHER
from streamdl.utils.reporters import HookPusher


def test_progress_events_carry_stage_and_state_events():
    events = []

    async def scenario():
        token = CURRENT_PUSHER.set(HookPusher(events.append))
        try:
            await log.state("waiting")
            live = await log.Progress.create("直播", total=3, stage="live")
            merge = await log.Progress.create("合併", total=10, stage="merge")
            await live.update(completed=1)
            await merge.done("合併完成")
        finally:
            CURRENT_PUSHER.reset(token)

    asyncio.run(scenario())
    assert events[0] == {"type": "state", "state": "waiting"}
    progress = [(e["status"], e["stage"]) for e in events if e["type"] == "progress"]
    assert progress == [("started", "live"), ("started", "merge"), ("running", "live"), ("finished", "merge")]


class SlowHandler(SimpleHTTPRequestHandler):
    delay = 0.3

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.endswith(".ts"):
            time.sleep(self.delay)
        super().do_GET()


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "srv"
    root.mkdir()
    for name in ("a", "b"):
        lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1", "#EXT-X-MEDIA-SEQUENCE:0"]
        for i in range(3):
            (root / f"{name}{i}.ts").write_bytes(name.encode() * 188)
            lines += ["#EXTINF:1,", f"{name}{i}.ts"]
        (root / f"{name}.m3u8").write_text("\n".join([*lines, "#EXT-X-ENDLIST", ""]))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SlowHandler, directory=str(root)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _in_threads(*calls):
    """每個下載各自一個執行緒與事件迴圈，與 GUI 相同"""
    results = [None] * len(calls)

    def run(i, url, kwargs):
        results[i] = asyncio.run(adownload(url, **kwargs))

    threads = [threading.Thread(target=run, args=(i, *c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
        time.sleep(0.1)
    for t in threads:
        t.join(timeout=30)
    return results


def test_same_output_name_is_not_written_by_two_downloads(server, tmp_path):
    out = tmp_path / "out"
    options = dict(output=out, merge=False, retries=1, title="同名")
    first, second = _in_threads((f"{server}/a.m3u8", options), (f"{server}/b.m3u8", options))
    assert first.ok
    assert not second.ok and "同名的輸出" in second.streams[0].error
    fragments = sorted((out / "backup" / "同名" / "fragments").glob("*.ts"))
    assert [f.read_bytes()[:1] for f in fragments] == [b"a"] * 3
    # 第一個結束後即釋放
    again = asyncio.run(adownload(f"{server}/a.m3u8", **options))
    assert again.ok


def test_different_names_run_together_and_report_stages(server, tmp_path):
    events = []
    base = dict(output=tmp_path / "out", merge=False, retries=1)
    first, second = _in_threads((f"{server}/a.m3u8", {**base, "title": "甲", "progress_hook": events.append}),
                                (f"{server}/b.m3u8", {**base, "title": "乙"}))
    assert first.ok and second.ok
    assert {e["state"] for e in events if e["type"] == "state"} >= {"job", "downloading"}
    assert {e["stage"] for e in events if e["type"] == "progress"} == {"download"}


def test_claims_are_reentrant_per_owner(tmp_path):
    a, b = object(), object()
    try:
        assert claims.claim(tmp_path / "x", a) and claims.claim(tmp_path / "x", a)
        assert not claims.claim(tmp_path / "x", b)
        claims.release(a)
        assert claims.claim(tmp_path / "x", b)
    finally:
        claims.release(a)
        claims.release(b)


def test_browsers_of_parallel_downloads_do_not_share_profile(tmp_path, monkeypatch):
    """兩個下載同時要固定設定檔：第一個使用本體，第二個看到占用後改用副本"""
    pytest.importorskip("undetected_chromedriver")
    profile = tmp_path / "profile"
    profile.mkdir()
    used = []

    class FakeBrowser:
        def __init__(self):
            self.options = self.user_data_dir = None
            self.temp_profile = False

        def start(self, headless=False):
            time.sleep(0.3)
            used.append(self.user_data_dir)
            (profile / "started").touch()

        def close(self):
            pass

    monkeypatch.setattr("streamdl.driver.get_browser_class", lambda _kind: FakeBrowser)
    monkeypatch.setattr("streamdl.driver.browser.profile.profile_in_use", lambda _p: (profile / "started").exists())

    async def open_browser():
        ctx = ExtractContext(options=Options(chrome_profile=str(profile)), sessions=SessionManager())
        await ctx.new_browser(profile=True)

    threads = [threading.Thread(target=lambda: asyncio.run(open_browser())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert len(used) == 2 and used[0] == str(profile.resolve()) and used[1] != used[0]


def test_logs_opened_in_the_same_instant_get_separate_files(tmp_path, monkeypatch):
    from datetime import datetime

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, 12, 0, 0)

    monkeypatch.setattr(runlog, "datetime", Frozen)
    options = Options(log_dir=str(tmp_path))
    first, second = runlog.open_run(options), runlog.open_run(options)
    try:
        assert first.path != second.path
    finally:
        first.close()
        second.close()


def test_parallel_first_use_loads_extractors_completely():
    """冷啟動時兩個下載同時比對網址：不可有人拿到載入一半的清單（直接網址會被誤判為瀏覽器監控）"""
    import subprocess
    import sys
    code = ("import threading\n"
            "from streamdl.extractor import find_extractor\n"
            "names = []\n"
            "def run(): names.append(type(find_extractor('http://h/a.m3u8')).__name__)\n"
            "ts = [threading.Thread(target=run) for _ in range(8)]\n"
            "[t.start() for t in ts]; [t.join() for t in ts]\n"
            "assert names == ['DirectExtractor'] * 8, names\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
