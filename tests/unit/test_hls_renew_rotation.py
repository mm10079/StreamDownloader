"""端對端：路徑中的簽章 token 過期後換新網址（zaiko / CloudFront），以及回溯遇到金鑰輪替"""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from Crypto.Cipher import AES

from streamdl.core.models import MediaJob, StreamKind, StreamSpec
from streamdl.core.options import Options
from streamdl.core.pipeline import Pipeline
from streamdl.extractor.adapters.zaiko.urls import renewed_url
from streamdl.protocol.hls.decrypt import resolve_iv

OLD_KEY, KEY = bytes(range(16)), bytes(range(16, 32))
FIRST_EXISTING, ROTATED_AT, FIRST_LISTED, LAST = 100, 105, 110, 119   # 100~104 使用已輪替的舊金鑰


def plain(n: int) -> bytes:
    """像 MPEG-TS 的內容（每 188 bytes 一個 0x47 同步位元組）"""
    packet = b"\x47" + f"{n:05d}".encode() * 37 + b"\x00\x00"
    return packet[:188] * 6


def encrypted(n: int) -> bytes:
    data = plain(n)
    pad = 16 - len(data) % 16
    key = OLD_KEY if n < ROTATED_AT else KEY
    return AES.new(key, AES.MODE_CBC, bytes.fromhex(resolve_iv(None, n))).encrypt(data + bytes([pad]) * pad)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parts = self.path.split("?")[0].split("/")       # /{token}/out/...
        body = None
        if len(parts) > 2 and parts[1] == "fresh":       # 舊 token（stale）已過期 → 403
            path = "/" + "/".join(parts[2:])
            if path == "/out/index.m3u8":
                lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:2", f"#EXT-X-MEDIA-SEQUENCE:{FIRST_LISTED}",
                         '#EXT-X-KEY:METHOD=AES-128,URI="/keys/k1"']
                for n in range(FIRST_LISTED, LAST + 1):
                    lines += ["#EXTINF:2.0,", f"index_3_{n}.ts?m=1"]
                lines.append("#EXT-X-ENDLIST")
                body = "\n".join(lines).encode()
            elif path.startswith("/out/index_3_"):
                n = int(path.split("_")[-1].split(".")[0])
                if FIRST_EXISTING <= n <= LAST:
                    body = encrypted(n)
        elif self.path == "/keys/k1":
            body = KEY
        if body is None:
            self.send_response(403 if len(parts) > 2 and parts[1] == "stale" else 404)
            self.end_headers()
            return
        rng = self.headers.get("Range")
        status = 200
        if rng:
            a, b = rng.split("=")[1].split("-")
            body, status = body[int(a): int(b) + 1], 206
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_renew_token_and_skip_rotated_backfill(server, tmp_path):
    renewed = []

    async def main():
        opts = Options(output=tmp_path, merge=False, decrypt=True, backfill=True, concurrency=4, retries=1,
                       live_idle_limit=1)
        pipe = Pipeline(opts)
        session = pipe.sessions.create(headers={"User-Agent": "test"})

        async def renewer(old):     # 模擬從瀏覽器取得播放器換發的網址
            renewed.append(old)
            return renewed_url(old, [f"{server}/fresh/out/index.m3u8"])

        session.set_url_renewer(renewer)
        job = MediaJob(streams=[StreamSpec(kind=StreamKind.HLS, url=f"{server}/stale/out/index.m3u8",
                                           title="demo", session_id=session.id)])
        try:
            return (await pipe.execute(job)).ok
        finally:
            await pipe.fetcher.aclose()
            await pipe.sessions.aclose()

    assert asyncio.run(main()) is True
    assert renewed == [f"{server}/stale/out/index.m3u8"]

    dec = tmp_path / "backup" / "demo" / "decrypted"
    for n in range(ROTATED_AT, LAST + 1):          # 仍能以目前金鑰解密的回溯片段 + 清單中的片段
        assert (dec / f"{n:010d}.ts").read_bytes() == plain(n), n
    for n in range(FIRST_EXISTING, ROTATED_AT):    # 舊金鑰的片段不回溯
        assert not (dec / f"{n:010d}.ts").exists(), n


def test_renewed_url_matching():
    old = "https://cdn.example/TOKEN1.abc/out/v1/4c88/index.m3u8"
    assert renewed_url(old, ["https://cdn.example/TOKEN2.def/out/v1/4c88/index.m3u8"]) == \
        "https://cdn.example/TOKEN2.def/out/v1/4c88/index.m3u8"
    # 只看到同資料夾的其他畫質：沿用舊檔名
    assert renewed_url("https://cdn.example/T1/out/v1/4c88/index_4.m3u8",
                       ["https://cdn.example/T2/out/v1/4c88/index_3.m3u8"]) == \
        "https://cdn.example/T2/out/v1/4c88/index_4.m3u8"
    assert renewed_url(old, [old, "https://cdn.example/T2/out/v1/other/index.m3u8"]) is None


def test_profile_in_use_unlocked(tmp_path):
    from streamdl.driver.browser.profile import profile_in_use
    assert profile_in_use(str(tmp_path)) is False
    (tmp_path / "lockfile").write_bytes(b"")       # Chrome 已結束後殘留的鎖定檔
    assert profile_in_use(str(tmp_path)) is False
