"""ZIP 外掛包：驗證、安裝、停用、刪除、打包。任何步驟都不匯入（執行）外掛的程式碼

外掛包是一個 ZIP，根目錄只有：
    plugin.json          {"format": 1, "id": "example", "name": "範例網站", "version": "1.0.0",
                          "package": "streamdl_example", "min_version": "0.6.0", "max_version": ""}
    streamdl_example/    Python 套件（含 __init__.py），與 CLI --plugins 使用的套件相同
    README*、LICENSE*    可有可無

安裝後放在「plugins/{識別碼}/」，該資料夾就是一般的外掛資料夾，由 streamdl.extractor.load_plugins 載入。

打包現有的套件：
    python -m streamdl_gui.plugins pack 資料夾/streamdl_example --name 範例網站 --version 1.0.0
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from streamdl import __version__
from streamdl.utils.paths import long_path, path_exists, path_isdir

from .update import parse_version

MANIFEST = "plugin.json"
DISABLED = "disabled"               # 安裝資料夾中有這個檔案時不載入
FORMAT = 1
MAX_ARCHIVE = 20 * 1024 * 1024      # ZIP 檔本身
MAX_UNPACKED = 50 * 1024 * 1024     # 解開後合計
MAX_ENTRIES = 500
MAX_NAME = 150                      # ZIP 內單一路徑長度
MAX_MANIFEST = 64 * 1024
_ID = re.compile(r"[a-z][a-z0-9_-]{1,39}")
_PACKAGE = re.compile(r"streamdl_[a-z0-9_]{1,40}")
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)
_EXTRA = re.compile(r"(README|LICENSE|CHANGELOG)[\w.-]*", re.IGNORECASE)


class PluginError(Exception):
    pass


@dataclass
class Info:
    id: str
    name: str
    version: str
    package: str
    min_version: str = ""
    max_version: str = ""

    @property
    def requirement(self) -> str:
        if self.min_version and self.max_version:
            return f"{self.min_version} ～ {self.max_version}"
        if self.min_version:
            return f"{self.min_version} 以上"
        return f"{self.max_version} 以下" if self.max_version else "不限"

    @property
    def compatible(self) -> bool:
        current = parse_version(__version__)
        low, high = parse_version(self.min_version), parse_version(self.max_version)
        return (low is None or current >= low) and (high is None or current <= high)


@dataclass
class Archive:
    info: Info
    files: dict[str, bytes] = field(repr=False, default_factory=dict)
    digest: str = ""        # ZIP 的 SHA-256

    @property
    def size(self) -> int:
        return sum(map(len, self.files.values()))


@dataclass
class Installed:
    id: str
    path: Path
    info: Optional[Info] = None
    error: str = ""         # plugin.json 或套件讀不到時的原因
    enabled: bool = True

    @property
    def loadable(self) -> bool:
        return self.enabled and self.info is not None and self.info.compatible


def parse_manifest(data: bytes) -> Info:
    if len(data) > MAX_MANIFEST:
        raise PluginError(f"{MANIFEST} 太大")
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError) as e:
        raise PluginError(f"{MANIFEST} 不是有效的 UTF-8 JSON") from e
    if not isinstance(value, dict):
        raise PluginError(f"{MANIFEST} 必須是 JSON 物件")
    if value.get("format") != FORMAT:
        raise PluginError(f"不支援的外掛包格式（format 必須是 {FORMAT}）")

    def text(key: str, required: bool = True) -> str:
        item = value.get(key, "")
        if not isinstance(item, str) or (required and not item.strip()):
            raise PluginError(f"{MANIFEST} 缺少或格式錯誤的欄位：{key}")
        return item.strip()

    info = Info(text("id"), text("name"), text("version"), text("package"),
                text("min_version", False), text("max_version", False))
    if not _ID.fullmatch(info.id) or _RESERVED.fullmatch(info.id):
        raise PluginError("id 只能用小寫英文開頭的 2–40 個小寫英文、數字、- 或 _")
    if len(info.name) > 60 or not info.name.isprintable():
        raise PluginError("name 最多 60 個字，不可含控制字元")
    if not _PACKAGE.fullmatch(info.package) or info.package == "streamdl_gui":
        raise PluginError("package 必須是 streamdl_ 開頭的小寫套件名稱（不可為 streamdl_gui）")
    for key in ("version", "min_version", "max_version"):
        item = getattr(info, key)
        if (item or key == "version") and (len(item) > 20 or parse_version(item) is None):
            raise PluginError(f"{key} 必須是版本號（例如 1.2.0）")
    return info


def _check_name(name: str) -> list[str]:
    """拒絕可能寫到外掛資料夾以外、或在 Windows 上指向別處的路徑"""
    parts = name.rstrip("/").split("/")
    if (len(name) > MAX_NAME or "\\" in name or not all(parts)
            or any(p in (".", "..") or p[-1] in ". " or _RESERVED.fullmatch(p)
                   or any(c in '<>:"|?*' or ord(c) < 32 for c in p) for p in parts)):
        raise PluginError(f"ZIP 內含不允許的路徑：{name[:80]!r}")
    return parts


def read_archive(path) -> Archive:
    """讀取並驗證外掛包；全部內容讀進記憶體，安裝時寫出的就是這裡檢查過的內容"""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_ARCHIVE + 1)
    except OSError as e:
        raise PluginError(f"無法讀取檔案：{e}") from e
    if len(raw) > MAX_ARCHIVE:
        raise PluginError(f"ZIP 超過 {MAX_ARCHIVE // 1024 // 1024} MB")
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise PluginError(f"ZIP 內超過 {MAX_ENTRIES} 個項目")
            for entry in entries:
                # 用原始名稱檢查：zipfile 會自行把 \ 換成 /、截掉 NUL 之後的內容
                _check_name(entry.orig_filename)
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise PluginError(f"ZIP 內不可有連結：{entry.filename}")
                if entry.flag_bits & 0x1:
                    raise PluginError("不支援加密的 ZIP")
                if entry.is_dir():
                    continue
                key = entry.filename.casefold()
                if key in seen:
                    raise PluginError(f"ZIP 內有重複的檔名：{entry.filename}")
                seen.add(key)
                with archive.open(entry) as source:      # 依實際讀到的量計算，不相信標頭宣告的大小
                    data = source.read(MAX_UNPACKED - total + 1)
                total += len(data)
                if total > MAX_UNPACKED:
                    raise PluginError(f"解開後超過 {MAX_UNPACKED // 1024 // 1024} MB")
                files[entry.filename] = data
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, ValueError, OSError) as e:
        raise PluginError(f"不是有效的 ZIP 或已損毀：{e}") from e
    if any("/".join(k.split("/")[:i]) in seen for k in seen for i in range(1, len(k.split("/")))):
        raise PluginError("ZIP 內同一個名稱同時是檔案和資料夾")
    if MANIFEST not in files:
        raise PluginError(f"ZIP 根目錄缺少 {MANIFEST}")
    info = parse_manifest(files[MANIFEST])
    if f"{info.package}/__init__.py" not in files:
        raise PluginError(f"缺少 {info.package}/__init__.py")
    for name in files:
        if name != MANIFEST and not name.startswith(info.package + "/") and not _EXTRA.fullmatch(name):
            raise PluginError(f"ZIP 根目錄只能有 {MANIFEST}、{info.package}/ 和說明檔，多了：{name}")
    return Archive(info, files, hashlib.sha256(raw).hexdigest())


def _inspect(path: Path) -> Installed:
    item = Installed(path.name, path, enabled=not path_exists(path / DISABLED))
    try:
        with open(long_path(path / MANIFEST), "rb") as f:
            info = parse_manifest(f.read(MAX_MANIFEST + 1))
        if info.id != path.name:
            raise PluginError("識別碼與資料夾名稱不同")
        if not path_exists(path / info.package / "__init__.py"):
            raise PluginError(f"缺少 {info.package}/__init__.py")
        item.info = info
    except (OSError, PluginError) as e:
        item.error = str(e)
    return item


def installed(root) -> list[Installed]:
    try:
        folders = sorted(p for p in Path(root).iterdir() if _ID.fullmatch(p.name) and path_isdir(p))
    except OSError:
        return []
    return [_inspect(p) for p in folders]


def check_conflict(root, info: Info) -> Optional[Info]:
    """套件名稱已被其他外掛使用時拋出 PluginError；回傳同識別碼的現有版本（即更新）"""
    current = None
    for item in installed(root):
        if item.id == info.id:
            current = item.info
        elif item.info is not None and item.info.package == info.package:
            raise PluginError(f"套件名稱 {info.package} 已被外掛「{item.info.name}」（{item.id}）使用")
    return current


def install(root, archive: Archive) -> Path:
    """安裝或更新。先完整寫到暫存資料夾再換上；任何一步失敗都保留原本的版本"""
    root, info = Path(root), archive.info
    if not info.compatible:
        raise PluginError(f"需要程式版本 {info.requirement}，目前是 {__version__}")
    check_conflict(root, info)
    target, staging, old = root / info.id, root / f".new-{info.id}", root / f".old-{info.id}"
    try:
        _delete(staging)
        _delete(old)
        for name, data in archive.files.items():
            path = staging.joinpath(*name.split("/"))
            os.makedirs(long_path(path.parent), exist_ok=True)
            with open(long_path(path), "wb") as f:
                f.write(data)
        if path_exists(target / DISABLED):      # 更新時沿用停用狀態
            open(long_path(staging / DISABLED), "wb").close()
        existed = path_exists(target)
        if existed:
            os.rename(long_path(target), long_path(old))
        try:
            os.rename(long_path(staging), long_path(target))
        except OSError:
            if existed:
                os.rename(long_path(old), long_path(target))
            raise
    except OSError as e:
        shutil.rmtree(long_path(staging), ignore_errors=True)
        raise PluginError(f"安裝失敗，原本的版本沒有變動：{e}") from e
    shutil.rmtree(long_path(old), ignore_errors=True)
    return target


def _delete(path: Path) -> None:
    if path_exists(path):
        shutil.rmtree(long_path(path))


def _folder(root, plugin_id: str) -> Path:
    path = Path(root) / plugin_id
    if not _ID.fullmatch(plugin_id) or not path_isdir(path):
        raise PluginError(f"找不到外掛：{plugin_id}")
    return path


def set_enabled(root, plugin_id: str, enabled: bool) -> None:
    marker = _folder(root, plugin_id) / DISABLED
    try:
        if enabled:
            if path_exists(marker):
                os.remove(long_path(marker))
        else:
            open(long_path(marker), "wb").close()
    except OSError as e:
        raise PluginError(f"無法變更：{e}") from e


def remove(root, plugin_id: str) -> None:
    path, trash = _folder(root, plugin_id), Path(root) / f".trash-{plugin_id}"
    try:
        _delete(trash)
        os.rename(long_path(path), long_path(trash))    # 先改名：刪到一半失敗也不會留下半套外掛
    except OSError as e:
        raise PluginError(f"無法刪除：{e}") from e
    shutil.rmtree(long_path(trash), ignore_errors=True)


def cleanup(root) -> None:
    """清掉上次沒做完的暫存資料夾；更新中途當掉時把舊版本放回去"""
    root = Path(root)
    try:
        leftovers = [p for p in root.iterdir() if p.name.startswith((".new-", ".old-", ".trash-"))]
    except OSError:
        return
    for path in leftovers:
        target = root / path.name.split("-", 1)[1]
        if path.name.startswith(".old-") and not path_exists(target):
            try:
                os.rename(long_path(path), long_path(target))
            except OSError:
                pass
        else:
            shutil.rmtree(long_path(path), ignore_errors=True)


def pack(package, output=None, *, plugin_id: str = "", name: str = "", version: str = "1.0.0",
         min_version: str = __version__, max_version: str = "") -> Path:
    """把一個 streamdl_* 套件資料夾打包成外掛包（略過 __pycache__）"""
    package = Path(package).resolve()
    if not (package / "__init__.py").is_file():
        raise PluginError(f"不是 Python 套件資料夾（缺少 __init__.py）：{package}")
    plugin_id = plugin_id or package.name.removeprefix("streamdl_").replace("_", "-")
    manifest = {"format": FORMAT, "id": plugin_id, "name": name or plugin_id, "version": version,
                "package": package.name, "min_version": min_version, "max_version": max_version}
    data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    parse_manifest(data)
    output = Path(output or f"{plugin_id}-{version}.zip").resolve()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST, data)
        for path in sorted(package.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                archive.write(path, f"{package.name}/{path.relative_to(package).as_posix()}")
    read_archive(output)        # 打包結果要能通過匯入時的檢查
    return output


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m streamdl_gui.plugins", description="StreamDownloader 外掛包工具")
    command = parser.add_subparsers(dest="command", required=True).add_parser("pack", help="打包 streamdl_* 套件")
    command.add_argument("package", help="套件資料夾（streamdl_ 開頭）")
    command.add_argument("-o", "--output", help="輸出的 ZIP（預設 識別碼-版本.zip）")
    command.add_argument("--id", default="", help="識別碼（預設由套件名稱推得）")
    command.add_argument("--name", default="", help="顯示名稱")
    command.add_argument("--version", default="1.0.0")
    command.add_argument("--min-version", default=__version__, help="最低程式版本（預設目前版本）")
    command.add_argument("--max-version", default="", help="最高程式版本（預設不限）")
    args = parser.parse_args(argv)
    try:
        output = pack(args.package, args.output, plugin_id=args.id, name=args.name, version=args.version,
                      min_version=args.min_version, max_version=args.max_version)
    except (PluginError, OSError) as e:
        parser.exit(1, f"打包失敗：{e}\n")
    print(output)


if __name__ == "__main__":
    main()
