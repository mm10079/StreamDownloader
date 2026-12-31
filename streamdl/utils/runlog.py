"""每次執行的詳細記錄檔（--log-file，預設開啟；API 預設關閉）

- 位置：--log-dir，預設「文件\\StreamDownloader\\logs\\streamdl-YYYYMMDD-HHMMSS-mmm.log」，只保留最近 KEEP 份
- 內容：環境資訊、（遮蔽後的）參數、所有等級的訊息（含 DEBUG，與畫面顯示等級無關）、進度開始 / 結束、
  每則警告與錯誤的程式位置；訊息在 except 區塊中送出時自動附上完整 traceback
- 寫入前一律經過 redact.redact_text 遮蔽敏感資訊
- 以 contextvar 對應到目前的 Pipeline.run：asyncio 子任務與 to_thread 會自動繼承，多個下載同時進行也不會混在一起
"""
import itertools
import os
import platform
import subprocess
import sys
import threading
import traceback
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from .redact import redact_argv, redact_options, redact_text

if TYPE_CHECKING:
    from ..core.options import Options
    from .console import Message

KEEP = 20
PREFIX = "streamdl-"

CURRENT: ContextVar[Optional["RunLog"]] = ContextVar("streamdl_runlog", default=None)
LAST_PATH: Optional[Path] = None        # 最近一次的記錄檔（CLI 在未預期的錯誤後提示位置）

_UTILS_DIR = os.path.dirname(os.path.abspath(__file__))


def default_log_dir() -> Path:
    from .paths import default_log_dir as _default
    return _default()


class RunLog:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._file = open(path, "a", encoding="utf-8", newline="\n")
        self.warnings = 0
        self.errors = 0

    def write(self, level: str, text: str, exc: Optional[BaseException] = None, where: str = "") -> None:
        if level == "WARNING":
            self.warnings += 1
        elif level in ("ERROR", "CRITICAL"):
            self.errors += 1
        now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        head = f"{now} {level:<7} "
        lines = redact_text(text).splitlines() or [""]
        out = [head + lines[0] + (f"  ({where})" if where else "")] + [" " * len(head) + l for l in lines[1:]]
        if exc is not None:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            out += [" " * len(head) + l for l in redact_text(tb).rstrip().splitlines()]
        self._write("\n".join(out) + "\n")

    def raw(self, text: str) -> None:
        self._write(redact_text(text).rstrip("\n") + "\n")

    def _write(self, text: str) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.write(text)
                self._file.flush()

    def close(self) -> None:
        with self._lock:
            self._file.close()


def open_run(options: "Options") -> Optional[RunLog]:
    """建立本次執行的記錄檔；關閉或無法建立（例如沒有寫入權限）時回傳 None，不影響下載"""
    global LAST_PATH
    if not options.log_file:
        return None
    folder = Path(options.log_dir).expanduser() if options.log_dir else default_log_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _rotate(folder, KEEP - 1)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        for n in itertools.count(1):
            path = folder / f"{PREFIX}{stamp}{'' if n == 1 else f'-{n}'}.log"
            try:
                path.touch(exist_ok=False)
                break
            except FileExistsError:
                continue
        run = RunLog(path)
    except OSError:
        return None
    LAST_PATH = path
    return run


def _rotate(folder: Path, keep: int) -> None:
    logs = sorted(folder.glob(f"{PREFIX}*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def _caller() -> str:
    """送出訊息的程式位置（略過訊息系統本身的框架）"""
    frame = sys._getframe(1)
    while frame is not None:
        if os.path.dirname(os.path.abspath(frame.f_code.co_filename)) != _UTILS_DIR:
            return f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno} {frame.f_code.co_name}"
        frame = frame.f_back
    return ""


def record(message: "Message") -> None:
    """console.Message.push 時呼叫：寫入目前執行的記錄檔"""
    run = CURRENT.get()
    if run is None:
        return
    from .console import LogLevel, MessageType, Status
    from .reporters import plain

    text = plain(message.message)
    if message.msg_type is MessageType.LOG:
        if not text:
            return
        level = LogLevel(message.loglevel).name
    elif message.msg_type is MessageType.PROGRESS:
        level, text = "INFO", f"[進度 {message.task_id} 開始] {text}"
    elif message.status is Status.COMPLETED:
        level, text = "INFO", f"[進度 {message.task_id} 完成] {text}"
    elif message.status is Status.ERROR:
        level, text = "ERROR", f"[進度 {message.task_id} 失敗] {text}"
    else:
        return      # 進度更新太頻繁，不記錄
    exc = sys.exc_info()[1]
    where = _caller() if level in ("WARNING", "ERROR", "CRITICAL") or exc is not None else ""
    run.write(level, text, exc=exc, where=where)


def write_exception(message: str, exc: BaseException) -> None:
    run = CURRENT.get()
    if run is not None:
        run.write("ERROR", message, exc=exc)


# ---------------- 環境資訊 ----------------
def _first_line(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, errors="replace")
        return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def environment(options: "Options") -> list[str]:
    """版本、作業系統、ffmpeg、Chrome、提取器與參數（已遮蔽）；在執行緒中呼叫（會啟動子程序）"""
    from .. import __version__
    from ..extractor import LOAD_ERRORS, load_extractors
    from ..postprocess.ffmpeg import find_ffmpeg

    lines = [
        f"StreamDownloader {__version__}（{'exe' if getattr(sys, 'frozen', False) else 'python'}）",
        f"Python {sys.version.split()[0]} {platform.architecture()[0]}；{platform.platform()}",
        f"執行檔：{sys.executable}",
        f"命令列：{' '.join(redact_argv(sys.argv[1:]))}",
    ]
    ffmpeg = find_ffmpeg(options.ffmpeg)
    lines.append(f"ffmpeg：{ffmpeg or '找不到'}" + (f"（{_first_line([ffmpeg, '-hide_banner', '-version'])}）"
                                                 if ffmpeg else ""))
    try:
        from ..driver.browser.uc import chrome_major_version, find_chrome_executable
        chrome = options.chrome_path or find_chrome_executable()
        lines.append(f"Chrome：{chrome or '找不到'}" + (f"（主版本 {chrome_major_version(chrome)}）" if chrome else ""))
    except Exception as e:      # 沒有安裝 undetected-chromedriver
        lines.append(f"Chrome：無法偵測（{type(e).__name__}: {e}）")
    names = [e.config.name or type(e).__name__ for e in load_extractors()]
    lines.append(f"提取器：{', '.join(names)}")
    for name, err in LOAD_ERRORS.items():
        lines.append(f"提取器載入失敗：{name}：{err}")
    for key, value in redact_options(options.model_dump()).items():
        lines.append(f"參數 {key} = {value}")
    return lines
