import time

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
    return folder


def _retry_tk_startup(attempts: int = 5) -> None:
    """Windows 的 Tcl/Tk 偶爾讀不到自己的啟動檔（檔案其實存在），GUI 測試會因此被當成沒有顯示環境而略過。

    只重試這種錯誤；真的沒有顯示環境時照常拋出。
    """
    try:
        import tkinter
    except ImportError:
        return
    original = tkinter.Tk.__init__

    def init(self, *args, **kwargs):
        for left in range(attempts - 1, -1, -1):
            try:
                return original(self, *args, **kwargs)
            except tkinter.TclError as e:
                if not left or "Can't find a usable" not in str(e):
                    raise
                time.sleep(0.1)

    tkinter.Tk.__init__ = init


_retry_tk_startup()
