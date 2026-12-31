"""TwitCasting 適配器（離線：回應格式取自實際 API，網址與編號為假資料）"""
import asyncio
import json

import pytest

from streamdl.core.models import MediaJob
from streamdl.core.models import StreamKind, StreamSpec
from streamdl.core.options import Options
from streamdl.core.store import SegmentStore
from streamdl.extractor import find_extractor
from streamdl.extractor._extractor import ExtractContext
from streamdl.extractor.adapters import twitcasting as tc
from streamdl.protocol import StreamContext
from streamdl.protocol.hls import parser as hls
from streamdl.protocol.hls.protocol import HlsProtocol
from streamdl.session import SessionManager

BASE = "https://1-2-3-4.twitcasting.tv/tc.livehls/v1/streams/100/hls"
MASTER = f"""#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1600000,RESOLUTION=1280x720
/tc.livehls/v1/streams/100/hls/1007.96/media.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=1920x1080
/tc.livehls/v1/streams/100/hls/1008.96/media.m3u8
"""


def api(live=True, **streams):
    data = {"movie": {"id": 100, "live": live}, "hls": {"source": True}}
    if streams:
        data["tc-hls"] = {"streams": {k: f"{BASE}/{v}/media.m3u8" for k, v in streams.items()}}
    return data


@pytest.mark.parametrize("url,creator", [
    ("https://twitcasting.tv/hololo25_", "hololo25_"),
    ("https://twitcasting.tv/hololo25_/?x=1", "hololo25_"),
    ("https://twitcasting.tv/c:some_name", "c:some_name"),
    ("https://twitcasting.tv/c%3Asome_name", "c:some_name"),
])
def test_live_urls(url, creator):
    assert find_extractor(url).config.name == "twitcasting"
    assert tc.parse_creator(url) == creator


@pytest.fixture
def default_download(monkeypatch):
    """記錄交給預設下載方式（瀏覽器監控）的網址"""
    calls = []

    async def fake(self, url, ctx):
        calls.append((url, set(ctx.declined)))
        return MediaJob(title="default")

    monkeypatch.setattr(tc.BrowserWatchExtractor, "extract", fake)
    return calls


@pytest.mark.parametrize("url", ["https://twitcasting.tv/someone/movie/123", "https://twitcasting.tv/movie/123",
                                 "https://twitcasting.tv/someone/archive"])
def test_archive_urls_use_default_download(url, tmp_path, default_download):
    extractor = find_extractor(url)
    assert extractor.config.name == "twitcasting"
    ctx = ExtractContext(options=Options(output=tmp_path), sessions=SessionManager())
    assert asyncio.run(extractor.extract(url, ctx)).title == "default"
    assert default_download == [(url, {"twitcasting"})]


@pytest.mark.parametrize("url", ["https://twitcasting.tv/", "https://twitcasting.tv/indexcaslogin.php?redir=%2F",
                                 "https://nottwitcasting.tv/someone", f"{BASE}/1/media.m3u8"])
def test_other_urls_are_not_matched(url):
    assert find_extractor(url).config.name != "twitcasting"


def test_parse_live():
    info = tc.parse_stream_info(api(low="132.68"))
    assert info == (True, "100", f"{BASE}/132.68/media.m3u8")


def test_parse_offline_ignores_stale_streams():
    assert tc.parse_stream_info(api(live=False, high="672.96")) == (False, "100", "")


@pytest.mark.parametrize("data", [api(), {"movie": {"id": 100, "live": True}, "tc-hls": {"streams": {}}}])
def test_parse_live_without_tc_hls(data):
    with pytest.raises(tc.Unsupported, match="tc-hls"):
        tc.parse_stream_info(data)


def test_parse_unknown_channel():
    with pytest.raises(tc.Unsupported):
        tc.parse_stream_info({})


def test_best_stream():
    assert tc.best_stream({"low": "l", "high": "h", "medium": "m"}) == "h"
    assert tc.best_stream({"low": "l", "medium": "m"}) == "m"
    assert tc.best_stream({"other": "o", "low": "l"}) == "l"
    assert tc.best_stream({"other": "o"}) == "o"
    assert tc.best_stream({}) is None


def test_master_url_and_title():
    assert tc.master_url(f"{BASE}/132.68/media.m3u8") == f"{BASE}/master.m3u8"
    assert tc.master_url("https://example.com/index.m3u8") is None
    assert tc.page_title('<meta property="og:title" content="A &amp; B"/>') == "A & B"
    assert hls.pixels("1920x1080") > hls.pixels("1280x720") > hls.pixels("") == 0


