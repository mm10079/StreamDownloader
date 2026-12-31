"""同一行程內多個下載同時進行時（GUI 佇列），避免兩個任務寫入同一組輸出檔案

鍵值是「輸出資料夾 / 標題」：備份資料夾、續傳狀態與最終檔案都由它決定。
同一個 owner（同一次下載）重複取得不算衝突，行為與單一下載時相同。
"""
import os
import threading
from pathlib import Path

_lock = threading.Lock()
_owners: dict[str, object] = {}


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def claim(path: Path, owner: object) -> bool:
    """取得寫入權；已被其他下載占用時回傳 False"""
    with _lock:
        return _owners.setdefault(_key(path), owner) is owner


def release(owner: object) -> None:
    with _lock:
        for key in [k for k, v in _owners.items() if v is owner]:
            del _owners[key]
