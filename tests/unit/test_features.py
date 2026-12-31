"""畫質選擇、各網站帳號範圍、併發數、下載檔案清單、移動與回收"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from streamdl.cli import build_parser
from streamdl.core.models import StreamKind, StreamSpec
from streamdl.core.options import Options
from streamdl.core.pipeline import Pipeline
from streamdl.extractor import load_extractors
from streamdl.extractor._extractor import options_for
from streamdl.protocol.base import SelectionCancelled, StreamContext
from streamdl.protocol.quality import select_quality
from streamdl.utils import log
from streamdl.utils.redact import redact_options
from streamdl_gui import files, sites

VARIANTS = [("1920x1080", 6_000_000), ("1280x720", 3_000_000), ("640x360", 800_000)]


def context(tmp_path, **options) -> StreamContext:
    opts = Options(**options)
    stream = StreamSpec(kind=StreamKind.HLS, url="https://h/a.m3u8", title="t", session_id="s", quality=opts.quality)
    return StreamContext(stream=stream, options=opts, sessions=None, fetcher=None, output_dir=tmp_path)


def run_select(ctx, variants=VARIANTS, answer="never", interactive=True):
    asked = []

    async def handler(request):
        asked.append(request)
        assert answer != "never", "不應該詢問"
        return answer

    async def main():
        tokens = log.INTERACTIVE.set(interactive), log.ASK_HANDLER.set(handler)
        try:
            return await select_quality(ctx, variants)
        finally:
            log.INTERACTIVE.reset(tokens[0])
            log.ASK_HANDLER.reset(tokens[1])

    return asyncio.run(main()), asked


@pytest.mark.parametrize("options,expected", [
    ({}, 0), ({"quality": 1}, 1), ({"quality": 9}, 2),                  # 舊用法：只有序號
    ({"quality_mode": "highest", "quality": 2}, 0), ({"quality_mode": "lowest"}, 2),
])
def test_quality_modes(tmp_path, options, expected):
    assert run_select(context(tmp_path, **options))[0] == expected


def test_manual_quality_lists_resolution_and_bitrate_and_is_remembered(tmp_path):
    index, asked = run_select(context(tmp_path, quality_mode="ask"), answer="1")
    assert index == 1 and asked[0].kind == "choice"
    assert "1920x1080" in asked[0].choices[0] and "6,000 kbps" in asked[0].choices[0]
    assert run_select(context(tmp_path, quality_mode="ask"))[0] == 1        # 續傳：沿用，不再詢問


def test_manual_quality_asks_once_per_stream(tmp_path):
    ctx = context(tmp_path, quality_mode="ask")
    assert run_select(ctx, answer="2")[0] == 2
    assert run_select(ctx)[0] == 2          # 音訊軌或清單重新讀取


def test_manual_quality_skips_question_when_there_is_one_choice(tmp_path):
    assert run_select(context(tmp_path, quality_mode="ask"), variants=VARIANTS[:1])[0] == 0


def test_manual_quality_does_not_block_without_interaction(tmp_path):
    assert run_select(context(tmp_path, quality_mode="ask", quality=1), interactive=False)[0] == 1


def test_cancelling_quality_stops_the_download(tmp_path):
    with pytest.raises(SelectionCancelled):
        run_select(context(tmp_path, quality_mode="ask"), answer=None)


def test_cancelled_download_result_through_the_pipeline(tmp_path, monkeypatch):
    from streamdl.core import pipeline as module
    from streamdl.core.models import MediaJob

    class Cancelling:
        def __init__(self, ctx):
            pass

        async def run(self):
            raise SelectionCancelled

    monkeypatch.setattr(module, "protocol_for", lambda kind: Cancelling)
    job = MediaJob(streams=[StreamSpec(kind=StreamKind.HLS, url="https://h/a.m3u8", session_id="s")])

    async def main():
        pipe = Pipeline(Options(output=tmp_path))
        try:
            return await pipe.execute(job), pipe.stop.is_set()
        finally:
            await pipe.fetcher.aclose()

    result, stopped = asyncio.run(main())
    assert result.cancelled and not result.ok and stopped


def test_cli_keeps_numeric_quality_and_has_no_accounts_flag():
    args = build_parser().parse_args(["-q", "2", "u"])
    assert args.quality == 2 and args.quality_mode == "index"
    assert "--accounts" not in build_parser().format_help()


# ---------------- 帳號範圍 ----------------
ACCOUNTS = {"zaiko": {"account": "z", "password": "zz"}, "zan-live": {"account": "n", "password": "nn"}}


def extractor(name):
    return next(e for e in load_extractors() if e.config.name == name)


@pytest.mark.parametrize("name,url,expected", [
    ("zaiko", "https://abc.zaiko.io/e/x", "z"),
    ("zan-live", "https://www.zan-live.com/ja/live/detail/1", "n"),
    ("zaiko", "https://evil.example/?u=https://zaiko.io/e/x", ""),      # 網址只是「包含」網站網域
    ("zaiko", "https://notzaiko.io/e/x", ""),
    ("singular-live", "https://singular-live.thinkr.jp/ja/event/detail/1", ""),     # 沒有設定
    ("direct", "https://h/a.m3u8", ""),
    ("browser", "https://zaiko.io/", ""),
])
def test_each_site_only_gets_its_own_account(name, url, expected):
    options = Options(accounts=ACCOUNTS, account="shared", password="shared")
    scoped = options_for(options, extractor(name), url)
    assert scoped.account == expected and scoped.password == expected * 2


def test_without_account_list_the_cli_behaviour_is_unchanged():
    options = Options(account="me", password="pw")
    assert options_for(options, extractor("zaiko"), "https://zaiko.io/e/x") is options


def test_browser_watch_hands_over_only_the_visited_sites_account():
    from streamdl.extractor import ExtractContext
    from streamdl.extractor.adapters.browser_watch import BrowserWatchExtractor
    from streamdl.core.models import MediaJob
    seen = []

    class Fake:
        config = extractor("zaiko").config

        def match_site(self, url):
            return True

        async def extract(self, url, ctx):
            seen.append(ctx.options.account)
            return MediaJob()

        async def prepare_browser(self, url, browser, ctx):
            seen.append(ctx.options.account)

    async def main():
        ctx = ExtractContext(options=Options(accounts=ACCOUNTS), sessions=None)
        await BrowserWatchExtractor._handoff(Fake(), "https://zaiko.io/e/x", None, ctx)

    asyncio.run(main())
    assert seen == ["z"]


def test_account_list_is_masked_in_logs():
    text = str(redact_options(Options(accounts=ACCOUNTS).model_dump()))
    assert "zz" not in text and "nn" not in text and "zaiko" in text


def test_sites_come_from_loaded_adapters():
    loaded, errors = sites.load()
    by_name = {s.name: s for s in loaded}
    assert {"zaiko", "zan-live", "singular-live", "twitter-space", "direct", "browser"} <= set(by_name)
    assert [by_name[n].login for n in ("zaiko", "zan-live", "singular-live", "direct")] == [True, True, True, False]
    assert not by_name["zaiko"].plugin and by_name["direct"].url_types


# ---------------- 併發數 ----------------
def test_raising_concurrency_is_not_capped_by_per_host():
    from streamdl.fetcher.base import create_fetcher
    from streamdl.session import SessionManager
    options = Options(concurrency=16, per_host=16)
    fetcher = create_fetcher("httpx", SessionManager(), options)
    assert fetcher._host_sem("https://h/x")._value == 16 and fetcher._global._value == 16


# ---------------- ffmpeg 中斷 ----------------
def test_cancelling_merge_kills_ffmpeg(tmp_path):
    from streamdl.postprocess.ffmpeg import run_ffmpeg
    marker = tmp_path / "out"
    script = tmp_path / "fake.py"
    script.write_text("import time,sys\ntime.sleep(2)\nopen(sys.argv[-1], 'w').write('x')\n", encoding="utf-8")

    async def main():
        real = asyncio.create_subprocess_exec

        async def fake(exe, *args, **kwargs):
            return await real(sys.executable, str(script), str(marker), **kwargs)

        asyncio.create_subprocess_exec = fake
        try:
            task = asyncio.create_task(run_ffmpeg("ffmpeg", [], "t"))
            await asyncio.sleep(0.5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            asyncio.create_subprocess_exec = real
        await asyncio.sleep(2.5)

    asyncio.run(main())
    assert not marker.exists()


# ---------------- 移動與回收 ----------------
def make(path: Path, text="x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_move_keeps_relative_layout_and_only_listed_items(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    mine = make(src / "backup" / "t" / "store.json")
    output = make(src / "t.mp4")
    other = make(src / "other.mp4")
    files.move(files.plan_move([src / "backup" / "t", output, src / "missing"], src, dst))
    assert (dst / "backup" / "t" / "store.json").is_file() and (dst / "t.mp4").is_file()
    assert other.is_file() and not mine.exists() and not output.exists()


def test_move_never_overwrites(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    make(src / "t.mp4", "new"), make(src / "u.mp4"), make(dst / "u.mp4", "old")
    with pytest.raises(files.FileError):
        files.plan_move([src / "t.mp4", src / "u.mp4"], src, dst)
    assert (dst / "u.mp4").read_text(encoding="utf-8") == "old" and (src / "t.mp4").is_file()


@pytest.mark.parametrize("cross_device", [False, True])
def test_failed_move_keeps_the_originals(tmp_path, monkeypatch, cross_device):
    src, dst = tmp_path / "a", tmp_path / "b"
    first, second = make(src / "1.mp4"), make(src / "2.mp4")
    pairs = files.plan_move([first, second], src, dst)
    real_rename, real_copy = files.os.rename, files._copy

    def rename(old, new):
        if cross_device:
            raise OSError(files.errno.EXDEV, "cross device")
        if Path(old).name == second.name:
            raise PermissionError("使用中")
        real_rename(old, new)

    def copy(old, new):
        if old == second:
            new.write_text("half", encoding="utf-8")
            raise OSError("磁碟已滿")
        real_copy(old, new)

    monkeypatch.setattr(files.os, "rename", rename)
    monkeypatch.setattr(files, "_copy", copy)
    with pytest.raises(files.FileError):
        files.move(pairs)
    assert first.is_file() and second.is_file()
    assert not (dst / "1.mp4").exists() and not (dst / "2.mp4").exists()


def test_cross_device_move_removes_originals_only_after_copying(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    make(src / "d" / "f")

    def rename(old, new):
        raise OSError(files.errno.EXDEV, "cross device")

    monkeypatch.setattr(files.os, "rename", rename)
    files.move(files.plan_move([src / "d"], src, dst))
    assert (dst / "d" / "f").is_file() and not (src / "d").exists()


def test_recycle_refuses_paths_the_shell_cannot_handle(tmp_path, monkeypatch):
    path = make(tmp_path / "t.mp4")
    monkeypatch.setattr(files, "MAX_PATH", 10)
    with pytest.raises(files.FileError):
        files.recycle([path])
    assert path.is_file()


def test_pipeline_reports_only_new_items_as_created(tmp_path):
    from streamdl.utils.paths import StreamPaths
    events = []

    async def main():
        pipe = Pipeline(Options(output=tmp_path))

        async def record(used=(), created=()):
            events.append((list(used), list(created)))

        pipe._files = record
        existing = make(tmp_path / "t.mp4")
        make(tmp_path / "backup" / "t" / "store.json", json.dumps({"source_url": "https://other/x.m3u8"}))
        stream = StreamSpec(kind=StreamKind.HLS, url="https://h/a.m3u8", title="t", session_id="s")
        await pipe._announce_files(stream, StreamPaths(tmp_path, "t"))
        await pipe.fetcher.aclose()
        return existing

    existing = asyncio.run(main())
    used, created = events[0]
    assert tmp_path / "backup" / "t" in used
    assert existing not in created and tmp_path / "backup" / "t" not in created     # 別人的檔案不算
    assert tmp_path / "t.m4a" in created


def test_terminal_quality_prompt(monkeypatch):
    import builtins
    replies = iter(["1", "q"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(replies))

    async def main():
        token = log.INTERACTIVE.set(True)
        try:
            return [await log.choose("畫質", ["1080p", "720p"]) for _ in range(2)]
        finally:
            log.INTERACTIVE.reset(token)

    assert asyncio.run(main()) == [1, None]
