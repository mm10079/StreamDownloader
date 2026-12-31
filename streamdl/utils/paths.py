import os
import re
import html
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

_ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def long_path(path) -> str:
    """Windows 上加 \\\\?\\ 前綴的絕對路徑：沒有開啟長路徑支援時，超過 260 字元的路徑只能這樣存取"""
    text = os.path.abspath(path)
    if sys.platform != "win32" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):     # 網路路徑 \\\\server\\share
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def path_exists(path) -> bool:
    """長路徑也判斷得到的 exists()（一般的 exists() 會把它當成不存在）"""
    try:
        os.stat(long_path(path))
    except (OSError, ValueError):
        return False
    return True


def path_isdir(path) -> bool:
    try:
        return stat.S_ISDIR(os.stat(long_path(path)).st_mode)
    except (OSError, ValueError):
        return False


def sanitize_filename(name: str, max_length: int = 200) -> str:
    """轉成 Windows 合法檔名；斜線換成外觀相近的字元以保留原意"""
    name = html.unescape(name or "")
    name = name.replace("\t", " ").replace("\n", " ").replace("/", "⧸").replace("\\", "⧹")
    name = _ILLEGAL.sub("_", name).strip().rstrip(" .")
    if name.upper() in _RESERVED:
        name = f"_{name}"
    return name[:max_length] or "media"


_MAGIC = ((bytes.fromhex("ffd8ff"), ".jpg"), (bytes.fromhex("89504e47"), ".png"), (b"GIF8", ".gif"),
          (b"<svg", ".svg"), (b"<?xml", ".svg"))


def sniff_extension(path: Path) -> str:
    """依檔案開頭判斷圖片副檔名；無法判斷時回傳 .bin"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return ".bin"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:12] in (b"ftypavif", b"ftypavis"):
        return ".avif"
    return next((ext for magic, ext in _MAGIC if head.startswith(magic)), ".bin")


def url_basename(url: str) -> str:
    """網址最後一段的檔名（不含 query）"""
    return Path(urlsplit(url).path).name


class StreamPaths:
    """單一串流的資料夾結構

    output_dir/
    ├── {title}.{ext}                最終檔案
    └── backup/{title}/
        ├── playlists/               原始播放清單備份
        ├── fragments/               原始片段、金鑰、init、media.m3u8
        ├── decrypted/               (decrypt 選項) 解密後的片段與 media.m3u8
        ├── store.json               片段下載狀態，斷點續傳用
        └── {sub}/                   (sub) 分軌時各軌的資料夾，結構同上
                                     例：HLS 有獨立音訊軌時為 video/、audio/，最上層只放主播放清單
    """

    def __init__(self, output_dir: Path, title: str, sub: str = ""):
        self.title = sanitize_filename(title)
        self.output_dir = Path(output_dir)
        self.backup = self.output_dir / "backup" / self.title
        if sub:
            self.backup = self.backup / sub
        self.playlists = self.backup / "playlists"
        self.fragments = self.backup / "fragments"
        self.decrypted = self.backup / "decrypted"
        self.store = self.backup / "store.json"

    def final(self, ext: str) -> Path:
        return self.output_dir / f"{self.title}.{ext.lstrip('.')}"

    def ensure(self, decrypted: bool = False) -> "StreamPaths":
        for p in (self.playlists, self.fragments):
            p.mkdir(parents=True, exist_ok=True)
        if decrypted:
            self.decrypted.mkdir(parents=True, exist_ok=True)
        return self


APP_DIR_NAME = "StreamDownloader"


def documents_dir() -> Path:
    """使用者的「文件」資料夾；Windows 以系統 API 取得實際位置（被移到其他磁碟或 OneDrive 時跟著移動）"""
    import sys
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            from uuid import UUID

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", wintypes.BYTE * 8)]

            guid = GUID.from_buffer_copy(UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}").bytes_le)  # FOLDERID_Documents
            path_ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path_ptr)) == 0:
                try:
                    return Path(path_ptr.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path_ptr)
        except Exception:
            pass
    return Path.home() / "Documents"


def app_data_dir() -> Path:
    """使用者看得到的程式資料夾：文件\\StreamDownloader（GUI 設定檔、記錄檔）"""
    return documents_dir() / APP_DIR_NAME


def default_log_dir() -> Path:
    return app_data_dir() / "logs"
