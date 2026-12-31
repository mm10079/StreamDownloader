"""簡易 GUI：設定檔、詢問處理器、背景執行緒、表單"""
import asyncio
import gc
import json
import queue
import time

import pytest

from streamdl.utils import log
from streamdl_gui import config, runner as runner_mod


def dispose(window) -> None:
    """在主執行緒銷毀視窗並回收 Tk 變數。

    Tk 的 Variable 若被其他執行緒（例如下載執行緒、事件迴圈）的垃圾回收釋放，
    Tcl 會拋出「main thread is not in main loop」，嚴重時整個行程直接結束、看不到測試結果。"""
    window.destroy()
    window.vars.clear()
    window.__dict__.clear()
    gc.collect()


# ---------------- 設定檔 ----------------
def test_config_defaults_when_missing(tmp_path):
    settings = config.load(tmp_path / "config.json")
    assert settings["options"]["output"].endswith("downloads")


def test_config_roundtrip_never_saves_password(tmp_path):
    path = tmp_path / "sub" / "config.json"
    config.save({"options": {"backfill": True, "password": "secret", "url": "https://x",
                             "account": "me"}, "window": {"geometry": "800x600"}}, path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "password" not in raw["options"] and "url" not in raw["options"]
    loaded = config.load(path)
    assert loaded["options"]["backfill"] is True and loaded["options"]["account"] == "me"
    assert loaded["window"]["geometry"] == "800x600"


def test_config_password_in_file_is_ignored(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"options": {"password": "x", "quality": 2}}), encoding="utf-8")
    assert config.load(path)["options"] == {**config.default_settings()["options"], "quality": 2}


