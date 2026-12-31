"""cookies：JSON / 內容解析、GUI 加密保存、單行輸入框不顯示長內容（資料全部是假的）"""
import json
import sys
from http.cookiejar import CookieJar

import pytest

from streamdl.session import cookies as ct
from streamdl.utils.redact import redact_options
from streamdl_gui import config

from .test_gui import dispose

SECRET = "FAKE-COOKIE-VALUE"
windows = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI")


def exported(count: int = 200) -> str:
    """擴充功能匯出的格式（多行）"""
    return json.dumps([{"domain": ".example.com", "name": f"c{i}", "value": f"{SECRET}-{i}", "path": "/x",
                        "secure": True, "httpOnly": True, "hostOnly": False, "session": False,
                        "sameSite": None, "expirationDate": 1999999999.5} for i in range(count)], indent=4)


def test_json_keeps_attributes_from_text_and_file(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text("\ufeff" + exported(3), encoding="utf-8")
    for source in (exported(3), str(path), json.dumps({"cookies": json.loads(exported(3))})):
        first = ct.load_user_cookies(source, ".fallback.test")[0]
        assert (first.name, first.value, first.domain, first.path) == ("c0", f"{SECRET}-0", ".example.com", "/x")
        assert first.secure and first.has_nonstandard_attr("HttpOnly") and first.expires == 1999999999


def test_json_cookies_are_sent_only_to_their_domain_and_path():
    jar = CookieJar()
    for cookie in ct.load_user_cookies(exported(2)):
        jar.set_cookie(cookie)
    assert "c0=" in ct.cookie_header(jar, "https://www.example.com/x/a.m3u8")
    for url in ("https://other.test/x/a.m3u8", "https://www.example.com/y", "http://www.example.com/x/a"):
        assert ct.cookie_header(jar, url) == ""


def test_json_defaults_and_session_cookie():
    one = ct.load_user_cookies('[{"name": "a", "value": "1", "expires": -1}]', ".example.org")[0]
    assert (one.domain, one.path, one.expires) == (".example.org", "/", None)


@pytest.mark.parametrize("source", [
    f'[{{"name": "a", "value": "{SECRET}"',                             # 沒複製完整
    f'[{{"name": "a", "cookie": "{SECRET}"}}]',                         # 欄位不對
    f'[{{"name": "a", "value": "{SECRET}", "expirationDate": "x"}}]',
    "[]", "just some text", "C:\\nowhere\\cookies.txt",
])
def test_unusable_cookies_raise_without_leaking(source):
    with pytest.raises(ValueError) as error:
        ct.load_user_cookies(source)
    assert SECRET not in str(error.value)


def test_header_string_and_netscape_still_work():
    assert [c.name for c in ct.load_user_cookies("a=1; b=2", "x.test")] == ["a", "b"]
    text = ct.to_netscape(ct.load_user_cookies("a=1", ".x.test"))
    assert ct.load_user_cookies(text)[0].domain == ".x.test"


def test_log_masks_pasted_content_but_shows_path(tmp_path):
    for source in (exported(), f"a={SECRET}", f"example.com\tTRUE\t/\tFALSE\t0\ta\t{SECRET}"):
        assert SECRET not in redact_options({"cookies": source})["cookies"]
    assert redact_options({"cookies": str(tmp_path / "c.txt")})["cookies"] == str(tmp_path / "c.txt")


# ---------------- 設定檔 ----------------
@windows
def test_config_encrypts_content_and_keeps_path(tmp_path):
    path = tmp_path / "config.json"
    config.save({"options": {"cookies": exported()}}, path)
    raw = path.read_text(encoding="utf-8")
    assert SECRET not in raw and "cookies_dpapi" in raw
    assert config.load(path)["options"]["cookies"] == exported()

    config.save({"options": {"cookies": r"C:\data\cookies.txt"}}, path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["options"]["cookies"] == r"C:\data\cookies.txt" and "cookies_dpapi" not in raw


@windows
def test_undecryptable_cookies_are_reported(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 2, "cookies_dpapi": "AAAA"}), encoding="utf-8")
    settings = config.load(path)
    assert "cookies" not in settings["options"] and "無法解密" in settings["cookies_problem"]


