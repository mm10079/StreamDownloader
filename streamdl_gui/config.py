"""GUI 設定檔：存放在使用者的「文件」資料夾（像單機遊戲存檔一樣），方便找到、備份或刪除

    Windows：文件\\StreamDownloader\\config.json（「文件」被移到其他磁碟或 OneDrive 時跟著移動）
    其他系統：~/Documents/StreamDownloader/config.json

密碼：預設不儲存。使用者勾選「記住密碼」時，只寫入以 Windows DPAPI 加密後的內容
（credentials.password_dpapi，見 secret.py）；明文密碼一律不寫入。
"""
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

from . import unlock

APP_DIR_NAME = "StreamDownloader"
CONFIG_NAME = "config.json"
CONFIG_VERSION = 1

# 不寫入設定檔的選項：密碼（安全）、網址（每次不同）
NEVER_SAVE = {"password", "url"}


def documents_dir() -> Path:
    """使用者的「文件」資料夾；Windows 以系統 API 取得實際位置"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            from uuid import UUID

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", wintypes.BYTE * 8)]

            raw = UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}").bytes_le    # FOLDERID_Documents
            guid = GUID.from_buffer_copy(raw)
            path_ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path_ptr)) == 0:
                try:
                    return Path(path_ptr.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path_ptr)
        except Exception:
            pass
    return Path.home() / "Documents"


def app_dir() -> Path:
    return documents_dir() / APP_DIR_NAME


def config_path() -> Path:
    return app_dir() / CONFIG_NAME


def default_settings() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "options": {"output": str(app_dir() / "downloads")},
        "window": {},
        "credentials": {},
        "unlocked": [],
    }


def load(path: Optional[Path] = None) -> dict[str, Any]:
    """讀取設定；檔案不存在或損毀時回傳預設值（損毀的檔案改名為 .broken 保留）"""
    path = path or config_path()
    settings = default_settings()
    if not path.is_file():
        return settings
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("設定檔格式不是物件")
    except (OSError, ValueError):
        try:
            os.replace(path, path.with_suffix(path.suffix + ".broken"))
        except OSError:
            pass
        return settings
    options = data.get("options")
    if isinstance(options, dict):
        settings["options"].update({k: v for k, v in options.items() if k not in NEVER_SAVE})
    window = data.get("window")
    if isinstance(window, dict):
        settings["window"] = window
    settings["credentials"] = _clean_credentials(data.get("credentials"))
    if isinstance(data.get("unlocked"), list):
        settings["unlocked"] = unlock.known(data["unlocked"])
    return settings


def _clean_credentials(value: Any) -> dict[str, str]:
    """只保留加密後的密碼"""
    if isinstance(value, dict) and isinstance(value.get("password_dpapi"), str) and value["password_dpapi"]:
        return {"password_dpapi": value["password_dpapi"]}
    return {}


def save(settings: dict[str, Any], path: Optional[Path] = None) -> Path:
    """寫入設定（先寫暫存檔再取代，寫到一半當機也不會留下壞檔）"""
    path = path or config_path()
    data = {
        "version": CONFIG_VERSION,
        "options": {k: v for k, v in settings.get("options", {}).items() if k not in NEVER_SAVE},
        "window": settings.get("window", {}),
    }
    credentials = _clean_credentials(settings.get("credentials"))
    if credentials:
        data["credentials"] = credentials
    unlocked = unlock.known(settings.get("unlocked") or [])
    if unlocked:
        data["unlocked"] = unlocked
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path
