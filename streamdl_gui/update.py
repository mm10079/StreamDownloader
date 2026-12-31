"""程式本身的更新：只從本專案的 GitHub Releases 下載

1. fetch_latest()：查詢最新版本（只讀）
2. download()：使用者按下按鈕後下載到「程式.exe.new」，大小、SHA-256 與檔頭都相符才保留
3. apply()：所有任務結束後，目前的 exe 改名為 .old、.new 改為原名並啟動；任何一步失敗都還原
"""
import hashlib
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import httpx

REPO = "mm10079/StreamDownloader"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE_URL = f"https://github.com/{REPO}/releases"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
ASSET_NAME = "StreamDownloaderGUI.exe"


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    notes: str
    page_url: str
    asset_url: str = ""
    size: int = 0
    sha256: str = ""
    published: str = ""      # 發布日期（本地時區，YYYY-MM-DD）

    @property
    def verifiable(self) -> bool:
        return bool(self.asset_url and self.size and self.sha256)


def parse_version(text: str) -> Optional[tuple[int, int, int]]:
    parts = (text or "").strip().lstrip("vV").split(".")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts + ["0"] * (3 - len(parts)))


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return a is not None and b is not None and a > b


def local_date(text) -> str:
    """GitHub 的 UTC 時間 → 本地日期；讀不出來回傳空字串"""
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone().date().isoformat()
    except (ValueError, OverflowError, OSError):
        return ""


def _client(proxy: Optional[str]) -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=30, proxy=proxy or None,
                        headers={"User-Agent": "StreamDownloader-updater"})


def fetch_latest(proxy: Optional[str] = None, client: Optional[httpx.Client] = None) -> Release:
    own = client is None
    client = client or _client(proxy)
    try:
        response = client.get(API_URL, headers={"Accept": "application/vnd.github+json"})
        response.raise_for_status()
        data = response.json()
        version = str(data["tag_name"]).lstrip("vV")
        if parse_version(version) is None:
            raise UpdateError(f"無法辨識的版本號：{data['tag_name']}")
        release = Release(version=version, notes=str(data.get("body") or ""), page_url=PAGE_URL,
                          published=local_date(data.get("published_at")))
        for asset in data.get("assets") or []:
            url, digest = str(asset.get("browser_download_url") or ""), str(asset.get("digest") or "")
            if asset.get("name") == ASSET_NAME and url.startswith(DOWNLOAD_PREFIX):
                release.asset_url, release.size = url, int(asset.get("size") or 0)
                release.sha256 = digest.removeprefix("sha256:").lower() if digest.startswith("sha256:") else ""
        return release
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as e:
        raise UpdateError(f"無法取得最新版本：{type(e).__name__}: {e}") from e
    finally:
        if own:
            client.close()


def running_exe() -> Optional[Path]:
    """可以自我替換的執行檔；以原始碼或 pip 安裝執行時為 None（只能前往下載頁面）"""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return Path(sys.executable)
    return None


def _sibling(exe: Path, suffix: str) -> Path:
    return exe.with_name(exe.name + suffix)


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            sha.update(block)
    return sha.hexdigest()


def verify(path: Path, release: Release) -> None:
    if path.stat().st_size != release.size:
        raise UpdateError(f"下載不完整（{path.stat().st_size} / {release.size} bytes）")
    if _digest(path) != release.sha256:
        raise UpdateError("檔案驗證失敗（SHA-256 不符）")
    with open(path, "rb") as f:
        if f.read(2) != b"MZ":
            raise UpdateError("下載的檔案不是 Windows 執行檔")


def download(release: Release, exe: Path, progress: Callable[[int, int], None] = lambda done, total: None,
             proxy: Optional[str] = None, client: Optional[httpx.Client] = None) -> Path:
    """下載並驗證，成功回傳 .new 的路徑；失敗時不留下任何檔案，原本的程式不動"""
    if not release.verifiable:
        raise UpdateError("這個版本沒有可驗證的下載檔")
    if not release.asset_url.startswith(DOWNLOAD_PREFIX):
        raise UpdateError("下載網址不是本專案的 GitHub Releases")
    part, new = _sibling(exe, ".new.part"), _sibling(exe, ".new")
    own = client is None
    client = client or _client(proxy)
    try:
        with client.stream("GET", release.asset_url) as response:
            response.raise_for_status()
            if response.url.scheme != "https":
                raise UpdateError("下載被導向非 HTTPS 的網址")
            done = 0
            with open(part, "wb") as f:
                for block in response.iter_bytes():
                    done += len(block)
                    if done > release.size:
                        raise UpdateError("下載的內容比預期大")
                    f.write(block)
                    progress(done, release.size)
        verify(part, release)
        os.replace(part, new)
        return new
    except (httpx.HTTPError, OSError) as e:
        raise UpdateError(f"下載失敗：{type(e).__name__}: {e}") from e
    finally:
        part.unlink(missing_ok=True)
        if own:
            client.close()


def apply(release: Release, exe: Path, launch: Callable = subprocess.Popen) -> None:
    """替換執行檔並啟動新版；呼叫端成功後應立即結束程式"""
    new, old = _sibling(exe, ".new"), _sibling(exe, ".old")
    try:
        verify(new, release)
        old.unlink(missing_ok=True)
        os.replace(exe, old)        # 執行中的 exe 可以改名，不能覆寫
    except OSError as e:
        raise UpdateError(f"無法替換程式：{e}") from e
    try:
        os.replace(new, exe)
    except OSError as e:
        os.replace(old, exe)
        raise UpdateError(f"無法替換程式：{e}") from e
    try:
        # onefile 的 exe 啟動另一個 exe 時，要讓它重新解壓縮自己的檔案
        launch([str(exe)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)
    except OSError as e:
        os.replace(exe, new)
        os.replace(old, exe)
        raise UpdateError(f"無法啟動新版，已還原：{e}") from e


def cleanup(exe: Path, attempts: int = 40) -> None:
    """啟動時刪除上次更新留下的檔案（舊版行程結束前 .old 仍被占用，稍後重試）"""
    for suffix in (".new.part", ".new", ".old"):
        for _ in range(attempts):
            try:
                _sibling(exe, suffix).unlink(missing_ok=True)
                break
            except OSError:
                time.sleep(0.25)