# ---------------- 介面 ----------------
def open_app(path):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui.app import App
    try:
        window = App(settings_path=path)
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    window.withdraw()
    return window


def entry_of(widget, variable):
    from streamdl_gui.widgets import LineEntry
    for child in widget.winfo_children():
        if isinstance(child, LineEntry) and str(child.value) == str(variable):
            return child
        found = entry_of(child, variable)
        if found is not None:
            return found


def paste(box, text):
    box.clipboard_get = lambda: text        # 不動到系統剪貼簿
    box._on_paste()


@windows
def test_plaintext_in_old_config_is_rewritten_on_start(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 2, "options": {"cookies": f"a={SECRET}"}}), encoding="utf-8")
    window = open_app(path)
    try:
        assert window.vars["cookies"].get() == f"a={SECRET}"
        assert SECRET not in path.read_text(encoding="utf-8")
        assert entry_of(window, window.vars["cookies"]).get() == "已貼上 1 筆 cookies"
    finally:
        dispose(window)


def test_pasted_cookies_show_summary_only(tmp_path):
    window = open_app(tmp_path / "config.json")
    try:
        box = entry_of(window, window.vars["cookies"])
        paste(box, exported())
        assert box.get() == "已貼上 200 筆 cookies" and str(box["state"]) == "readonly"
        assert window.vars["cookies"].get() == exported()
        box._clear_summary()
        assert box.get() == "" and window.vars["cookies"].get() == "" and str(box["state"]) == "normal"
        paste(box, '"C:\\data\\cookies.json"')                  # 路徑照樣顯示
        assert box.get() == "C:\\data\\cookies.json" == window.vars["cookies"].get()
    finally:
        dispose(window)


def test_bad_cookies_are_explained_and_block_the_task(tmp_path, monkeypatch):
    window = open_app(tmp_path / "config.json")
    try:
        shown = []
        monkeypatch.setattr(window, "_message", lambda title, text, *a, **kw: shown.append(text))
        box = entry_of(window, window.vars["cookies"])
        paste(box, f'[{{"name": "a", "value": "{SECRET}"')
        assert box.get().startswith("無法使用：") and len(shown) == 1
        assert window.add_download("https://example.com/a.m3u8") is None
        assert len(shown) == 2 and all(SECRET not in text for text in shown)
        monkeypatch.undo()
    finally:
        dispose(window)


def test_other_entries_never_display_long_or_multiline_text(tmp_path):
    window = open_app(tmp_path / "config.json")
    try:
        box = entry_of(window, window.vars["proxy"])
        paste(box, "http://proxy.test:8080\nsecond line\n")
        assert box.get() == "http://proxy.test:8080" == window.vars["proxy"].get()
        long = "x" * 50000
        box.selection_range(0, "end")
        paste(box, long)
        assert len(box.get()) < 100 and window.vars["proxy"].get() == long
        window.vars["proxy"].set("a\nb")                        # 程式或設定檔帶入的值也一樣
        assert "\n" not in box.get()
    finally:
        dispose(window)


def test_url_field_takes_the_url_out_of_pasted_text(tmp_path):
    window = open_app(tmp_path / "config.json")
    try:
        window.open_add()
        url = [w for w in _entries(window.add_window) if w.paste.__name__ == "_url_paste"][0]
        paste(url, "看這個\nhttps://example.com/live.m3u8?a=1\n謝謝")
        assert url.get() == "https://example.com/live.m3u8?a=1" == url.value.get()
        long = "https://example.com/a.m3u8?sig=" + "f" * 5000
        url.selection_range(0, "end")
        paste(url, long)
        assert len(url.get()) < 100 and url.value.get() == long
    finally:
        dispose(window)


def _entries(widget):
    from streamdl_gui.widgets import LineEntry
    for child in widget.winfo_children():
        if isinstance(child, LineEntry):
            yield child
        yield from _entries(child)
