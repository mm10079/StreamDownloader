"""外部外掛：只從呼叫端指定的資料夾載入（CLI --plugins / API plugins=…）"""
import sys
import textwrap

import pytest

import streamdl.extractor as extractor_mod
from streamdl.core.options import Options

PLUGIN_SOURCE = textwrap.dedent('''
    from streamdl.extractor import ExtractorConfig, InfoExtractor

    class DemoExtractor(InfoExtractor):
        config = ExtractorConfig(name="{name}", valid_url_regex=r"^https://demo\\.test/", priority=5)

        async def extract(self, url, ctx):
            raise NotImplementedError
''')


@pytest.fixture
def plugin_root(tmp_path, monkeypatch):
    """建立外掛資料夾：streamdl_demo 會被載入，other_pkg（名稱不符）應被略過"""
    for pkg, name in (("streamdl_demo", "demo"), ("other_pkg", "other")):
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / pkg / "site.py").write_text(PLUGIN_SOURCE.format(name=name), encoding="utf-8")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(extractor_mod, "_ALL_EXTRACTORS", [])
    monkeypatch.setattr(extractor_mod, "_LOADED_PLUGIN_ROOTS", set())
    monkeypatch.setattr(extractor_mod, "LOAD_ERRORS", {})
    yield tmp_path
    for mod in [m for m in sys.modules if m.split(".")[0] in ("streamdl_demo", "other_pkg")]:
        del sys.modules[mod]


def _names():
    return [e.config.name for e in extractor_mod.load_extractors()]


def test_no_plugins_unless_specified(plugin_root):
    assert "demo" not in _names() and "direct" in _names()


def test_loads_streamdl_prefixed_packages_only(plugin_root):
    assert extractor_mod.load_plugins([plugin_root]) == []
    assert "demo" in _names() and "other" not in _names()
    assert extractor_mod.find_extractor("https://demo.test/live").config.name == "demo"
    # 同一資料夾重複指定不會重複註冊
    extractor_mod.load_plugins([str(plugin_root)])
    assert _names().count("demo") == 1


def test_missing_folder_is_reported(plugin_root):
    errors = extractor_mod.load_plugins([plugin_root / "nope"])
    assert len(errors) == 1 and "nope" in errors[0]


def test_options_accept_string_or_list(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert Options(plugins=f'{a};"{b}"').plugin_dirs == [a, b]
    assert Options(plugins=[a, str(b)]).plugin_dirs == [a, b]
    assert Options().plugin_dirs == []
