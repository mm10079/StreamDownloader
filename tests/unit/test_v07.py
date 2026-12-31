"""0.7.0：預設輸出資料夾、舊設定轉換、版本日期、「解鎖測試功能」"""
import json
import re
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest

import streamdl
from streamdl_gui import config, update

from .test_gui_queue import app  # noqa: F401（fixture）


def saved(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_default_output_is_beside_the_program(monkeypatch, tmp_path):
    assert config.default_output() == config.START_DIR / "downloads"      # 原始碼執行
    assert not (config.START_DIR / "downloads").exists()                   # 只檢查，不建立
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "StreamDownloaderGUI.exe"))
    assert config.default_output() == tmp_path / "downloads"              # 打包版：exe 旁
    assert list(tmp_path.glob(".write-test-*")) == []


def test_unwritable_program_folder_falls_back(monkeypatch):
    monkeypatch.setattr(config, "writable", lambda folder: False)
    assert config.default_output() == config.legacy_output()
    assert config.default_settings()["options"]["output"] == str(config.legacy_output())


def test_old_default_is_replaced_but_chosen_path_is_kept(tmp_path):
    path = tmp_path / "config.json"
    for stored, expected in ((str(config.legacy_output()), str(config.default_output())), ("D:/videos", "D:/videos")):
        path.write_text(json.dumps({"version": 1, "options": {"output": stored}}), encoding="utf-8")
        assert config.load(path)["options"]["output"] == expected


def test_default_is_not_stored_and_old_path_chosen_later_is_respected(tmp_path):
    path = tmp_path / "config.json"
    settings = config.load(path)
    config.save(settings, path)
    assert "output" not in saved(path)["options"]       # 移動 exe 後預設跟著走
    settings["options"]["output"] = str(config.legacy_output())        # 新版中自己選回原本的位置
    config.save(settings, path)
    assert config.load(path)["options"]["output"] == str(config.legacy_output())


def test_fallback_is_announced_once(app, monkeypatch):
    notices = []
    monkeypatch.setattr(app, "_notice", lambda title, text, link=True: notices.append(text))
    monkeypatch.setattr(config, "writable", lambda folder: False)
    app.vars["output"].set("D:/chosen")
    app._warn_output_fallback()
    assert notices == []        # 自己指定了資料夾：不需要提示
    app.vars["output"].set(str(config.legacy_output()))
    app._warn_output_fallback()
    app._warn_output_fallback()
    assert len(notices) == 1 and "無法寫入" in notices[0]


def test_release_dates(app):
    assert date.fromisoformat(streamdl.__release_date__)
    assert update.local_date("2027-01-05T12:00:00Z").startswith("2027-01-0")
    assert update.local_date(None) == "" == update.local_date("?")

    def respond(request):
        return httpx.Response(200, json={"tag_name": "v9.0.0", "published_at": "2027-01-05T12:00:00Z"})

    release = update.fetch_latest(client=httpx.Client(transport=httpx.MockTransport(respond)))
    assert release.published == update.local_date("2027-01-05T12:00:00Z")
    app._on_update_event(("checked", release, True))
    texts = [w.cget("text") for w in app.banner.winfo_children() if w.winfo_class() == "Label"]
    assert any(f"{release.published} 發布" in t for t in texts)
    assert release.published in app.update_text


def test_unlock_is_labelled_as_testing_feature():
    source = Path(__file__).parents[2] / "streamdl_gui" / "app.py"
    text = source.read_text(encoding="utf-8")
    assert "解鎖功能" not in text and len(re.findall("解鎖測試功能", text)) >= 4