def test_config_broken_file_is_kept_aside(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    assert config.load(path) == config.default_settings()
    assert (tmp_path / "config.json.broken").is_file()


def test_config_lives_in_documents():
    assert config.config_path().parent.name == "StreamDownloader"
    assert config.config_path().parent.parent == config.documents_dir()


# ---------------- log.ask 的處理器 ----------------
async def _with_handler(handler, coro_factory):
    tokens = (log.INTERACTIVE.set(True), log.ASK_HANDLER.set(handler))
    try:
        return await coro_factory()
    finally:
        log.INTERACTIVE.reset(tokens[0])
        log.ASK_HANDLER.reset(tokens[1])


def test_ask_handler_answers_text_and_secret():
    seen = []

    async def handler(req):
        seen.append(req)
        return " pw " if req.secret else None

    assert asyncio.run(_with_handler(handler, lambda: log.ask("密碼：", secret=True))) == "pw"
    assert asyncio.run(_with_handler(handler, lambda: log.ask("標題：", default="預設"))) == "預設"
    assert seen[0].secret and seen[0].prompt == "密碼："


def test_ask_handler_confirm_has_no_terminal_hint():
    seen = []

    async def handler(req):
        seen.append(req)
        return "n"

    assert asyncio.run(_with_handler(handler, lambda: log.confirm("下載這個串流？"))) is False
    assert seen[0].kind == "confirm" and seen[0].prompt == "下載這個串流？"


def test_ask_handler_returns_default_on_stop():
    async def handler(req):
        await asyncio.sleep(10)

    async def scenario():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        return await log.ask("按 Enter…", default="d", stop=stop)

    assert asyncio.run(_with_handler(handler, scenario)) == "d"


def test_ask_without_interactive_skips_handler():
    async def handler(req):
        raise AssertionError("不應被呼叫")

    async def scenario():
        token = log.ASK_HANDLER.set(handler)
        try:
            return await log.ask("x", default="d")
        finally:
            log.ASK_HANDLER.reset(token)

    token = log.INTERACTIVE.set(False)
    try:
        assert asyncio.run(scenario()) == "d"
    finally:
        log.INTERACTIVE.reset(token)


# ---------------- 背景執行緒 ----------------
def _drain(events, until, timeout=5.0):
    got, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = events.get(timeout=0.05)
        except queue.Empty:
            continue
        got.append(item)
        if item[0] == "ask":
            item[2].set_result("帳號A")
        if item[0] in until:
            return got
    raise AssertionError(f"逾時：{got}")


def test_runner_routes_events_and_asks(monkeypatch):
    async def fake_adownload(url, *, progress_hook, ask_handler, stop, **options):
        progress_hook({"type": "log", "level": "INFO", "message": "hi"})
        answer = await ask_handler(log.AskRequest("帳號："))
        return {"url": url, "answer": answer, "options": options}

    monkeypatch.setattr(runner_mod, "adownload", fake_adownload)
    events = queue.Queue()
    r = runner_mod.DownloadRunner("https://x/a.m3u8", {"backfill": True}, events)
    r.start()
    got = _drain(events, {"done"})
    assert [g[0] for g in got] == ["event", "ask", "done"]
    assert got[-1][1] == {"url": "https://x/a.m3u8", "answer": "帳號A", "options": {"backfill": True}}


def test_runner_soft_and_force_stop(monkeypatch):
    async def fake_adownload(url, *, progress_hook, ask_handler, stop, **options):
        await stop.wait()
        progress_hook({"type": "log", "level": "INFO", "message": "soft"})
        await asyncio.sleep(30)

    monkeypatch.setattr(runner_mod, "adownload", fake_adownload)
    events = queue.Queue()
    r = runner_mod.DownloadRunner("u", {}, events)
    r.start()
    while r.loop is None or r.task is None:
        time.sleep(0.01)
    r.soft_stop()
    assert _drain(events, {"event"})[-1][1]["message"] == "soft"
    r.force_stop()
    assert _drain(events, {"cancelled"})[-1][0] == "cancelled"
    r.thread.join(timeout=5)
    assert not r.is_alive()


# ---------------- 表單 ----------------
@pytest.fixture
def app(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui.app import App
    try:
        window = App(settings_path=tmp_path / "config.json")
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    window.withdraw()
    yield window
    monkeypatch.undo()          # 先還原測試換掉的方法，dispose 之後就無法還原
    dispose(window)


def test_form_defaults_build_valid_options(app):
    from streamdl.core.options import Options
    options = app.form_options()
    assert "password" not in options and "proxy" not in options
    Options(url="https://x/a.m3u8", **options)      # 不會因空白欄位而驗證失敗


def test_form_saves_without_password(app, tmp_path):
    app.unlocked.update({"backfill", "plugins"})
    app.vars["backfill"].set(True)
    app.vars["plugins"].set(r"D:\外掛")
    app.accounts["zaiko"] = {"account": "me", "password": "secret", "remember": False}
    assert app.form_options()["accounts"] == {"zaiko": {"account": "me", "password": "secret"}}
    app.save_settings()
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["options"]["backfill"] is True and raw["options"]["plugins"] == r"D:\外掛"
    assert "password" not in raw["options"] and "secret" not in json.dumps(raw)


# ---------------- 記住密碼（DPAPI 加密）----------------
from streamdl_gui import secret

needs_dpapi = pytest.mark.skipif(not secret.available(), reason="只有 Windows 支援 DPAPI")


@needs_dpapi
def test_secret_roundtrip_and_bad_input():
    token = secret.encrypt("密碼 p@ss")
    assert "p@ss" not in token and secret.decrypt(token) == "密碼 p@ss"
    assert secret.decrypt("AAAA") is None and secret.decrypt("not base64!") is None and secret.decrypt("") is None


def test_config_keeps_only_encrypted_credentials(tmp_path):
    path = tmp_path / "config.json"
    config.save({"options": {}, "credentials": {"password": "plain", "password_dpapi": "ENC"}}, path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["credentials"] == {"password_dpapi": "ENC"} and "plain" not in path.read_text(encoding="utf-8")
    config.save({"options": {}, "credentials": {"password": "plain"}}, path)
    assert "credentials" not in json.loads(path.read_text(encoding="utf-8"))


@needs_dpapi
def test_remember_password_roundtrip(tmp_path):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui.app import App
    path = tmp_path / "config.json"
    try:
        first = App(settings_path=path)
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    first.withdraw()
    first._set_account("zaiko", {"account": "me", "password": "my secret", "remember": True})
    first.save_settings()
    dispose(first)
    text = path.read_text(encoding="utf-8")
    assert "my secret" not in text and json.loads(text)["accounts"]["zaiko"]["password_dpapi"]

    second = App(settings_path=path)
    second.withdraw()
    assert second.accounts["zaiko"] == {"account": "me", "password": "my secret", "remember": True}
    second._set_account("zaiko", {**second.accounts["zaiko"], "remember": False})     # 取消勾選 → 刪除已儲存的密碼
    dispose(second)
    assert json.loads(path.read_text(encoding="utf-8"))["accounts"] == {"zaiko": {"account": "me"}}


@needs_dpapi
def test_undecryptable_password_is_dropped(tmp_path):
    tk = pytest.importorskip("tkinter")
    from streamdl_gui.app import App
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"options": {}, "credentials": {"password_dpapi": "AAAA"}}), encoding="utf-8")
    try:
        app = App(settings_path=path)
    except tk.TclError as e:
        pytest.skip(f"沒有可用的顯示環境：{e}")
    app.withdraw()
    assert app.legacy is None and app.accounts == {}
    dispose(app)


