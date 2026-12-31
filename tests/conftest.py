import pytest


@pytest.fixture(autouse=True)
def _isolated_log_dir(tmp_path_factory, monkeypatch):
    """記錄檔預設寫在使用者的「文件」資料夾：測試一律改到暫存資料夾"""
    folder = tmp_path_factory.mktemp("logs")
    monkeypatch.setattr("streamdl.utils.paths.default_log_dir", lambda: folder)
    try:
        import streamdl_gui.app as gui_app
        monkeypatch.setattr(gui_app, "default_log_dir", lambda: folder)
    except Exception:       # 沒有 tkinter 的環境
        pass
    try:        # GUI 的預設輸出資料夾跟著啟動位置：不可寫進專案目錄
        import streamdl_gui.config as gui_config
        monkeypatch.setattr(gui_config, "START_DIR", tmp_path_factory.mktemp("start"))
    except Exception:
        pass
    return folder
