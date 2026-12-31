"""深色 / 淺色配色（集中定義）與 Windows 標題列

元件建立時從目前的配色字典取色；切換配色時整個畫面依同一份狀態重建，下載任務不受影響。
"""
import sys
import tkinter as tk

DARK = {
    "bg": "#14171c", "panel": "#1b1f26", "line": "#2e3540", "text": "#e8ebf0", "dim": "#a9b2bf",
    "accent": "#4c8dff", "on_accent": "#0b1220", "input": "#101318", "thumb": "#465061",
    "run": "#8fbaff", "run_bg": "#1d3a66", "live": "#c9adff", "live_bg": "#3d2b63",
    "wait": "#f4cd6a", "wait_bg": "#4a3a12", "dec": "#6fe0dc", "dec_bg": "#10474a",
    "mrg": "#7fe6bd", "mrg_bg": "#14423a", "done": "#8edc94", "done_bg": "#1d3f24",
    "err": "#ff9ea5", "err_bg": "#55232a", "stop": "#f7ad74", "stop_bg": "#4a2f1c",
    "queue": "#b9c2cf", "queue_bg": "#262c35",
}
LIGHT = {
    "bg": "#f7f9fc", "panel": "#ffffff", "line": "#cfd6e0", "text": "#17202e", "dim": "#4d596b",
    "accent": "#1d5fd1", "on_accent": "#ffffff", "input": "#ffffff", "thumb": "#aeb9c8",
    "run": "#0c3f99", "run_bg": "#cfe0ff", "live": "#4a2194", "live_bg": "#e2d6fb",
    "wait": "#6b4b00", "wait_bg": "#fbe9b7", "dec": "#075b58", "dec_bg": "#c4eeec",
    "mrg": "#0a5c3c", "mrg_bg": "#c8f0de", "done": "#1c5e24", "done_bg": "#d3efd3",
    "err": "#93121f", "err_bg": "#fbd5d8", "stop": "#86390a", "stop_bg": "#fbdec8",
    "queue": "#3f4a5a", "queue_bg": "#e7ebf1",
}
THEMES = {"dark": DARK, "light": LIGHT}
THEME_NAMES = {"dark": "深色", "light": "淺色"}
DEFAULT_THEME = "dark"


def palette(name: str) -> dict[str, str]:
    return THEMES.get(name, THEMES[DEFAULT_THEME])


def apply_titlebar(window: tk.Misc, dark: bool) -> bool:
    """Windows 10 1809 以後的深色標題列（DWM）；不支援時維持系統樣式並回傳 False"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        window.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetAncestor(window.winfo_id(), 2)       # GA_ROOT
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):      # DWMWA_USE_IMMERSIVE_DARK_MODE（19 為 20H1 以前的編號）
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), 4) == 0:
                active = user32.GetForegroundWindow() == hwnd
                user32.SendMessageW(hwnd, 0x86, int(not active), 0)     # WM_NCACTIVATE：立即重畫標題列
                user32.SendMessageW(hwnd, 0x86, int(active), 0)
                return True
    except Exception:
        pass
    return False
