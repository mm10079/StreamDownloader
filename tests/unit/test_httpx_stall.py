"""httpx fetcher 的停滯偵測：很慢但沒有斷線的傳輸要中斷重試，正常但很久的傳輸不受影響"""
import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from streamdl.fetcher import httpx_fetcher
from streamdl.fetcher.base import FetchRequest
from streamdl.fetcher.httpx_fetcher import HttpxFetcher, StallGuard
from streamdl.session.session import SessionManager

TOTAL = 200_000


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(TOTAL))
        self.end_headers()
        if self.path == "/trickle":         # 每 0.05 秒送 10 bytes：讀取逾時永遠不會觸發
            try:
                for _ in range(TOTAL // 10):
                    self.wfile.write(b"x" * 10)
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
        else:                               # /steady：穩定但總時間超過好幾個時間窗
            for _ in range(20):
                self.wfile.write(b"y" * (TOTAL // 20))
                self.wfile.flush()
                time.sleep(0.1)


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def fetch(url, dest):
    async def main():
        sessions = SessionManager()
        session = sessions.create()
        fetcher = HttpxFetcher(sessions=sessions)
        try:
            return await fetcher.fetch(FetchRequest(url=url, dest=dest, session_id=session.id))
        finally:
            await sessions.aclose()
    return asyncio.run(main())


def test_trickling_transfer_is_aborted(server, tmp_path, monkeypatch):
    monkeypatch.setattr(httpx_fetcher, "STALL_WINDOW", 0.5)
    monkeypatch.setattr(httpx_fetcher, "STALL_MIN_BYTES", 10_000)
    started = time.monotonic()
    res = fetch(f"{server}/trickle", tmp_path / "a.ts")
    assert not res.ok and "傳輸停滯" in res.error
    assert time.monotonic() - started < 5
    assert not (tmp_path / "a.ts").exists() and not list(tmp_path.glob("*.part"))


def test_long_but_steady_transfer_is_not_aborted(server, tmp_path, monkeypatch):
    monkeypatch.setattr(httpx_fetcher, "STALL_WINDOW", 0.5)       # 整個傳輸約 2 秒 = 4 個時間窗
    monkeypatch.setattr(httpx_fetcher, "STALL_MIN_BYTES", 10_000)
    res = fetch(f"{server}/steady", tmp_path / "b.ts")
    assert res.ok and res.size == TOTAL
    assert (tmp_path / "b.ts").stat().st_size == TOTAL


def test_stall_guard_windows(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(httpx_fetcher.time, "monotonic", lambda: now[0])
    guard = StallGuard(window=10, min_bytes=100)
    assert not guard.stalled(50)
    now[0] = 10.0
    assert not guard.stalled(60)            # 本窗 110 bytes ≥ 100：開新窗
    now[0] = 15.0
    assert not guard.stalled(10)
    now[0] = 21.0
    assert guard.stalled(10) and guard.tripped      # 新窗只有 20 bytes
