"""預覽播放：依下載器回報的片段組出播放清單，由本機服務提供給 mpv / VLC（不依賴畫面元件）

- 播放清單只往後追加：依序列到第一個還沒下載完的片段為止，下載失敗的片段不列入（跳過缺口）
- 本機服務只綁定 127.0.0.1，網址帶隨機 token，只提供清單列出的檔案；網址中不含實際路徑
- 不寫任何記錄（網址中有 token，清單中有金鑰檔位置）
"""
import http.server
import math
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from streamdl.utils.paths import long_path, path_exists

MIN_SEGMENTS = 3        # 下載中至少要有這麼多片段才開始播（VLC 太早開始會缺畫面）
CHUNK = 1024 * 1024
PLAYER_HELP = ("找不到 mpv 或 VLC。請先自行安裝其中一個：\n\n"
               "mpv（建議，下載中的直播可以從頭看）：https://mpv.io/installation/\n"
               "VLC：https://www.videolan.org/vlc/\n\n"
               "免安裝版可以在「設定 → 一般 → 播放器」指定 mpv.exe 或 vlc.exe 的位置。")


class PreviewError(Exception):
    pass


# ================= 下載器回報的內容 =================
@dataclass
class Track:
    folder: str = ""
    target: float = 0.0
    segments: dict[int, dict] = field(default_factory=dict)

    def done(self) -> int:
        return sum(s["status"] == "done" for s in list(self.segments.values()))


@dataclass
class Stream:
    title: str
    kind: str = "hls"
    tracks: dict[str, Track] = field(default_factory=dict)
    output: str = ""        # 合併後（或單一檔案下載完成）的檔案


def record(streams: dict[str, Stream], event: dict) -> None:
    """處理 state 事件 stream / segments / output"""
    title = event.get("title") or ""
    if event["state"] == "stream":
        streams[title] = Stream(title, event.get("kind") or "")
        return
    stream = streams.setdefault(title, Stream(title))
    if event["state"] == "output":
        stream.output = event.get("path") or ""
        return
    track = stream.tracks.setdefault(event.get("track") or "main", Track())
    track.folder, track.target = event["folder"], max(track.target, event.get("target") or 0)
    for item in event["items"]:
        track.segments[item["key"]] = item


@dataclass
class Source:
    stream: Stream
    merged: bool        # True：播放合併檔

    @property
    def label(self) -> str:
        return self.stream.title


def sources(streams: dict[str, Stream], writing: bool) -> tuple[list[Source], str]:
    """(可以預覽的串流, 都不行時的原因)。writing：任務仍在下載"""
    found, reasons = [], []
    need = MIN_SEGMENTS if writing else 1
    for stream in list(streams.values()):
        if stream.output and path_exists(stream.output):
            found.append(Source(stream, True))
        elif stream.kind == "dash":
            reasons.append("DASH 合併完成後才能預覽")
        elif stream.kind == "file":
            reasons.append("單一檔案下載完成後才能預覽")
        elif any(s["method"] == "SAMPLE-AES" for t in list(stream.tracks.values()) for s in list(t.segments.values())):
            reasons.append("不支援 SAMPLE-AES 加密")
        elif not stream.tracks or any(t.done() < need for t in list(stream.tracks.values())):
            reasons.append(f"片段不足 {need} 段" if need > 1 else "沒有已下載的片段")
        elif not all(path_exists(t.folder) for t in list(stream.tracks.values())):
            reasons.append("片段檔案已不存在")
        else:
            found.append(Source(stream, False))
    return found, "" if found else (reasons[0] if reasons else "尚未開始下載")


# ================= 播放清單 =================
_SEGMENT_TYPES = {".ts", ".m4s", ".mp4", ".m4a", ".m4v", ".aac", ".mp3"}


