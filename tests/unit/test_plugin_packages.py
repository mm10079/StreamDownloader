"""ZIP 外掛包：驗證、安裝 / 停用 / 刪除、打包，以及「外掛」標籤卡"""
import json
import os
import stat
import sys
import textwrap
import time
import zipfile
from pathlib import Path

import pytest

import streamdl.extractor as extractor_mod
from streamdl import __version__
from streamdl_gui import plugins
from streamdl_gui.app import PLUGIN_TAB, App

from .test_gui_queue import app, result  # noqa: F401（app 為 fixture）

CODE = textwrap.dedent('''
    from pathlib import Path

    from streamdl.extractor import ExtractorConfig, InfoExtractor

    Path(__file__).with_name("imported.txt").write_text("executed")

    class Demo(InfoExtractor):
        config = ExtractorConfig(name="{package}", display_name="示範網站", url_types=("示範頁",),
                                 valid_url_regex=r"^https://demo\\.test/", priority=5)

        async def extract(self, url, ctx):
            raise NotImplementedError
''')


def manifest(**change) -> dict:
    return {"format": 1, "id": "demo", "name": "示範外掛", "version": "1.0.0", "package": "streamdl_zipdemo",
            "min_version": __version__, **change}


def make_zip(path: Path, meta=None, files=None, code=None) -> Path:
    meta = manifest() if meta is None else meta
    package = meta.get("package", "streamdl_zipdemo")
    if files is None:
        files = {f"{package}/__init__.py": "", f"{package}/site.py": code or CODE.format(package=package)}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("plugin.json", json.dumps(meta, ensure_ascii=False))
        for name, data in files.items():
            z.writestr(name, data)
    return path


def install(root: Path, tmp_path: Path, **change) -> Path:
    return plugins.install(root, plugins.read_archive(make_zip(tmp_path / "p.zip", manifest(**change))))


