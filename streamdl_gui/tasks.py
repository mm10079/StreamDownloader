"""下載佇列：任務狀態與排程（不依賴畫面元件）

一個網址是一個任務、清單中的一列。每個任務有自己的背景執行緒（DownloadRunner）與事件佇列，
停止或失敗只影響自己。同時進行的任務超過上限時排隊。
"""
import itertools
import json
import os
import queue
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from streamdl.utils.paths import StreamPaths, long_path

from . import preview

QUEUED, PREPARING, WAITING, DOWNLOADING, LIVE = "queued", "preparing", "waiting", "downloading", "live"
DECRYPTING, MERGING, STOPPING, BROWSER = "decrypting", "merging", "stopping", "browser"
STOPPED, FAILED, DONE = "stopped", "failed", "done"
CHOOSING = "choosing"

# 狀態 → (顯示名稱, 配色)
STATES = {
    QUEUED: ("排隊中", "queue"), PREPARING: ("準備中", "queue"), WAITING: ("等待開播", "wait"),
    DOWNLOADING: ("下載中", "run"), LIVE: ("直播中", "live"), DECRYPTING: ("解密中", "dec"),
    MERGING: ("合併中", "mrg"), STOPPING: ("停止中", "stop"), BROWSER: ("瀏覽器開啟中", "done"),
    CHOOSING: ("等待選擇畫質", "wait"),
    STOPPED: ("已停止", "stop"), FAILED: ("未完成", "err"), DONE: ("完成", "done"),
}
FINISHED = (STOPPED, FAILED, DONE)
DEFAULT_LIMIT, MAX_LIMIT = 3, 10
DEFAULT_TITLE = "media"

EXTRACTOR_NAMES = {"direct": "串流網址", "browser": "瀏覽器捕捉", "zan-live": "ZAN-LIVE", "singular-live": "SINGULAR LIVE",
                   "zaiko": "zaiko", "twitter-space": "Twitter Space",
                   "twitcasting": "TwitCasting"}
_DEFAULT_NAMED = re.compile(rf"{DEFAULT_TITLE}( \(\d+\))?")
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def url_from_text(text: str) -> str:
    """剪貼簿內容中的第一個網址；沒有時為空字串"""
    match = _URL.search(text or "")
    return match.group(0) if match else ""


class DuplicateTask(Exception):
    pass