class Playlist:
    """一條軌道的播放清單：已列出的內容不再變動，只往後追加"""

    def __init__(self, track: Track, prefix: str):
        self.track, self.prefix = track, prefix
        self.lines: list[str] = []
        self.files: dict[str, str] = {}     # {網址名稱: 實際路徑}
        self._names: dict[str, str] = {}
        self._last: Optional[int] = None
        self._key: tuple = ("", "", "")
        self._init = ""
        self.count = 0
        self.ended = False
        self._target = 0

    def _name(self, filename: str, suffix: str) -> str:
        """實際檔名換成流水號（不含標題或路徑）；副檔名用播放器認得的"""
        if filename not in self._names:
            name = f"{self.prefix}{len(self._names):06d}{suffix}"
            self._names[filename] = name
            self.files[name] = os.path.join(self.track.folder, filename)
        return self._names[filename]

    def text(self, finished: bool) -> str:
        if not self.ended:
            self._extend(finished)
        self._target = self._target or math.ceil(max(
            [self.track.target] + [s["duration"] for s in list(self.track.segments.values())] + [1]))
        head = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{self._target}",
                "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT"]
        return "\n".join(head + self.lines + (["#EXT-X-ENDLIST"] if self.ended else [])) + "\n"

    def _extend(self, finished: bool) -> None:
        segments = self.track.segments
        for key in sorted(list(segments)):
            if self._last is not None and key <= self._last:
                continue
            seg = segments[key]
            if seg["status"] == "done":
                self._append(seg)
            elif seg["status"] != "failed" and not finished:
                break       # 還在下載：之後的片段先不列，清單才能只往後追加
            self._last = key
        self.ended = finished

    def _append(self, seg: dict) -> None:
        if seg["discontinuity"]:
            self.lines.append("#EXT-X-DISCONTINUITY")
        suffix = Path(seg["file"]).suffix.lower()
        if suffix not in _SEGMENT_TYPES:
            suffix = ".m4s" if seg["init"] else ".ts"
        if seg["init"] and seg["init"] != self._init:
            self.lines.append(f'#EXT-X-MAP:URI="{self._name(seg["init"], ".mp4")}"')
            self._init = seg["init"]
        key = (seg["method"], seg["key_file"], seg["iv"])
        if key != self._key:
            self.lines.append(f'#EXT-X-KEY:METHOD={key[0]},URI="{self._name(key[1], ".key")}",IV=0x{key[2]}'
                              if key[0] else "#EXT-X-KEY:METHOD=NONE")
            self._key = key
        self.lines += [f"#EXTINF:{seg['duration']:.3f},", self._name(seg["file"], suffix)]
        self.count += 1


_MASTER = ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="audio",DEFAULT=YES,AUTOSELECT=YES,'
           'URI="audio.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,AUDIO="a"\nvideo.m3u8\n')


class Content:
    """本機服務提供的內容"""

    def __init__(self, source: Source, finished: Callable[[], bool]):
        self.finished = finished
        self.playlists: dict[str, Playlist] = {}
        self.file: Optional[tuple[str, str]] = None     # (網址名稱, 實際路徑)
        self._lock = threading.Lock()
        stream = source.stream
        if source.merged:
            self.file = ("media" + Path(stream.output).suffix.lower(), stream.output)
            self.entry = self.file[0]
            return
        self.entry = "index.m3u8"
        audio = stream.tracks.get("audio")
        if audio is None:
            self.playlists["index.m3u8"] = Playlist(stream.tracks["main"], "v")
        else:
            self.playlists = {"video.m3u8": Playlist(stream.tracks["main"], "v"), "audio.m3u8": Playlist(audio, "a")}

    def playlist(self, name: str) -> Optional[str]:
        with self._lock:
            if name == "index.m3u8" and "video.m3u8" in self.playlists:
                return _MASTER
            found = self.playlists.get(name)
            return found.text(self.finished()) if found else None

    def path(self, name: str) -> Optional[str]:
        with self._lock:
            if self.file and name == self.file[0]:
                return self.file[1]
            return next((p.files[name] for p in self.playlists.values() if name in p.files), None)


# ================= 本機服務 =================
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


class _Handler(http.server.BaseHTTPRequestHandler):
    timeout = 15        # 播放器停止讀取時不要一直佔著檔案

    def log_message(self, *args) -> None:
        pass            # 網址中有 token，不記錄

    def do_HEAD(self) -> None:
        self._serve(body=False)

    def do_GET(self) -> None:
        self._serve(body=True)

    def _serve(self, body: bool) -> None:
        parts = self.path.split("?")[0].lstrip("/").split("/")
        if len(parts) != 2 or not secrets.compare_digest(parts[0].encode(), self.server.token.encode()):
            return self._status(404)
        content: Content = self.server.content
        text = content.playlist(parts[1])
        if text is not None:
            data = text.encode("utf-8")
            self._head(200, len(data), "application/vnd.apple.mpegurl")
            if body:
                self.wfile.write(data)
            return
        path = content.path(parts[1])
        if path is None:
            return self._status(404)
        path = long_path(path)
        try:
            size = os.stat(path).st_size
        except OSError:
            return self._status(404)
        start, end, status = 0, size - 1, 200
        wanted = _RANGE.fullmatch(self.headers.get("Range") or "")
        if wanted and any(wanted.groups()):
            first, last = wanted.groups()
            if first:
                start, end = int(first), min(int(last), size - 1) if last else size - 1
            else:
                start = max(size - int(last), 0)
            if start > end:
                return self._status(416)
            status = 206
        extra = {"Content-Range": f"bytes {start}-{end}/{size}"} if status == 206 else {}
        self._head(status, end - start + 1, "application/octet-stream", extra)
        while body and start <= end:
            # 每一塊都重新開啟、讀完即關：播放器暫停讀取時寫入會卡住，那段時間不可以佔著檔案
            try:
                with open(path, "rb") as f:
                    f.seek(start)
                    data = f.read(min(CHUNK, end - start + 1))
            except OSError:
                data = b""
            if not data:            # 傳到一半檔案被刪除
                self.close_connection = True
                return
            self.wfile.write(data)
            start += len(data)

    def _head(self, status: int, length: int, kind: str, extra: Optional[dict] = None) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": str(length), "Accept-Ranges": "bytes",
                            "Cache-Control": "no-store", **(extra or {})}.items():
            self.send_header(name, value)
        self.end_headers()

    def _status(self, status: int) -> None:
        self._head(status, 0, "text/plain")


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = False      # 關閉時等處理中的請求結束，之後才可以移動或刪除檔案
    block_on_close = True

    def handle_error(self, request, client_address) -> None:
        pass                    # 播放器關閉或跳轉時中斷連線是正常的


