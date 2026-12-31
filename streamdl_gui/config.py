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

from streamdl.utils.paths import app_data_dir, documents_dir  # noqa: F401（documents_dir 供外部使用）

from . import unlock
from .tasks import DEFAULT_LIMIT, MAX_LIMIT
from .theme import DEFAULT_THEME, THEMES

CONFIG_NAME = "config.json"
CONFIG_VERSION = 1

# 不寫入設定檔的選項：密碼（安全）、網址（每次不同）
NEVER_SAVE = {"password", "url", "accounts"}


def default_ui() -> dict[str, Any]:
    """介面本身的設定（不屬於下載選項）"""
    return {"theme": DEFAULT_THEME, "max_tasks": DEFAULT_LIMIT, "check_updates": True, "skip_version": "", "player": ""}


def _clean_ui(value: Any) -> dict[str, Any]:
    """型別或範圍不對的值使用預設值"""
    ui = default_ui()
    if not isinstance(value, dict):
        return ui
    if value.get("theme") in THEMES:
        ui["theme"] = value["theme"]
    if type(value.get("max_tasks")) is int and 1 <= value["max_tasks"] <= MAX_LIMIT:
        ui["max_tasks"] = value["max_tasks"]
    if isinstance(value.get("check_updates"), bool):
        ui["check_updates"] = value["check_updates"]
    if isinstance(value.get("player"), str):
        ui["player"] = value["player"]
    if isinstance(value.get("skip_version"), str):
        ui["skip_version"] = value["skip_version"]
    return ui


def app_dir() -> Path:
    return app_data_dir()


def config_path() -> Path:
    return app_dir() / CONFIG_NAME


def default_settings() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "options": {"output": str(app_dir() / "downloads")},
        "window": {},
        "ui": default_ui(),
        "credentials": {},
        "accounts": {},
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
    settings["ui"] = _clean_ui(data.get("ui"))
    settings["credentials"] = _clean_credentials(data.get("credentials"))
    settings["accounts"] = _clean_accounts(data.get("accounts"))
    if isinstance(data.get("unlocked"), list):
        settings["unlocked"] = unlock.known(data["unlocked"])
    return settings


def _clean_credentials(value: Any) -> dict[str, str]:
    """只保留加密後的密碼"""
    if isinstance(value, dict) and isinstance(value.get("password_dpapi"), str) and value["password_dpapi"]:
        return {"password_dpapi": value["password_dpapi"]}
    return {}


def _clean_accounts(value: Any) -> dict[str, dict[str, str]]:
    """{網站: {"account", "password_dpapi"}}；明文密碼一律捨棄"""
    result = {}
    for site, entry in (value.items() if isinstance(value, dict) else ()):
        if not isinstance(entry, dict) or not isinstance(entry.get("account"), str) or not entry["account"]:
            continue
        result[site] = {"account": entry["account"], **_clean_credentials(entry)}
    return result


def save(settings: dict[str, Any], path: Optional[Path] = None) -> Path:
    """寫入設定（先寫暫存檔再取代，寫到一半當機也不會留下壞檔）"""
    path = path or config_path()
    data = {
        "version": CONFIG_VERSION,
        "options": {k: v for k, v in settings.get("options", {}).items() if k not in NEVER_SAVE},
        "window": settings.get("window", {}),
        "ui": _clean_ui(settings.get("ui")),
    }
    credentials = _clean_credentials(settings.get("credentials"))
    if credentials:
        data["credentials"] = credentials
    accounts = _clean_accounts(settings.get("accounts"))
    if accounts:
        data["accounts"] = accounts
    unlocked = unlock.known(settings.get("unlocked") or [])
    if unlocked:
        data["unlocked"] = unlocked
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path