@dataclass
class Task:
    id: int
    url: str
    overrides: dict[str, Any] = field(default_factory=dict)     # 只套用到這個任務：title、output、quality
    state: str = QUEUED
    title: str = ""                 # 解析後由網站提供的標題
    extractor: str = ""
    message: str = ""               # 失敗原因等
    output_dir: Optional[Path] = None
    stop_level: int = 0             # 1：停止追蹤並收尾；2：強制中斷
    runner: Any = None
    events: "queue.Queue[tuple]" = field(default_factory=queue.Queue)
    progress: dict[int, dict] = field(default_factory=dict)
    linger_future: Any = None       # 下載結束後等待使用者關閉瀏覽器
    lingering: bool = False
    choosing: int = 0               # 正在等待選擇畫質的串流數
    # 檔案位置（移動 / 刪除任務用）；續傳時沿用
    base: Optional[Path] = None     # 輸出資料夾（以下路徑都在它裡面）
    used: set = field(default_factory=set)          # 續傳資料
    created: set = field(default_factory=set)       # 確定由這個任務產生的項目
    created_dirs: set = field(default_factory=set)  # 下載時建立的上層資料夾
    pending_move: Optional[Path] = None             # 下載結束後移到這裡
    pending_delete: Optional[bool] = None           # 停止後移除任務；True：連同檔案
    busy_files: bool = False        # 正在移動 / 刪除檔案
    streams: dict = field(default_factory=dict)     # 預覽用：下載器回報的串流與片段

    @property
    def file_title(self) -> str:
        """網站提供的標題；沒有時是使用者指定或預設的檔名"""
        return self.title or self.overrides.get("title") or DEFAULT_TITLE

    @property
    def name(self) -> str:
        if not _DEFAULT_NAMED.fullmatch(self.file_title):
            return self.file_title
        if not self.url:
            return "瀏覽器捕捉"
        parts = urlsplit(self.url)
        return (f"{parts.netloc}{parts.path}" or self.url)[:200]

    @property
    def running(self) -> bool:
        return self.runner is not None

    @property
    def locked(self) -> bool:
        """正在移動或刪除：不可重試、移除或啟動"""
        return self.busy_files or self.pending_delete is not None

    @property
    def writing(self) -> bool:
        """下載中（檔案可能正在寫入）；只剩瀏覽器開著時不算"""
        return self.running and not self.lingering

    def reset(self) -> None:
        self.state, self.message, self.stop_level = QUEUED, "", 0
        self.progress.clear()
        self.events = queue.Queue()
        self.linger_future, self.lingering, self.choosing = None, False, 0

    # ---------------- 事件 ----------------
    def handle_event(self, event: dict[str, Any]) -> None:
        if event["type"] == "state":
            state = event.get("state")
            if state == "job":
                self.title, self.extractor = event.get("title") or "", event.get("extractor") or ""
            elif state == "waiting" and not self._active_items():
                self._set(WAITING)
            elif state == "downloading" and self.state == PREPARING:
                self._set(DOWNLOADING)
            elif state == "files":
                self.used.update(event.get("used") or [])
                self.created.update(event.get("created") or [])
                self.created_dirs.update(event.get("dirs") or [])
            elif state in ("stream", "segments", "output"):
                preview.record(self.streams, event)
            elif state == "choosing":
                self.choosing += 1
                self._set(CHOOSING)
            elif state == "chosen":
                self.choosing = max(self.choosing - 1, 0)
                if not self.choosing and self.state == CHOOSING:
                    self._set(PREPARING)
            elif state == "lingering":
                self.lingering = True
                self._set(BROWSER)
        elif event["type"] == "progress":
            self.progress[event["id"]] = event
            if self.choosing:       # 另一個串流仍在等待選擇：狀態保持提示
                return
            stages = {e.get("stage") for e in self._active_items()}
            for stage, state in (("live", LIVE), ("download", DOWNLOADING), ("decrypt", DECRYPTING),
                                 ("concat", MERGING), ("merge", MERGING)):
                if stage in stages:
                    self._set(state)
                    break

    def _set(self, state: str) -> None:
        if not self.stop_level and self.state not in FINISHED:
            self.state = state

    def _active_items(self) -> list[dict]:
        return [e for e in self.progress.values() if e["status"] in ("started", "running")]

    def finish(self, kind: str, payload: Any = None) -> None:
        """背景執行緒結束：kind 為 done（payload 是 DownloadResult）/ cancelled / failed"""
        self.runner, self.linger_future, self.lingering, self.choosing = None, None, False, 0
        if kind == "done":
            self.output_dir = payload.output_dir or self.output_dir
            if getattr(payload, "cancelled", False):
                self.state, self.message = STOPPED, payload.error or "已取消"
                return
            if payload.ok:
                self.state, self.message = DONE, ""
                return
            reasons = [payload.error] if payload.error else [
                f"{s.title}：{s.error or f'{len(s.failed)} 個片段失敗'}" for s in payload.streams if not s.ok]
            self.message = "；".join(reasons) or "部分項目未完成"
            self.state = STOPPED if self.stop_level else FAILED
        elif kind == "cancelled":
            self.state, self.message = STOPPED, "已下載的片段會保留，可續傳"
        else:
            self.state, self.message = FAILED, str(payload)

    # ---------------- 顯示 ----------------
    def summary(self) -> tuple[float, str]:
        """(整列填充比例 0~1, 進度文字)"""
        items = list(self.progress.values())
        active = self._active_items()
        groups = (("live", "download"), ("decrypt",), ("concat", "merge"))
        group = next((g for g in groups if any(e.get("stage") in g for e in active)), None)
        if group is None:       # 沒有進行中的階段：顯示下載進度
            group = next((g for g in groups if any(e.get("stage") in g for e in items)), None)
        chosen = [e for e in items if group and e.get("stage") in group]
        done = sum(e.get("completed") or 0 for e in chosen)
        total = sum(e.get("total") or 0 for e in chosen)
        ratio = min(done / total, 1.0) if total else 0.0
        percent = f"（{ratio:.0%}）"
        if self.state == DONE:
            return 1.0, f"片段 {done:,.0f} / {total:,.0f}" if group and "download" in group else "100%"
        if not chosen or self.state in (QUEUED, WAITING):
            return 0.0, "—"
        if self.state == LIVE:
            return 1.0, f"已下載 {done:,.0f} 片段"
        if "merge" in group and any(e.get("stage") == "merge" for e in chosen):
            return ratio, f"{_clock(done)} / {_clock(total)}{percent}"
        if "decrypt" in group:
            return ratio, f"{_size(done)} / {_size(total)}{percent}"
        return ratio, f"片段 {done:,.0f} / {total:,.0f}{percent}"

    def detail(self) -> str:
        if self.pending_delete is not None:
            return "停止中，完成後移除" + ("並刪除檔案" if self.pending_delete else "任務")
        if self.busy_files:
            return "正在移動檔案…"
        if self.pending_move is not None:
            return f"結束後移到 {self.pending_move}"
        if self.message:
            return self.message
        if self.state == QUEUED:
            return "前面的任務結束後開始"
        parts = [EXTRACTOR_NAMES.get(self.extractor, self.extractor)] if self.extractor else []
        if self.url and _DEFAULT_NAMED.fullmatch(self.file_title):
            parts.append(f"檔名 {self.file_title}")
        streams = len({e["id"] for e in self.progress.values() if e.get("stage") in ("live", "download")})
        if streams > 1:
            parts.append(f"{streams} 個串流")
        if self.state == LIVE:
            parts.append("直播持續追蹤，沒有總長度")
        elif self.state == STOPPING:
            parts.append("等待進行中的下載完成並合併")
        return "・".join(parts) or self.url[:200] or "請在開啟的瀏覽器中前往播放頁面"


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def _base(output) -> Path:
    return Path(os.path.abspath(output or "downloads"))