class Session:
    """一個播放器視窗和它專用的本機服務"""

    lost = False        # 已通知過：播放中的片段被刪除

    def __init__(self, source: Source, finished: Callable[[], bool]):
        self.source = source
        self.content = Content(source, finished)
        self.process: Optional[subprocess.Popen] = None
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.token = secrets.token_urlsafe(24)
        self.server.content = self.content
        self._thread = threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True)
        self._thread.start()

    def files_removed(self) -> bool:
        """片段預覽用的資料夾已經不在（下載完成後依設定刪除備份，或被手動刪除）"""
        return not self.source.merged and not all(
            path_exists(t.folder) for t in list(self.source.stream.tracks.values()))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/{self.server.token}/{self.content.entry}"

    def play(self, player: Path, kind: str, title: str, live: bool) -> None:
        self.process = launch(command(player, kind, self.url, title, live))

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def close(self) -> None:
        """結束播放器並停掉服務；返回時不再有任何檔案被讀取"""
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(3)
        if self.server is not None:
            server, self.server = self.server, None
            server.shutdown()
            server.server_close()


# ================= 播放器 =================
def player_kind(path) -> str:
    name = Path(path).name.lower()
    return "mpv" if name.startswith("mpv") else "vlc" if name.startswith("vlc") else ""


def _candidates(kind: str) -> list[str]:
    found = [shutil.which(f"{kind}.exe" if sys.platform == "win32" else kind)]
    if sys.platform != "win32":
        return found
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    home = os.environ.get("USERPROFILE") or ""
    if kind == "mpv":
        for root in filter(None, roots):
            found += [os.path.join(root, "mpv", "mpv.exe"), os.path.join(root, "Programs", "mpv", "mpv.exe")]
        found.append(os.path.join(home, "scoop", "apps", "mpv", "current", "mpv.exe"))
        return found
    import winreg
    for hive_key in (r"SOFTWARE\VideoLAN\VLC", r"SOFTWARE\WOW6432Node\VideoLAN\VLC"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, hive_key) as key:
                found.append(os.path.join(winreg.QueryValueEx(key, "InstallDir")[0], "vlc.exe"))
        except OSError:
            pass
    found += [os.path.join(root, "VideoLAN", "VLC", "vlc.exe") for root in filter(None, roots)]
    return found


def find_player(chosen: str = "") -> tuple[Path, str]:
    """(播放器, "mpv" 或 "vlc")。設定中指定的優先；否則先找 mpv 再找 VLC"""
    chosen = chosen.strip().strip('"')
    if chosen:
        path = Path(chosen)
        if not path.is_file():
            raise PreviewError(f"設定中指定的播放器不存在：{chosen}\n\n清空「設定 → 一般 → 播放器」可改為自動尋找。")
        if not player_kind(path):
            raise PreviewError(f"只支援 mpv 和 VLC，指定的檔案不是：{path.name}")
        return path, player_kind(path)
    for kind in ("mpv", "vlc"):
        for item in _candidates(kind):
            if item and os.path.isfile(item):
                return Path(item), kind
    raise PreviewError(PLAYER_HELP)


def command(player: Path, kind: str, url: str, title: str, live: bool) -> list[str]:
    """live：任務仍在下載（清單會增加）"""
    if kind == "mpv":
        args = [str(player), f"--force-media-title={title}", "--force-window=immediate", "--keep-open=yes",
                "--no-save-position-on-quit", "--no-resume-playback"]
        if live:    # 從頭播放，已播過的部分可以拖回去
            args += ["--demuxer-lavf-o=live_start_index=0", "--force-seekable=yes", "--cache=yes",
                     "--demuxer-max-back-bytes=1GiB"]
    else:           # 不沿用單一視窗（否則本程式啟動的行程立刻結束）、不寫入最近播放清單（網址有 token）
        args = [str(player), "--no-one-instance", "--no-playlist-enqueue", "--no-qt-recentplay",
                "--no-metadata-network-access", "--no-qt-privacy-ask", f"--meta-title={title}"]
    return [*args, url]


def launch(args: list[str]) -> subprocess.Popen:
    """啟動播放器。打包版要先還原 DLL 搜尋路徑，否則播放器會載入到 exe 內附的 DLL"""
    frozen = sys.platform == "win32" and getattr(sys, "frozen", False)
    if frozen:
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                cwd=str(Path(args[0]).parent))
    except OSError as e:
        raise PreviewError(f"無法啟動播放器：{e}") from e
    finally:
        if frozen:
            ctypes.windll.kernel32.SetDllDirectoryW(getattr(sys, "_MEIPASS", None))
