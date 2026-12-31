"""Windows 沒有開啟長路徑支援時（預設），超過 260 字元的任務檔案仍要判斷得到、移得動"""
import asyncio
import builtins
import io
import json
import os
import shutil

import pytest

from streamdl.core.models import StreamKind, StreamSpec
from streamdl.core.options import Options
from streamdl.core.pipeline import Pipeline
from streamdl.utils import log
from streamdl.utils.paths import StreamPaths, long_path, path_exists
from streamdl_gui import files, tasks

URL = "https://example.test/live/index.m3u8"


def write(path, text="x"):
    os.makedirs(long_path(path.parent), exist_ok=True)
    with open(long_path(path), "w", encoding="utf-8") as f:
        f.write(text)
    return path


def read(path):
    with open(long_path(path), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def deep(tmp_path):
    folder = tmp_path / ("a" * 100) / ("b" * 100) / ("c" * 80)
    os.makedirs(long_path(folder))
    yield folder
    shutil.rmtree(long_path(tmp_path), ignore_errors=True)


@pytest.fixture
def short_paths_only(monkeypatch):
    """模擬長路徑支援關閉：沒有 \\\\?\\ 前綴、超過 259 字元的路徑一律找不到"""
    def check(value):
        if isinstance(value, (str, os.PathLike)):
            text = os.fspath(value)
            if isinstance(text, str) and not text.startswith("\\\\?\\") and len(os.path.abspath(text)) > 259:
                raise FileNotFoundError(2, "系統找不到指定的路徑", text)

    def guard(function, count=1):
        def wrapper(*args, **kwargs):
            for value in args[:count]:
                check(value)
            return function(*args, **kwargs)
        return wrapper

    for name, count in (("stat", 1), ("lstat", 1), ("mkdir", 1), ("rmdir", 1), ("scandir", 1), ("listdir", 1),
                        ("remove", 1), ("rename", 2), ("replace", 2)):
        monkeypatch.setattr(os, name, guard(getattr(os, name), count))
    monkeypatch.setattr(builtins, "open", guard(open))
    monkeypatch.setattr(io, "open", guard(io.open))
    # Windows 的 exists / isdir 是內建函式，不經過 os.stat
    for name in ("exists", "isdir"):
        monkeypatch.setattr(os.path, name, guard(getattr(os.path, name)))


def test_simulation_hides_long_files(deep, short_paths_only):
    target = write(deep / "video.mp4")
    assert not target.exists() and path_exists(target)


def test_top_level_keeps_long_files(deep, short_paths_only):
    target = write(deep / "video.mp4")
    assert files.top_level([target, deep / "missing.mp4"]) == [target]


def test_recycle_reports_long_path_instead_of_deleted(deep, short_paths_only, monkeypatch):
    monkeypatch.setattr(files.sys, "platform", "win32")
    target = write(deep / "video.mp4")
    with pytest.raises(files.FileError, match="超過"):
        files.recycle([target])
    assert read(target) == "x"


def test_move_long_files(deep, short_paths_only):
    write(deep / "backup" / "live" / "0.ts", "seg")
    write(deep / "live.mp4", "video")
    destination = deep / "moved"
    pairs = files.plan_move([deep / "backup", deep / "live.mp4"], deep, destination)
    assert len(pairs) == 2
    files.move(pairs)
    assert read(destination / "backup" / "live" / "0.ts") == "seg" and read(destination / "live.mp4") == "video"
    assert not path_exists(deep / "live.mp4") and not path_exists(deep / "backup")


def test_move_refuses_to_overwrite_long_file(deep, short_paths_only):
    write(deep / "live.mp4", "new")
    write(deep / "moved" / "live.mp4", "old")
    with pytest.raises(files.FileError, match="同名"):
        files.plan_move([deep / "live.mp4"], deep, deep / "moved")
    assert read(deep / "moved" / "live.mp4") == "old"


def test_prune_long_empty_folders(deep, short_paths_only):
    os.makedirs(long_path(deep / "empty"))
    files.prune([deep / "empty"])
    assert not path_exists(deep / "empty")


@pytest.mark.parametrize("source, mine", [(URL, True), ("https://other.test/a.m3u8", False)])
def test_announced_files_exclude_existing_long_items(deep, short_paths_only, monkeypatch, source, mine):
    """下載前就存在的檔案不可算成本次產生的；續傳資料只有同一來源才算"""
    paths = StreamPaths(deep, "live")
    write(paths.final("mp4"))
    write(paths.backup / "store.json", json.dumps({"source_url": source}))
    events = []

    async def state(name, **data):
        events.append(data)

    monkeypatch.setattr(log, "state", state)
    pipeline = Pipeline(Options(output=str(deep)))
    asyncio.run(pipeline._announce_files(StreamSpec(url=URL, kind=StreamKind.HLS, title="live", session_id="s"), paths))
    created = events[0]["created"]
    assert str(paths.final("mp4")) not in created
    assert str(paths.final("m4a")) in created
    assert (str(paths.backup) in created) is mine


def test_gui_sees_other_source_in_long_backup(deep, short_paths_only):
    write(StreamPaths(deep, "media").backup / "store.json", json.dumps({"source_url": "https://other.test/a"}))
    assert tasks._used_on_disk(deep, "media", URL)