def run_extract(monkeypatch, tmp_path, responses, **options):
    """responses：依序比對網址開頭的 (前綴, [(內容, 狀態碼)…])"""
    async def fake(session, url, retries=3):
        for prefix, queue in responses:
            if url.startswith(prefix):
                return queue.pop(0) if len(queue) > 1 else queue[0]
        return None, 404

    monkeypatch.setattr(tc, "request_text", fake)
    monkeypatch.setattr(tc, "WAIT_INTERVAL", 0.01)
    ctx = ExtractContext(options=Options(output=tmp_path, **options), sessions=SessionManager())
    extractor = tc.TwitCastingExtractor()
    return asyncio.run(extractor.extract("https://twitcasting.tv/someone", ctx))


def test_extract_prefers_master(monkeypatch, tmp_path):
    job = run_extract(monkeypatch, tmp_path, [
        (tc.SITE + "/streamserver.php", [(json.dumps(api(live=False)), 200), (json.dumps(api(high="1008.96")), 200)]),
        (f"{BASE}/master.m3u8", [(MASTER, 200)]),
        (tc.SITE + "/someone", [('<meta property="og:title" content="歌枠"/>', 200)]),
    ], account="", password="")
    stream = job.streams[0]
    assert stream.url == f"{BASE}/master.m3u8" and stream.extras == {"rank_by_resolution": True, "skip_init": tc.PLACEHOLDER_INIT}
    assert stream.title == "歌枠 (100)" and not stream.backfill
    assert job.output_dir == tmp_path / "TwitCasting - someone"


def test_extract_falls_back_to_api_stream(monkeypatch, tmp_path):
    job = run_extract(monkeypatch, tmp_path, [
        (tc.SITE + "/streamserver.php", [(json.dumps(api(medium="369.96", low="264.64")), 200)]),
        (f"{BASE}/369.96/", [("#EXTM3U\n", 200)]),
    ], account="", password="")
    assert job.streams[0].url == f"{BASE}/369.96/media.m3u8" and job.streams[0].extras == {"skip_init": tc.PLACEHOLDER_INIT}
    assert job.title == "someone"


@pytest.mark.parametrize("responses", [
    [(tc.SITE + "/streamserver.php", [(json.dumps(api()), 200)])],                  # 缺少 tc-hls
    [(tc.SITE + "/streamserver.php", [(json.dumps({}), 200)])],
    [(tc.SITE + "/streamserver.php", [(None, 500)])],
    [(tc.SITE + "/streamserver.php", [(json.dumps(api(low="132.68")), 200)]), (f"{BASE}/", [(None, 403)])],
])
def test_extract_without_usable_hls_uses_default_download(responses, monkeypatch, tmp_path, default_download):
    job = run_extract(monkeypatch, tmp_path, responses, account="", password="")
    assert job.title == "default"
    assert default_download == [("https://twitcasting.tv/someone", {"twitcasting"})]


def test_extract_offline_without_wait(monkeypatch, tmp_path):
    with pytest.raises(tc.TwitCastingError, match="沒有直播"):
        run_extract(monkeypatch, tmp_path,
                    [(tc.SITE + "/streamserver.php", [(json.dumps(api(live=False)), 200)])],
                    wait=False, account="", password="")


class FakeBrowser:
    current_url = "https://twitcasting.tv/someone/movie/123"

    def goto(self, url):
        pass

    def drain_media_requests(self):
        return []


def test_default_download_does_not_hand_back(tmp_path, monkeypatch):
    """退回瀏覽器監控後，停在 TwitCasting 頁面不可再交回本適配器（否則無限循環）"""
    ctx = ExtractContext(options=Options(output=tmp_path, account="", password=""), sessions=SessionManager())

    async def new_browser(headless=None, profile=False):
        asyncio.get_running_loop().call_later(0.05, ctx.stop.set)
        return FakeBrowser()

    monkeypatch.setattr(ctx, "new_browser", new_browser)
    job = asyncio.run(tc.TwitCastingExtractor().extract(FakeBrowser.current_url, ctx))
    assert not job.streams and ctx.declined == {"twitcasting"}


def test_placeholder_segments_are_skipped(tmp_path):
    text = ('#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-MAP:URI="/h/132.68/init.-1.mp4"\n#EXTINF:2,\n/h/132.68/media.0.mp4\n'
            '#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="/h/132.68/init.2.mp4"\n#EXTINF:5,\n/h/132.68/media.1.mp4\n')
    stream = StreamSpec(kind=StreamKind.HLS, url=f"{BASE}/1/media.m3u8", session_id="s",
                        extras={"skip_init": tc.PLACEHOLDER_INIT})
    ctx = StreamContext(stream=stream, options=Options(output=tmp_path), sessions=SessionManager(),
                        fetcher=None, output_dir=tmp_path, stop=asyncio.Event())
    protocol = HlsProtocol(ctx)
    protocol.store = SegmentStore.load(tmp_path / "store.json")
    playlist = hls.parse_media(text, stream.url)
    assert protocol._ingest(playlist) == 2          # 佔位片段也算播放清單有前進
    assert [s.media_sequence for s in protocol.store.ordered()] == [1]
    assert protocol._ingest(playlist) == 0
