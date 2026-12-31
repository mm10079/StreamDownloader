"""目前實際載入的適配器（含外掛）：支援列表與帳號清單都由這裡取得"""
from dataclasses import dataclass
from pathlib import Path

from streamdl.extractor import LOAD_ERRORS, load_extractors, load_plugins


@dataclass
class Site:
    name: str           # 提取器名稱（帳號以它區分）
    title: str
    url_types: str
    login: bool
    plugin: bool


def load(plugin_dirs="") -> tuple[list[Site], dict[str, str]]:
    """回傳 (適配器, {載入失敗的模組: 原因})。plugin_dirs：以分號分隔的字串或清單"""
    items = plugin_dirs.split(";") if isinstance(plugin_dirs, str) else plugin_dirs
    dirs = [Path(d.strip().strip('"')) for d in items if d.strip().strip('"')]
    errors = {}
    if dirs:
        for message in load_plugins(dirs):
            if "載入失敗" not in message:       # 載入失敗的模組另由 LOAD_ERRORS 列出
                errors[message] = ""
    sites = []
    for extractor in load_extractors():
        config = extractor.config
        sites.append(Site(
            name=config.name or type(extractor).__name__,
            title=config.display_name or config.name or type(extractor).__name__,
            url_types="、".join(config.url_types) or config.description or config.valid_url_regex or "未提供說明",
            login=config.need_auth,
            plugin=not type(extractor).__module__.startswith("streamdl.extractor."),
        ))
    return sites, {**errors, **LOAD_ERRORS}
