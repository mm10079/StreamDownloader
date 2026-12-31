"""支援頁：分區、同一適配器合併、改寫原功能時的實際使用者、帳密不因合併而轉交"""
import sys
import textwrap

import pytest

import streamdl.extractor as extractor_mod
from streamdl.core.options import Options
from streamdl.extractor._extractor import options_for
from streamdl_gui import sites

from .test_gui_queue import app  # noqa: F401（fixture）

PLUGIN = textwrap.dedent('''
    from streamdl.extractor import ExtractorConfig, InfoExtractor

    class Demo(InfoExtractor):
        config = ExtractorConfig(**{config!r})

        async def extract(self, url, ctx):
            raise NotImplementedError
''')


def site(name, plugin=False, login=False, adapter="", pattern="", custom=False, title=""):
    return sites.Site(name, title or name, "x", login, plugin, adapter, pattern, custom)


@pytest.fixture
def plugins(tmp_path, monkeypatch):
    """回傳 add(套件名, **ExtractorConfig)；載入狀態在測試後還原"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(extractor_mod, "_ALL_EXTRACTORS", [])
    monkeypatch.setattr(extractor_mod, "_LOADED_PLUGIN_ROOTS", set())
    errors = {}
    monkeypatch.setattr(extractor_mod, "LOAD_ERRORS", errors)
    monkeypatch.setattr(sites, "LOAD_ERRORS", errors)
    made = []

    def add(package, **config):
        folder = tmp_path / "plugins" / package
        folder.mkdir(parents=True)
        (folder / "__init__.py").write_text("", encoding="utf-8")
        (folder / "site.py").write_text(PLUGIN.format(config=config), encoding="utf-8")
        made.append(package)
        return str(tmp_path / "plugins")

    yield add
    for mod in [m for m in sys.modules if m.split(".")[0] in made]:
        del sys.modules[mod]


def native(name):
    return next(e for e in extractor_mod.load_extractors() if e.config.name == name)


def test_sections_and_login_rule():
    groups = sites.group([site("a"), site("b", login=True), site("c"), site("c-extra", True, True, adapter="c"),
                          site("direct"), site("browser")])
    assert {g.key: g.section for g in groups} == {"a": sites.NO_LOGIN, "b": sites.LOGIN, "c": sites.LOGIN,
                                                  "direct": sites.BUILTIN, "browser": sites.BUILTIN}
    assert next(g for g in groups if g.key == "c").origins == ["原生", "外掛"]


def test_optional_login_is_listed_as_no_login(app):
    """登入為可選（TwitCasting）：支援頁列在不需登入、帳號欄保留、帳密照樣傳給適配器"""
    app.show_page("支援")
    cards = {title: (section, tags) for title, section, tags, _ in app.support_cards}
    assert cards["TwitCasting"] == (sites.NO_LOGIN, ["原生"])
    assert cards["ZAN-LIVE"] == (sites.LOGIN, ["原生", "需要登入"])
    app.show_page("設定")
    assert {"twitcasting", "zan-live"} <= set(app.account_buttons)
    url = "https://twitcasting.tv/someone"
    options = options_for(Options(url=url, accounts={"twitcasting": {"account": "me", "password": "pw"}}),
                          extractor_mod.find_extractor(url), url)
    assert (options.account, options.password) == ("me", "pw")


def test_only_twitcasting_has_optional_login():
    found, _ = sites.load()
    assert [s.name for s in found if s.login_optional] == ["twitcasting"]
    assert all(s.requires_login == s.login for s in found if s.name != "twitcasting")


def test_limitations_are_shown_only_where_declared(app):
    app.show_page("支援")
    limits = {title: [v for line in lines for v in line[3]] for title, _, _, lines in app.support_cards}
    shown = limits.pop("TwitCasting")
    assert len(shown) == 2 and "免費公開直播" in shown[0] and "解析度" in shown[1]
    assert not any(limits.values())


def test_plugin_limitations(app, plugins):
    app.vars["plugins"].set(plugins("streamdl_limited", name="limited", display_name="有限制", limitations=["僅供測試"],
                                    valid_url_regex="^https://limited[.]test/"))
    plugins("streamdl_plain", name="plain", display_name="沒限制", valid_url_regex="^https://plain[.]test/")
    app._plugin_dirs = lambda: [app.vars["plugins"].get()]
    app.show_page("支援")
    cards = {title: lines for title, _, _, lines in app.support_cards}
    assert cards["有限制"][0][3] == ["限制：僅供測試"] and cards["沒限制"][0][3] == []


def test_merges_only_by_declaration_or_same_name():
    groups = sites.group([site("zan-live", title="ZAN-LIVE"), site("zan-live-vr", True, title="ZAN-LIVE"),
                          site("zan-live", True), site("other", True, adapter="zan-live")])
    assert [(g.key, len(g.items)) for g in groups] == [("zan-live", 3), ("zan-live-vr", 1)]
    assert groups[0].title == "ZAN-LIVE"


@pytest.mark.parametrize("second,expected", [
    (site("x", True, pattern="^a"), ("目前實際使用", "目前不會使用")),
    (site("y", True, adapter="x", pattern="^a"), ("目前實際使用", "目前不會使用")),
    (site("x", True, pattern="^b"), ("網址重疊時優先使用", "網址重疊時不使用")),
    (site("x", True, pattern="^a", custom=True), ("網址重疊時優先使用", "網址重疊時不使用")),
    (site("y", True, adapter="x", pattern="^b"), ("", "")),
])
def test_override_notes(second, expected):
    notes = sites.group([site("x", pattern="^a"), second])[0].notes
    assert all(note.startswith(want) and bool(note) == bool(want) for note, want in zip(notes, expected))


def test_same_priority_same_name_plugin_is_not_used(plugins):
    """目前的比對順序：同名、同優先度時原生在前，外掛不會生效（頁面照實顯示）"""
    zan = next(e for e in extractor_mod.load_extractors() if e.config.name == "zan-live")
    folder = plugins("streamdl_override", name="zan-live", display_name="ZAN 改版", priority=10, need_auth=True,
                     valid_url_regex=zan.config.valid_url_regex)
    found, _ = sites.load(folder)
    url = "https://www.zan-live.com/live/detail/1"
    assert extractor_mod.find_extractor(url) is zan
    group = next(g for g in sites.group(found) if g.key == "zan-live")
    assert [s.plugin for s in group.items] == [False, True]
    assert group.notes[0] == "目前實際使用" and group.notes[1].startswith("目前不會使用")


def test_lower_priority_plugin_takes_over(plugins):
    zan = next(e for e in extractor_mod.load_extractors() if e.config.name == "zan-live")
    folder = plugins("streamdl_first", name="zan-live", priority=5, valid_url_regex=zan.config.valid_url_regex)
    group = next(g for g in sites.group(sites.load(folder)[0]) if g.key == "zan-live")
    assert [s.plugin for s in group.items] == [True, False]
    assert extractor_mod.find_extractor("https://www.zan-live.com/live/detail/1") is not zan


def test_declared_adapter_does_not_get_native_credentials(plugins):
    folder = plugins("streamdl_vr", name="zan-live-vr", adapter="zan-live", priority=5, need_auth=True,
                     domains=["zan-live.com"], valid_url_regex=r"^https://www[.]zan-live[.]com/vr/")
    found, _ = sites.load(folder)
    assert len(next(g for g in sites.group(found) if g.key == "zan-live").items) == 2
    url = "https://www.zan-live.com/vr/1"
    options = options_for(Options(url=url, accounts={"zan-live": {"account": "me", "password": "pw"}}),
                          extractor_mod.find_extractor(url), url)
    assert options.account == "" and options.password == ""


def test_support_page_sections(app):
    app.show_page("支援")
    cards = {title: (section, tags) for title, section, tags, _ in app.support_cards}
    assert cards["ZAN-LIVE"] == (sites.LOGIN, ["原生", "需要登入"])
    assert cards["Twitter（X）Space"] == (sites.NO_LOGIN, ["原生"])
    assert cards["串流網址"] == cards["瀏覽器捕捉"] == (sites.BUILTIN, ["原生"])
    order = [section for _, section, _, _ in app.support_cards]
    assert order == sorted(order, key=sites.SECTIONS.index)


def test_support_page_merged_plugin_and_errors(app, plugins):
    app.vars["plugins"].set(plugins("streamdl_vr", name="zan-live-vr", display_name="VR 場次", adapter="zan-live",
                                    valid_url_regex="^https://vr[.]test/"))
    plugins("streamdl_broken", name="broken", adapter=1)        # 設定型別錯誤 → 載入失敗
    app._plugin_dirs = lambda: [app.vars["plugins"].get()]
    app.show_page("支援")
    cards = {title: rest for title, *rest in app.support_cards}
    section, tags, lines = cards["ZAN-LIVE"]
    assert tags == ["原生", "外掛", "需要登入"] and [line[1] for line in lines] == [["原生", "需要登入"], ["外掛"]]
    assert cards["streamdl_broken.site"][0] == "載入失敗" and app.support_cards[-1][0] == "streamdl_broken.site"


def test_same_name_plugin_keeps_one_account_row(app, plugins):
    app.vars["plugins"].set(plugins("streamdl_override", name="zaiko", display_name="zaiko", priority=10,
                                    need_auth=True, valid_url_regex="^https://zaiko[.]test/"))
    app._plugin_dirs = lambda: [app.vars["plugins"].get()]
    app.show_page("設定")
    assert [s.name for s in app._sites()[0] if s.login].count("zaiko") == 2
    assert list(app.account_buttons).count("zaiko") == 1
