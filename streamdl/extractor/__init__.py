import importlib
import pkgutil
import sys
import threading
from pathlib import Path
from typing import Iterable, Optional, Union

from ._extractor import ExtractContext, ExtractorConfig, InfoExtractor

_ALL_EXTRACTORS: list[InfoExtractor] = []
LOAD_ERRORS: dict[str, str] = {}
# GUI 佇列會在多個執行緒同時下載：清單載入完成前，其他執行緒不可讀到只載入一部分的清單
_LOAD_LOCK = threading.RLock()


def _register_module(module) -> None:
    for attr in vars(module).values():
        if (isinstance(attr, type) and issubclass(attr, InfoExtractor) and attr is not InfoExtractor
                and attr.__module__ == module.__name__ and attr.config.enable):
            _ALL_EXTRACTORS.append(attr())


def _walk_and_load(package_path: str, package_name: str) -> None:
    """遞迴掃描套件，收集啟用中的 InfoExtractor 子類別"""
    for _, module_name, is_pkg in pkgutil.iter_modules([package_path]):
        full_name = f"{package_name}.{module_name}"
        try:
            module = importlib.import_module(full_name)
        except (Exception, SystemExit) as e:      # 單一網站模組壞掉不影響其他網站
            LOAD_ERRORS[full_name] = f"{type(e).__name__}: {e}"
            continue
        if is_pkg:
            _walk_and_load(module.__path__[0], full_name)
        _register_module(module)


_LOADED_PLUGIN_ROOTS: set[str] = set()


def _load_external_plugins(root: Path) -> list[str]:
    """載入外掛資料夾第一層名稱以 streamdl_ 開頭的套件，回傳失敗原因"""
    errors: list[str] = []
    root_text = str(root.resolve())
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    for item in pkgutil.iter_modules([root_text]):
        if not item.ispkg or not item.name.startswith("streamdl_"):
            continue
        try:
            module = importlib.import_module(item.name)
            _register_module(module)
            _walk_and_load(module.__path__[0], module.__name__)
        except (Exception, SystemExit) as e:
            LOAD_ERRORS[item.name] = f"{type(e).__name__}: {e}"
            errors.append(f"外掛 {item.name} 載入失敗：{LOAD_ERRORS[item.name]}")
    return errors


def load_plugins(dirs: Iterable[Union[str, Path]]) -> list[str]:
    """從指定的外掛資料夾載入提取器（同一資料夾只載入一次），回傳無法載入的原因。

    外掛只由呼叫端明確指定（CLI --plugins、API plugins=…），不會自動搜尋任何位置；
    載入後在本行程中持續有效。"""
    with _LOAD_LOCK:
        load_extractors()
        errors: list[str] = []
        for item in dirs:
            root = Path(item).expanduser()
            if not root.is_dir():
                errors.append(f"找不到外掛資料夾：{root}")
                continue
            key = str(root.resolve()).casefold()
            if key in _LOADED_PLUGIN_ROOTS:
                continue
            _LOADED_PLUGIN_ROOTS.add(key)
            errors.extend(_load_external_plugins(root))
        _ALL_EXTRACTORS.sort(key=lambda e: e.config.priority)
        return errors


def load_extractors() -> list[InfoExtractor]:
    """目前可用的提取器（依 priority 排序的副本）"""
    with _LOAD_LOCK:
        if not _ALL_EXTRACTORS:
            from . import adapters
            _walk_and_load(adapters.__path__[0], adapters.__name__)
            _ALL_EXTRACTORS.sort(key=lambda e: e.config.priority)
        return list(_ALL_EXTRACTORS)


def find_extractor(url: str) -> Optional[InfoExtractor]:
    for extractor in load_extractors():
        if extractor.match(url):
            return extractor
    return None


__all__ = ["InfoExtractor", "ExtractorConfig", "ExtractContext", "load_extractors", "load_plugins", "find_extractor", "LOAD_ERRORS"]
