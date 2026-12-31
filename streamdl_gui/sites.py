"""目前實際載入的適配器（含外掛）：支援列表與帳號清單都由這裡取得"""
from dataclasses import dataclass, field
from pathlib import Path

from streamdl.extractor import LOAD_ERRORS, InfoExtractor, load_extractors, load_plugins

# 不屬於特定網站、由下載器本身提供的支援
DEFAULT_ADAPTERS = ("direct", "browser")
NO_LOGIN, LOGIN, BUILTIN = "不需登入", "需要登入", "下載器預設支援"
SECTIONS = (NO_LOGIN, LOGIN, BUILTIN)


@dataclass
class Site:
    name: str           # 提取器名稱（帳號以它區分）
    title: str
    url_types: str
    login: bool
    plugin: bool
    adapter: str = ""       # 支援頁的分組：宣告的適配器，否則自己的名稱
    pattern: str = ""       # valid_url_regex
    custom_match: bool = False      # 自己改寫了 match()：無法只靠正則判斷比對範圍
    login_optional: bool = False    # 可登入但非必要
    limitations: tuple[str, ...] = ()      # 已知限制

    @property
    def requires_login(self) -> bool:
        return self.login and not self.login_optional


@dataclass
class Group:
    key: str
    title: str = ""
    items: list[Site] = field(default_factory=list)     # 依比對順序
    notes: list[str] = field(default_factory=list)      # 與 items 對應：改寫原功能時實際使用哪一個

    @property
    def login(self) -> bool:
        return any(s.requires_login for s in self.items)

    @property
    def section(self) -> str:
        return BUILTIN if self.key in DEFAULT_ADAPTERS else LOGIN if self.login else NO_LOGIN

    @property
    def origins(self) -> list[str]:
        return [label for label, plugin in (("原生", False), ("外掛", True)) if any(s.plugin is plugin for s in self.items)]


def group(found: list[Site]) -> list[Group]:
    """把同一適配器的項目併在一起（只影響顯示）。found 必須是比對順序"""
    groups: dict[str, Group] = {}
    for site in found:
        groups.setdefault(site.adapter or site.name, Group(site.adapter or site.name)).items.append(site)
    for entry in groups.values():
        entry.title = next((s.title for s in entry.items if not s.plugin and s.name == entry.key),
                           entry.items[0].title)
        entry.notes = _notes(entry.items)
    return list(groups.values())


def _notes(items: list[Site]) -> list[str]:
    """同名或比對同一組網址的項目：依比對順序說明誰會被使用"""
    notes = [""] * len(items)
    for i, later in enumerate(items):
        for j, first in enumerate(items[:i]):
            same_pattern = bool(first.pattern) and first.pattern == later.pattern
            if not (same_pattern or first.name == later.name):
                continue
            label = "外掛" if first.plugin else "原生"
            if same_pattern and not (first.custom_match or later.custom_match):
                notes[i] = f"目前不會使用：相同網址由{label}的「{first.title}」處理"
                notes[j] = notes[j] or "目前實際使用"
            else:
                notes[i] = f"網址重疊時不使用，由{label}的「{first.title}」優先處理"
                notes[j] = notes[j] or "網址重疊時優先使用"
            break
    return notes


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
            adapter=config.adapter,
            pattern=config.valid_url_regex or "",
            custom_match=type(extractor).match is not InfoExtractor.match,
            login_optional=config.login_optional,
            limitations=tuple(config.limitations),
        ))
    return sites, {**errors, **LOAD_ERRORS}
