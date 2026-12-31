"""任務檔案的刪除（移到資源回收筒）與移動：只處理呼叫端列出的項目，不自行擴大範圍"""
import errno
import os
import shutil
import sys
from pathlib import Path
from typing import Iterable

from streamdl.utils.paths import long_path, path_exists, path_isdir

MAX_PATH = 259      # SHFileOperation 不支援更長的路徑


class FileError(Exception):
    pass


def top_level(paths: Iterable) -> list[Path]:
    """存在的項目；已包含在另一個資料夾項目中的不重複列出"""
    found = sorted({Path(p) for p in paths if path_exists(p)}, key=lambda p: len(p.parts))
    result: list[Path] = []
    for path in found:
        if not any(parent in path.parents for parent in result):
            result.append(path)
    return sorted(result)


def within(path, base) -> bool:
    path, base = Path(os.path.abspath(path)), Path(os.path.abspath(base))
    return base in path.parents


def prune(dirs: Iterable) -> None:
    """移除下載時建立、現在已經空了的資料夾"""
    for folder in sorted({Path(d) for d in dirs}, key=lambda p: len(p.parts), reverse=True):
        try:
            os.rmdir(long_path(folder))     # 只有空資料夾會成功
        except OSError:
            pass


def _too_long(path: Path) -> bool:
    if len(str(path)) > MAX_PATH:
        return True
    if path_isdir(path):
        base = long_path(path)
        extra = len(base) - len(str(path))      # 前綴不算在長度內
        for root, dirs, names in os.walk(base):
            if any(len(os.path.join(root, n)) - extra > MAX_PATH for n in dirs + names):
                return True
    return False


def recycle(paths: Iterable) -> None:
    """移到資源回收筒。無法回收時不會直接永久刪除（拋出 FileError，或由 Windows 再次詢問）"""
    items = top_level(os.path.abspath(p) for p in paths)
    if not items:
        return
    if sys.platform != "win32":
        raise FileError("此系統不支援移到資源回收筒，請手動刪除")
    long = [p for p in items if _too_long(p)]
    if long:
        raise FileError(f"路徑超過 {MAX_PATH} 字元，無法移到資源回收筒，請手動刪除：{long[0]}")
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    # pFrom 是以 NUL 分隔、雙 NUL 結尾的清單
    buffer = ctypes.create_unicode_buffer("\0".join(map(str, items)) + "\0")
    # FO_DELETE；ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI | WANTNUKEWARNING（要永久刪除時一定先詢問）
    op = SHFILEOPSTRUCTW(None, 3, ctypes.cast(buffer, wintypes.LPCWSTR), None,
                         0x40 | 0x10 | 0x4 | 0x400 | 0x4000, False, None, None)
    ctypes.windll.ole32.CoInitialize(None)
    try:
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    finally:
        ctypes.windll.ole32.CoUninitialize()
    left = [p for p in items if path_exists(p)]
    if code or op.fAnyOperationsAborted or left:
        raise FileError(f"無法移到資源回收筒（代碼 {code}），尚未刪除：{left[0] if left else items[0]}")


def plan_move(paths: Iterable, source, destination) -> list[tuple[Path, Path]]:
    """[(原位置, 新位置)]，保留相對於輸出資料夾的結構。目的地已有同名項目時拋出 FileError"""
    source, destination = Path(os.path.abspath(source)), Path(os.path.abspath(destination))
    items = [p for p in top_level(os.path.abspath(p) for p in paths) if within(p, source)]
    pairs = [(p, destination / p.relative_to(source)) for p in items]
    for old, new in pairs:
        if within(new, old) or new == old:
            raise FileError(f"不能移到自己裡面：{new}")
        if path_exists(new):
            raise FileError(f"目的地已有同名項目，沒有移動任何檔案：{new}")
    return pairs


def move(pairs: list[tuple[Path, Path]]) -> None:
    """全部成功才算完成。同一磁碟以改名移動；跨磁碟先全部複製，成功後才刪除原檔。
    任何一步失敗都還原，原檔保留"""
    renamed: list[tuple[Path, Path]] = []
    copied: list[tuple[Path, Path]] = []
    try:
        for old, new in pairs:
            if path_exists(new):
                raise FileError(f"目的地已有同名項目：{new}")
            os.makedirs(long_path(new.parent), exist_ok=True)
            try:
                os.rename(long_path(old), long_path(new))
                renamed.append((old, new))
            except OSError as e:
                if e.errno != errno.EXDEV and getattr(e, "winerror", None) != 17:
                    raise
                copied.append((old, new))       # 先記錄：複製到一半失敗也要清掉
                _copy(old, new)
    except (OSError, shutil.Error, FileError) as e:
        for old, new in copied:
            _remove(new)        # 只會是本次複製出來的內容（開始前確認過不存在）
        for old, new in reversed(renamed):
            os.rename(long_path(new), long_path(old))
        raise FileError(f"移動失敗，原檔保留：{e}") from e
    for old, _ in copied:
        _remove(old)


def _copy(old: Path, new: Path) -> None:
    if path_isdir(old):
        shutil.copytree(long_path(old), long_path(new))
    else:
        shutil.copy2(long_path(old), long_path(new))


def _remove(path: Path) -> None:
    if path_isdir(path):
        shutil.rmtree(long_path(path), ignore_errors=True)
    else:
        try:
            os.remove(long_path(path))
        except OSError:
            pass