@pytest.fixture(autouse=True)
def clean_extractors(monkeypatch):
    """每個測試用全新的提取器清單，結束後移除匯入的外掛模組"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(extractor_mod, "_ALL_EXTRACTORS", [])
    monkeypatch.setattr(extractor_mod, "_LOADED_PLUGIN_ROOTS", set())
    saved = dict(extractor_mod.LOAD_ERRORS)
    extractor_mod.LOAD_ERRORS.clear()       # 清空而不是換掉：sites.py 持有同一個物件
    yield
    extractor_mod.LOAD_ERRORS.clear()
    extractor_mod.LOAD_ERRORS.update(saved)
    for name in [m for m in sys.modules if m.startswith("streamdl_zip")]:
        del sys.modules[name]


# ---------------- 驗證 ----------------
@pytest.mark.parametrize("name", ["../evil.py", "streamdl_zipdemo/../../evil.py", "/abs.py", "C:/evil.py",
                                  "streamdl_zipdemo\\..\\evil.py", "streamdl_zipdemo/a:stream",
                                  "streamdl_zipdemo/dot./x.py", "streamdl_zipdemo/NUL.py", "streamdl_zipdemo//x.py"])
def test_rejects_unsafe_paths(tmp_path, name):
    path = make_zip(tmp_path / "p.zip", files={"streamdl_zipdemo/__init__.py": ""})
    with zipfile.ZipFile(path, "a") as z:
        info = zipfile.ZipInfo("placeholder")
        info.filename = name        # 建構子會改寫反斜線，之後指定才能保留原樣
        z.writestr(info, "x")
    with pytest.raises(plugins.PluginError, match="不允許的路徑"):
        plugins.read_archive(path)


@pytest.mark.parametrize("change", [{"format": 2}, {"id": "Demo"}, {"id": "../x"}, {"id": "con"}, {"name": ""},
                                    {"name": "a\nb"}, {"version": "latest"}, {"version": 1}, {"min_version": "x"},
                                    {"package": "os"}, {"package": "streamdl_gui"}, {"package": "streamdl_a.b"}])
def test_rejects_bad_manifest(tmp_path, change):
    with pytest.raises(plugins.PluginError):
        plugins.read_archive(make_zip(tmp_path / "p.zip", manifest(**change),
                                      files={"streamdl_zipdemo/__init__.py": ""}))


@pytest.mark.parametrize("files, message", [
    ({"streamdl_zipdemo/site.py": ""}, "__init__"),
    ({"streamdl_zipdemo/__init__.py": "", "other/x.py": ""}, "多了"),
    ({"streamdl_zipdemo/__init__.py": "", "streamdl_zipdemo/A.py": "", "streamdl_zipdemo/a.py": ""}, "重複"),
    ({"streamdl_zipdemo/__init__.py": "", "streamdl_zipdemo/x": "", "streamdl_zipdemo/x/y.py": ""}, "同時是"),
])
def test_rejects_bad_layout(tmp_path, files, message):
    with pytest.raises(plugins.PluginError, match=message):
        plugins.read_archive(make_zip(tmp_path / "p.zip", files=files))


def test_rejects_broken_links_and_oversized(tmp_path, monkeypatch):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    with pytest.raises(plugins.PluginError, match="ZIP"):
        plugins.read_archive(broken)

    path = make_zip(tmp_path / "link.zip")
    with zipfile.ZipFile(path, "a") as z:
        info = zipfile.ZipInfo("streamdl_zipdemo/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "C:/Windows")
    with pytest.raises(plugins.PluginError, match="連結"):
        plugins.read_archive(path)

    big = make_zip(tmp_path / "big.zip", files={"streamdl_zipdemo/__init__.py": "x" * 4000})
    for name, limit in (("MAX_UNPACKED", 1000), ("MAX_ENTRIES", 1), ("MAX_ARCHIVE", 50)):
        with monkeypatch.context() as m:
            m.setattr(plugins, name, limit)
            with pytest.raises(plugins.PluginError, match="超過"):
                plugins.read_archive(big)


# ---------------- 安裝與管理 ----------------
def test_install_runs_no_plugin_code(tmp_path):
    root = tmp_path / "plugins"
    target = install(root, tmp_path)
    assert (target / "streamdl_zipdemo" / "site.py").is_file()
    assert not list(root.rglob("imported.txt")) and "streamdl_zipdemo" not in sys.modules
    item, = plugins.installed(root)
    assert item.enabled and item.loadable and item.info.name == "示範外掛"


def test_conflicts_and_incompatible_versions(tmp_path):
    root = tmp_path / "plugins"
    install(root, tmp_path)
    with pytest.raises(plugins.PluginError, match="已被外掛"):
        install(root, tmp_path, id="another")
    with pytest.raises(plugins.PluginError, match="需要程式版本"):
        install(root, tmp_path, version="2.0.0", min_version="99.0.0")
    with pytest.raises(plugins.PluginError, match="需要程式版本"):
        install(root, tmp_path, version="2.0.0", min_version="", max_version="0.0.1")
    assert [p.info.version for p in plugins.installed(root)] == ["1.0.0"]


def test_update_keeps_disabled_state_and_old_version_on_failure(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    install(root, tmp_path)
    plugins.set_enabled(root, "demo", False)
    install(root, tmp_path, version="1.1.0")
    item, = plugins.installed(root)
    assert item.info.version == "1.1.0" and not item.enabled

    real = os.rename

    def fail_on_new(src, dst):
        if ".new-demo" in str(src):
            raise PermissionError("使用中")
        real(src, dst)

    monkeypatch.setattr(plugins.os, "rename", fail_on_new)
    with pytest.raises(plugins.PluginError, match="沒有變動"):
        install(root, tmp_path, version="1.2.0")
    item, = plugins.installed(root)
    assert item.info.version == "1.1.0"
    assert sorted(p.name for p in root.iterdir()) == ["demo"]


def test_enable_remove_and_cleanup(tmp_path):
    root = tmp_path / "plugins"
    install(root, tmp_path)
    plugins.set_enabled(root, "demo", False)
    assert not plugins.installed(root)[0].loadable
    plugins.set_enabled(root, "demo", True)
    assert plugins.installed(root)[0].loadable
    os.rename(root / "demo", root / ".old-demo")        # 更新到一半當掉
    (root / ".new-demo").mkdir()
    plugins.cleanup(root)
    assert sorted(p.name for p in root.iterdir()) == ["demo"]
    plugins.remove(root, "demo")
    assert plugins.installed(root) == [] and list(root.iterdir()) == []
    with pytest.raises(plugins.PluginError):
        plugins.remove(root, "..")


def test_pack_existing_package_and_load(tmp_path):
    package = tmp_path / "streamdl_zippacked"
    (package / "__pycache__").mkdir(parents=True)
    (package / "__pycache__" / "x.pyc").write_bytes(b"x")
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "site.py").write_text(CODE.format(package="streamdl_zippacked"), encoding="utf-8")
    plugins.main(["pack", str(package), "-o", str(tmp_path / "out.zip"), "--name", "打包測試"])
    archive = plugins.read_archive(tmp_path / "out.zip")
    assert (archive.info.id, archive.info.name, archive.info.min_version) == ("zippacked", "打包測試", __version__)
    assert not any("__pycache__" in n for n in archive.files)
    target = plugins.install(tmp_path / "plugins", archive)
    assert extractor_mod.load_plugins([target]) == []       # 安裝資料夾就是一般的外掛資料夾
    assert extractor_mod.find_extractor("https://demo.test/a").config.name == "streamdl_zippacked"


@pytest.mark.parametrize("code", ["raise RuntimeError('壞掉')", "import sys\nsys.exit(3)", "def ("])
def test_broken_plugin_does_not_stop_loading(tmp_path, code):
    target = plugins.install(tmp_path / "plugins",
                             plugins.read_archive(make_zip(tmp_path / "p.zip", code=code)))
    extractor_mod.load_plugins([target])
    assert "streamdl_zipdemo.site" in extractor_mod.LOAD_ERRORS
    assert extractor_mod.find_extractor("https://h/a.m3u8").config.name == "direct"


# ---------------- 介面 ----------------
def unlock_app(app):
    app.unlocked.add("plugins")
    app._apply_locks()
    app.save_settings()


def restart(app) -> App:
    """以同一個設定檔開新視窗（相當於重新啟動；外掛模組清單由 fixture 重置過）"""
    extractor_mod._ALL_EXTRACTORS.clear()
    extractor_mod._LOADED_PLUGIN_ROOTS.clear()
    extractor_mod.LOAD_ERRORS.clear()
    window = App(settings_path=app.settings_path)
    window.withdraw()
    window.update()
    return window


def answer(window, monkeypatch, value=True):
    asked = []

    def message(title, text, choices=None, **kwargs):
        asked.append((title, text, list(kwargs.get("lines", ()))))
        return value

    monkeypatch.setattr(window, "_message", message)
    return asked


def test_tab_is_hidden_until_unlocked(app):
    assert PLUGIN_TAB not in app.tabbar.labels
    unlock_app(app)
    assert PLUGIN_TAB in app.tabbar.labels


def test_import_asks_first_and_needs_restart(app, tmp_path, monkeypatch):
    unlock_app(app)
    archive = make_zip(tmp_path / "p.zip")
    asked = answer(app, monkeypatch, False)
    app.import_plugin(archive)
    assert plugins.installed(app.plugins_dir) == []
    title, text, lines = asked[0]
    assert "任何程式碼" in text and "帳號密碼" in text and "版本：1.0.0" in lines

    asked = answer(app, monkeypatch, True)
    app.import_plugin(archive)
    assert [p.id for p in plugins.installed(app.plugins_dir)] == ["demo"]
    assert "重新啟動" in asked[-1][1]
    assert app.plugin_rows["demo"]["status"] == "重新啟動後啟用" and app.plugin_pending is not None
    assert app._plugin_dirs() == [] and "streamdl_zipdemo" not in sys.modules

    window = restart(app)
    try:
        window.show_page("支援")
        assert ("示範網站", "不需登入", ["外掛"]) in [card[:3] for card in window.support_cards]
        window._render_plugins()
        assert window.plugin_rows["demo"]["status"] == "已啟用" and window.plugin_pending is None
        assert window.form_options()["plugins"] == ""       # 安裝的外掛不寫進「外掛資料夾」設定
        item, = plugins.installed(window.plugins_dir)
        window._toggle_plugin(item)
        assert window.plugin_rows["demo"]["status"] == "重新啟動後停止載入" and window.plugin_pending is not None
    finally:
        window.destroy()


def test_loaded_plugin_is_protected_while_downloading(app, tmp_path, monkeypatch):
    unlock_app(app)
    install(app.plugins_dir, tmp_path)
    window = restart(app)
    try:
        monkeypatch.setattr(window.queue, "busy", lambda: True)
        asked = answer(window, monkeypatch, True)
        window._remove_plugin(plugins.installed(window.plugins_dir)[0])
        assert asked[0][0] == "外掛使用中" and plugins.installed(window.plugins_dir)
        monkeypatch.setattr(window.queue, "busy", lambda: False)
        window._remove_plugin(plugins.installed(window.plugins_dir)[0])
        assert plugins.installed(window.plugins_dir) == [] and window.plugin_pending is not None
    finally:
        window.destroy()


def test_broken_plugin_does_not_stop_startup(app, tmp_path):
    unlock_app(app)
    plugins.install(app.plugins_dir, plugins.read_archive(make_zip(tmp_path / "p.zip", code="raise SystemExit(1)")))
    (app.plugins_dir / "junk").mkdir()
    window = restart(app)
    try:
        end = time.monotonic() + 1
        while time.monotonic() < end:
            window.update()
        window._render_plugins()
        assert window.plugin_rows["demo"]["status"].startswith("載入失敗")
        assert window.plugin_rows["junk"]["status"].startswith("無法讀取")
    finally:
        window.destroy()


def test_locked_app_does_not_load_installed_plugins(app, tmp_path):
    install(app.plugins_dir, tmp_path)
    app.save_settings()
    window = restart(app)
    try:
        assert window.plugin_loaded == {} and window._plugin_dirs() == []
    finally:
        window.destroy()
