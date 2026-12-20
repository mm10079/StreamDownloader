"""執行記錄檔（--log-file）與敏感資訊遮蔽"""
import asyncio
import os
import time

import pytest

from streamdl.api import adownload
from streamdl.core.options import Options
from streamdl.core.pipeline import Pipeline
from streamdl.utils import log, runlog
from streamdl.utils.redact import redact_argv, redact_options, redact_text

from .test_hls_e2e import server  # noqa: F401  (fixture)

SECRET = "SuperSecret123"


def only_log(folder):
    files = sorted(folder.glob("streamdl-*.log"))
    assert len(files) == 1, files
    return files[0], files[0].read_text(encoding="utf-8")


# ---------------- 端對端 ----------------
def test_api_run_writes_redacted_log(server, tmp_path, _isolated_log_dir):     # noqa: F811
    events = []
    result = asyncio.run(adownload(
        f"{server}/live/master.m3u8?token=abcdef", output=tmp_path, merge=False, decrypt=True,
        cookies="token=good", password=SECRET, account="someone@example.com",
        log_file=True, verbose=True, progress_hook=events.append, live_idle_limit=1))
    assert result.ok
    path, text = only_log(_isolated_log_dir)
    assert result.log_file == path
    # 環境資訊與參數
    assert "StreamDownloader" in text and "ffmpeg：" in text and "參數 decrypt = True" in text
    assert "參數 password = ***" in text and "參數 cookies = ***" in text
    # 遮蔽
    for leaked in (SECRET, "token=good", "someone@", "token=abcdef"):
        assert leaked not in text, leaked
    assert "s***@example.com" in text and "token=***" in text
    # 進度與結果
    assert "[進度" in text and "結果：成功" in text
    # --verbose：環境資訊也以 DEBUG 訊息送到畫面
    assert any(e["type"] == "log" and e["level"] == "DEBUG" and e["message"].startswith("StreamDownloader")
               for e in events)


def test_api_defaults_to_no_log_file(server, tmp_path, _isolated_log_dir):     # noqa: F811
    result = asyncio.run(adownload(f"{server}/live/master.m3u8", output=tmp_path, merge=False,
                                   cookies="token=good", live_idle_limit=1))
    assert result.ok and result.log_file is None
    assert not list(_isolated_log_dir.glob("*.log"))


def test_custom_log_dir(server, tmp_path):     # noqa: F811
    folder = tmp_path / "my logs"
    result = asyncio.run(adownload(f"{server}/live/master.m3u8", output=tmp_path / "out", merge=False,
                                   cookies="token=good", live_idle_limit=1, log_file=True, log_dir=str(folder)))
    assert result.log_file is not None and result.log_file.parent == folder


def test_unexpected_error_is_recorded_with_traceback(monkeypatch, tmp_path, _isolated_log_dir):
    async def boom(self, url):
        def deep_inside():
            raise RuntimeError("壞掉了")
        deep_inside()

    monkeypatch.setattr(Pipeline, "_run", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(Pipeline(Options(output=tmp_path)).run("https://example.com/a.m3u8"))
    path, text = only_log(_isolated_log_dir)
    assert runlog.LAST_PATH == path
    assert "未預期的錯誤" in text and "Traceback" in text and "deep_inside" in text and "壞掉了" in text


# ---------------- 訊息與 traceback ----------------
def test_messages_in_except_block_get_traceback(tmp_path):
    run = runlog.RunLog(tmp_path / "x.log")

    async def main():
        token = runlog.CURRENT.set(run)
        try:
            await log.debug("一般除錯訊息")
            try:
                {}["missing"]
            except KeyError:
                await log.warning("讀取失敗，略過")
            await log.warning("沒有例外的警告")
        finally:
            runlog.CURRENT.reset(token)

    asyncio.run(main())
    run.close()
    text = (tmp_path / "x.log").read_text(encoding="utf-8")
    assert "DEBUG   一般除錯訊息" in text
    first, second = text.split("讀取失敗，略過")[1].split("沒有例外的警告")
    assert "Traceback" in first and "KeyError" in first and "test_runlog.py" in first      # 程式位置與 traceback
    assert "Traceback" not in second
    assert run.warnings == 2 and run.errors == 0


def test_no_record_outside_a_run(tmp_path):
    asyncio.run(log.info("沒有記錄檔時不會出錯"))


def test_log_file_disabled(tmp_path, _isolated_log_dir):
    assert runlog.open_run(Options(log_file=False)) is None
    assert not list(_isolated_log_dir.iterdir())


def test_rotation_keeps_latest(_isolated_log_dir):
    for i in range(30):
        f = _isolated_log_dir / f"streamdl-old-{i:02d}.log"
        f.write_text("x", encoding="utf-8")
        os.utime(f, (time.time() - 1000 + i, time.time() - 1000 + i))
    (_isolated_log_dir / "other.txt").write_text("keep", encoding="utf-8")
    run = runlog.open_run(Options())
    run.close()
    logs = sorted(_isolated_log_dir.glob("streamdl-*.log"))
    assert len(logs) == runlog.KEEP and run.path in logs
    assert not (_isolated_log_dir / "streamdl-old-00.log").exists()
    assert (_isolated_log_dir / "streamdl-old-29.log").exists()
    assert (_isolated_log_dir / "other.txt").exists()


# ---------------- 遮蔽 ----------------
def test_redact_text():
    text = redact_text(
        "GET https://cdn.example.com/eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9abcdefghijk/live/index.m3u8"
        "?Policy=abc&Signature=xyz&Key-Pair-Id=K1&n=3 "
        "https://user:pw@host/x?hdnts=exp~acl~hmac "
        "金鑰 0123456789abcdef0123456789abcdef 帳號 someone@gmail.com\nCookie: a=1; b=2")
    for leaked in ("eyJhbGci", "Signature=xyz", "Policy=abc", "user:pw", "exp~acl", "456789abcdef", "someone", "a=1"):
        assert leaked not in text, leaked
    assert "n=3" in text and "0123…" in text and "s***@gmail.com" in text


def test_redact_keeps_normal_urls():
    url = "https://singular-live.thinkr.jp/zh/play/01a0328b-3d9e-7357-8dc1-3fefb3a7115f/abc"
    assert redact_text(f"進入 {url} 「NEUROMANCE Ⅳ」") == f"進入 {url} 「NEUROMANCE Ⅳ」"


def test_redact_options_and_argv():
    opts = redact_options({"password": "x", "key": "a:b,c", "cookies": "a=1", "account": "me@x.com",
                           "proxy": "http://u:p@h:1", "aria2_secret": "s", "backfill": True, "output": "D:/o"})
    assert opts == {"password": "***", "key": "***（2 組）", "cookies": "***（3 字元）", "account": "m***@x.com",
                    "proxy": "http://***@h:1", "aria2_secret": "***", "backfill": True, "output": "D:/o"}
    assert redact_argv(["--password", "pw", "--key=abc", "-o", "D:/x", "https://h/a.m3u8?token=1"]) == \
        ["--password", "***", "--key=***", "-o", "D:/x", "https://h/a.m3u8?token=***"]


def test_redact_home_folder():
    from pathlib import Path
    home = str(Path.home())
    text = redact_text(f"輸出 {home}\\Documents\\x 與 {home.replace(chr(92), '/')}/AppData")
    assert home not in text and "%USERPROFILE%\\Documents\\x" in text and "%USERPROFILE%/AppData" in text
    assert redact_text(home + "X\\b") == home + "X\\b"          # 名稱開頭相同的其他使用者
