"""GUI 設定檔：存放在使用者的「文件」資料夾（像單機遊戲存檔一樣），方便找到、備份或刪除

    Windows：文件\\StreamDownloader\\config.json（「文件」被移到其他磁碟或 OneDrive 時跟著移動）
    其他系統：~/Documents/StreamDownloader/config.json

密碼：預設不儲存。使用者勾選「記住密碼」時，只寫入以 Windows DPAPI 加密後的內容
（credentials.password_dpapi，見 secret.py）；明文密碼一律不寫入。
cookies：檔案路徑照原樣寫在 options.cookies；貼上的內容比照密碼，只寫 DPAPI 加密後的 cookies_dpapi。
"""
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from streamdl.session.cookies import is_cookie_path
from streamdl.utils.paths import app_data_dir, documents_dir  # noqa: F401（documents_dir 供外部使用）

from . import secret, unlock
from .tasks import DEFAULT_LIMIT, MAX_LIMIT
from .theme import DEFAULT_THEME, THEMES

CONFIG_NAME = "config.json"
CONFIG_VERSION = 2      # 2：預設輸出資料夾改為程式所在位置的 downloads
START_DIR = Path.cwd()      # 從原始碼執行時的預設位置；啟動時記下（系統的選檔視窗可能改變工作目錄）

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


def program_output() -> Path:
    """打包版：exe 旁的 downloads；從原始碼執行：啟動時工作目錄的 downloads"""
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else START_DIR
    return base / "downloads"


def legacy_output() -> Path:
    """0.6.0 的預設位置；程式所在位置不能寫入時仍使用它"""
    return app_dir() / "downloads"


def writable(folder: Path) -> bool:
    """能否在 folder（尚未建立時為上層）寫入。不用 tempfile：Windows 權限不足時它會重試很久"""
    target = folder if folder.is_dir() else folder.parent
    probe = target / f".write-test-{uuid4().hex}"
    try:
        probe.open("xb").close()
        probe.unlink()
        return True
    except OSError:
        return False


def default_output() -> Path:
    preferred = program_output()
    return preferred if writable(preferred) else legacy_output()


def same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def default_settings() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "options": {"output": str(default_output())},
        "window": {},
        "ui": default_ui(),
        "credentials": {},
        "accounts": {},
        "unlocked": [],
        "cookies_problem": "",   # 讀取設定時 cookies 無法還原或無法加密的原因（不寫入）
        "cookies_plaintext": False,  # 舊設定檔有明文 cookies，需要立刻改寫（不寫入）
        "output_notice": "",     # 已提示過「無法寫入」的資料夾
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
        options = {k: v for k, v in options.items() if k not in NEVER_SAVE}
        output = options.get("output")
        old = data.get("version", 1) == 1      # 舊版一律把預設值寫進設定檔：等於舊預設就改用新預設
        if not isinstance(output, str) or not output.strip() or (old and same_path(output, legacy_output())):
            options.pop("output", None)
        settings["options"].update(options)
        cookies = options.get("cookies")
        if isinstance(cookies, str) and cookies and not is_cookie_path(cookies):
            settings["cookies_plaintext"] = True
    token = data.get("cookies_dpapi")
    if isinstance(token, str) and token:
        content = secret.decrypt(token)
        if content is None:
            settings["cookies_problem"] = "已儲存的 cookies 無法解密（可能是別台電腦或其他使用者的設定），請重新貼上"
        else:
            settings["options"]["cookies"] = content
    if isinstance(data.get("output_notice"), str):
        settings["output_notice"] = data["output_notice"]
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
    output = data["options"].get("output")
    if not output or same_path(output, default_output()):
        data["options"].pop("output", None)     # 預設值不寫入：移動 exe 後預設跟著走
    cookies = data["options"].get("cookies")
    if cookies and not is_cookie_path(str(cookies)):      # 貼上的內容：不可明文寫入
        del data["options"]["cookies"]
        try:
            data["cookies_dpapi"] = secret.encrypt(str(cookies))
        except (OSError, RuntimeError) as e:
            settings["cookies_problem"] = f"cookies 無法加密，這次不儲存：{e}"
    if settings.get("output_notice"):
        data["output_notice"] = settings["output_notice"]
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