# ---------------- 同名輸出 ----------------
def _stream_identity(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}".casefold()      # 簽章等查詢參數每次不同


def _used_on_disk(output: Path, title: str, url: str) -> bool:
    """備份資料夾中已有另一個來源的續傳資料"""
    backup = StreamPaths(output, title).backup
    root = Path(long_path(backup))      # 標題很長時一般路徑讀不到
    stores = [root / "store.json", *root.glob("*/store.json")]
    sources = []
    for store in stores:
        try:
            sources.append(json.loads(store.read_text(encoding="utf-8")).get("source_url") or "")
        except (OSError, ValueError, AttributeError):
            continue
    return bool(sources) and all(_stream_identity(s) != _stream_identity(url) for s in sources)


class TaskQueue:
    def __init__(self, start_runner: Callable[[Task], Any], limit: int = DEFAULT_LIMIT):
        """start_runner(task)：建立並啟動下載執行緒（事件寫入 task.events）；失敗時拋出例外"""
        self.start_runner = start_runner
        self.tasks: list[Task] = []
        self._ids = itertools.count(1)
        self.limit = limit

    @property
    def limit(self) -> int:
        return self._limit

    @limit.setter
    def limit(self, value: int) -> None:
        self._limit = max(1, min(int(value), MAX_LIMIT))     # 調低時不中斷進行中的任務

    def get(self, task_id: int) -> Optional[Task]:
        return next((t for t in self.tasks if t.id == task_id), None)

    def active(self) -> list[Task]:
        """占用名額的任務（下載結束、只剩瀏覽器開著的不算）"""
        return [t for t in self.tasks if t.running and not t.lingering]

    def busy(self) -> bool:
        return any(t.running or t.locked or t.state == QUEUED for t in self.tasks)

    def unique_title(self, url: str, title: str, output: str) -> str:
        """串流網址的預設標題都是 media：不同來源不可寫進同一個備份資料夾"""
        def key(value) -> str:
            return os.path.normcase(os.path.abspath(value or "downloads"))

        taken = {t.overrides.get("title", DEFAULT_TITLE).casefold() for t in self.tasks
                 if t.url != url and key(t.overrides.get("output")) == key(output)}
        for n in itertools.count(1):
            candidate = title if n == 1 else f"{title} ({n})"
            if candidate.casefold() in taken:
                continue
            if url and title == DEFAULT_TITLE and _used_on_disk(Path(output or "downloads"), candidate, url):
                continue
            return candidate

    def add(self, url: str, overrides: Optional[dict] = None) -> Task:
        url = url.strip()
        if url and any(t.url == url and (t.state not in FINISHED or t.locked) for t in self.tasks):
            raise DuplicateTask("這個網址已經在佇列中")
        overrides = dict(overrides or {})
        overrides["title"] = self.unique_title(url, overrides.get("title") or DEFAULT_TITLE,
                                               str(overrides.get("output") or ""))
        task = Task(next(self._ids), url, overrides)
        if url:      # 同一網址的舊紀錄（已停止、失敗、完成）由新任務取代
            for old in self.tasks:
                if old.url == url and old.base == _base(overrides.get("output")):
                    task.used, task.created, task.created_dirs = old.used, old.created, old.created_dirs
            self.tasks = [t for t in self.tasks if t.url != url]
        self.tasks.append(task)
        self.schedule()
        return task

    def schedule(self) -> None:
        for task in self.tasks:
            if len(self.active()) >= self.limit:
                return
            if task.state != QUEUED or task.running or task.locked:
                continue
            task.state = PREPARING
            try:
                task.runner = self.start_runner(task)
            except Exception as e:
                task.finish("failed", e)

    def stop(self, task: Task) -> int:
        """第一次：停止追蹤直播、收尾後合併；第二次：強制中斷。回傳目前的停止層級"""
        if task.state == QUEUED:
            self.remove(task)
            return 0
        if not task.running:
            return 0
        if task.stop_level == 0:
            task.stop_level, task.state = 1, STOPPING
            task.runner.soft_stop()
        else:
            task.stop_level = 2
            task.runner.force_stop()
        return task.stop_level

    def retry(self, task: Task) -> None:
        """續傳 / 重試：沿用同一個網址、標題與輸出資料夾"""
        if task.running or task.locked or task.state not in FINISHED:
            return
        task.reset()
        self.schedule()

    def remove(self, task: Task) -> None:
        if not task.running and not task.busy_files and task in self.tasks:
            self.tasks.remove(task)

    def clear_done(self) -> None:
        self.tasks = [t for t in self.tasks if t.state != DONE or t.locked or t.running]

    def poll(self, on_event: Callable[[Task, tuple], None]) -> bool:
        """取出所有任務的事件；回傳畫面是否需要更新。之後依名額啟動排隊中的任務"""
        changed = False
        for task in list(self.tasks):
            while True:
                try:
                    item = task.events.get_nowait()
                except queue.Empty:
                    break
                changed = True
                if item[0] == "event":
                    task.handle_event(item[1])
                elif item[0] in ("done", "cancelled", "failed"):
                    task.finish(*item)
                on_event(task, item)
        before = len(self.active())
        self.schedule()
        return changed or len(self.active()) != before

    def shutdown(self, timeout: float = 8.0) -> None:
        """結束程式：取消排隊、強制停止所有任務並等待收尾"""
        self.tasks = [t for t in self.tasks if t.state != QUEUED]
        running = [t for t in self.tasks if t.running]
        for task in running:
            task.runner.force_stop()
        deadline = time.monotonic() + timeout
        for task in running:
            task.runner.thread.join(timeout=max(0.0, deadline - time.monotonic()))