# ---------------- 除錯選項 ----------------
def test_cli_verbose_flags():
    from streamdl.cli import build_parser
    from streamdl.core.options import Options
    assert build_parser().parse_args(["-v", "u"]).verbose is True
    args = build_parser().parse_args(["--no-log-file", "--log-dir", "D:/logs", "u"])
    opts = Options(**vars(args))
    assert opts.verbose is False and opts.log_file is False and opts.log_dir == "D:/logs"
    assert Options().log_file is True


def test_gui_hides_debug_unless_verbose(app):
    def log_text():
        return app.log.get("1.0", "end")

    app._handle_event({"type": "log", "level": "DEBUG", "message": "除錯A"})
    assert "除錯A" not in log_text()
    app.vars["verbose"].set(True)
    app._handle_event({"type": "log", "level": "DEBUG", "message": "除錯B"})
    assert "除錯B" in log_text()
    options = app.form_options()
    assert options["verbose"] is True and options["log_file"] is True


# ---------------- 代碼解鎖 ----------------
# 測試不使用正式代碼（repo 公開）：以測試用代碼取代雜湊表
from streamdl_gui import unlock

TEST_CODE = "測試代碼"


@pytest.fixture
def test_codes(monkeypatch):
    monkeypatch.setattr(unlock, "_CODES", {unlock.code_hash(TEST_CODE): ("backfill", "plugins")})


def test_unlock_codes(test_codes):
    assert unlock.features_for(f"  {TEST_CODE} ") == ("backfill", "plugins")
    assert unlock.features_for("錯誤") == ()
    assert unlock.known(["backfill", "nope", 3, "plugins"]) == ["backfill", "plugins"]


def test_real_codes_are_hashes_only():
    assert set(unlock.FEATURES) == {"backfill", "plugins"}
    assert all(len(h) == 64 for h in unlock._CODES)
    assert {f for fs in unlock._CODES.values() for f in fs} == {"backfill", "plugins"}


def test_config_unlocked_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    config.save({"options": {}, "unlocked": ["plugins", "bogus"]}, path)
    assert json.loads(path.read_text(encoding="utf-8"))["unlocked"] == ["plugins"]
    assert config.load(path)["unlocked"] == ["plugins"]


def test_locked_features_hidden_and_forced_off(app):
    assert app.is_locked("backfill") and app.is_locked("plugins")
    assert not app.check_widgets["backfill"].winfo_manager()
    assert all(not w.winfo_manager() for w in app.plugin_widgets)
    app.vars["backfill"].set(True)              # 例如設定檔被手動改成 true
    app.vars["plugins"].set(r"D:\外掛")
    options = app.form_options()
    assert options["backfill"] is False and options["plugins"] == ""


def test_unlock_dialog_flow(app, test_codes, monkeypatch, tmp_path):
    answers = iter(["錯的", TEST_CODE])
    shown = []
    monkeypatch.setattr(app, "_ask_string", lambda *a, **k: next(answers))
    monkeypatch.setattr(app, "_message", lambda title, text, *a, **k: shown.append(text))
    app._unlock()
    assert shown[-1] == "代碼不正確" and app.is_locked("backfill")
    app._unlock()
    assert shown[-1].startswith("已解鎖") and not app.is_locked("backfill") and not app.is_locked("plugins")
    assert app.check_widgets["backfill"].winfo_manager() == "grid"
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["unlocked"] == ["backfill", "plugins"]
    app.vars["backfill"].set(True)
    assert app.form_options()["backfill"] is True
