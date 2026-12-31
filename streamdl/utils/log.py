"""console.Message 的簡寫，讓業務程式碼只需要 `await log.info(...)`"""
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Optional

from rich.markup import escape

from .console import Message, Color, LogLevel, Status, MessageType


async def debug(message: str) -> None:
    await Message.log(escape(message), color=Color.GREY, loglevel=LogLevel.DEBUG, status=Status.NONE).push()


async def info(message: str) -> None:
    await Message.log(escape(message), color=Color.WHITE, loglevel=LogLevel.INFO).push()


async def success(message: str) -> None:
    await Message.log(escape(message), color=Color.GREEN, loglevel=LogLevel.INFO, status=Status.COMPLETED).push()


async def warning(message: str) -> None:
    await Message.log(escape(message), color=Color.YELLOW, loglevel=LogLevel.WARNING, status=Status.NONE).push()


async def error(message: str) -> None:
    await Message.log(escape(message), color=Color.RED, loglevel=LogLevel.ERROR, status=Status.ERROR).push()


async def state(name: str, **data) -> None:
    """通知前端任務狀態（例如 waiting）；終端機畫面與記錄檔不顯示"""
    await Message(message=name, data=data, msg_type=MessageType.STATE).push()


class Progress:
    """單一進度條的薄包裝"""
    def __init__(self, task_id: int):
        self.task_id = task_id

    @classmethod
    async def create(cls, message: str, total: float = 0, stage: str = "download") -> "Progress":
        msg = Message.progress(message=escape(message), total=total)
        msg.stage = stage
        await msg.push()
        return cls(int(msg.task_id))

    async def update(self, completed: float | None = None, total: float | None = None, message: str | None = None):
        msg = Message.progress_update(task_id=self.task_id, completed=completed,
                                      message=escape(message) if message else None)
        msg.total = total
        await msg.push()

    async def done(self, message: str):
        await Message.progress_complete(task_id=self.task_id, message=escape(message)).push()

    async def fail(self, message: str):
        await Message.progress_error(task_id=self.task_id, message=escape(message)).push()


# ---------------- 互動輸入 ----------------

# None：依 stdin 是否為終端機判斷；True / False：強制（API 預設 False）
INTERACTIVE: ContextVar[Optional[bool]] = ContextVar("streamdl_interactive", default=None)

@dataclass
class AskRequest:
    """交給 ASK_HANDLER 的詢問（GUI 等前端以對話框回答）"""
    prompt: str
    secret: bool = False                        # 密碼：輸入時不顯示
    default: str = ""
    kind: Literal["text", "confirm", "choice"] = "text"   # confirm：回答 "y" / "n"
    choices: tuple = ()                         # choice：回答選項的索引（字串）；回傳 None 表示取消


# 設定後 ask() 改由此函式回答（回傳 None 視為使用預設值），不讀取終端機
AskHandler = Callable[[AskRequest], Awaitable[Optional[str]]]
ASK_HANDLER: ContextVar[Optional[AskHandler]] = ContextVar("streamdl_ask_handler", default=None)


def interactive() -> bool:
    """是否可以在終端機詢問使用者；API 呼叫時預設關閉（INTERACTIVE），避免卡住呼叫端"""
    import sys
    forced = INTERACTIVE.get()
    if forced is not None:
        return forced
    return bool(sys.stdin) and sys.stdin.isatty()


async def _ask_handler(handler: AskHandler, request: AskRequest, stop) -> str:
    import asyncio
    answer = asyncio.ensure_future(handler(request))
    waiters = {answer}
    stop_task = asyncio.ensure_future(stop.wait()) if stop is not None else None
    if stop_task:
        waiters.add(stop_task)
    try:
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if stop_task:
            stop_task.cancel()
    if not answer.done():
        answer.cancel()
        return request.default
    if answer.cancelled() or answer.exception() is not None or answer.result() is None:
        return request.default
    return answer.result().strip() or request.default


async def ask(prompt: str, secret: bool = False, default: str = "", stop=None, *,
              kind: Literal["text", "confirm"] = "text") -> str:
    """在終端機詢問。先暫停 Rich 的進度畫面，否則畫面重繪會蓋掉提示（getpass 在 Windows 直接寫入主控台）。

    - 非互動環境回傳 default
    - stop（asyncio.Event）被設定時（例如 Ctrl+C）立即回傳 default
    - 以 daemon 執行緒讀取輸入：放棄等待時，程式結束不會被卡在尚未完成的 input()
    """
    import asyncio
    import getpass
    import threading
    from .console import RichPusher

    if not interactive():
        return default
    if (handler := ASK_HANDLER.get()) is not None:
        return await _ask_handler(handler, AskRequest(prompt.strip(), secret, default, kind), stop)
    await RichPusher.shutdown()     # 下次輸出 log 時會自動重新啟動
    reader = getpass.getpass if secret else input
    loop = asyncio.get_running_loop()
    answer: asyncio.Future = loop.create_future()

    def worker():
        try:
            result = reader(prompt)
        except (EOFError, OSError):
            result = None       # Windows 上 stdin 導向 NUL 時 isatty() 仍為 True，讀取會直接 EOF
        try:
            loop.call_soon_threadsafe(lambda: answer.done() or answer.set_result(result))
        except RuntimeError:
            pass                # 事件迴圈已結束

    threading.Thread(target=worker, daemon=True).start()
    waiters = {answer}
    stop_task = asyncio.ensure_future(stop.wait()) if stop is not None else None
    if stop_task:
        waiters.add(stop_task)
    try:
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if stop_task:
            stop_task.cancel()
    if not answer.done() or answer.result() is None:
        print()
        return default
    return answer.result().strip() or default


async def confirm(prompt: str, default: bool = True) -> bool:
    default_answer = "y" if default else "n"
    if ASK_HANDLER.get() is not None:
        answer = await ask(prompt, default=default_answer, kind="confirm")
    else:
        hint = "[Y/n]" if default else "[y/N]"
        answer = await ask(f"{prompt} {hint} ", default=default_answer)
    return answer.lower().startswith("y")


async def choose(prompt: str, choices, default: int = 0, stop=None) -> Optional[int]:
    """從清單中選一項，回傳索引；使用者取消（或等待中按下停止）時回傳 None。非互動環境直接回傳 default"""
    import asyncio
    if not interactive():
        return default
    if (handler := ASK_HANDLER.get()) is not None:
        request = AskRequest(prompt, default=str(default), kind="choice", choices=tuple(choices))
        answer = asyncio.ensure_future(handler(request))
        stop_task = asyncio.ensure_future(stop.wait()) if stop is not None else None
        try:
            await asyncio.wait({answer, *([stop_task] if stop_task else [])}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if stop_task:
                stop_task.cancel()
            if not answer.done():
                answer.cancel()
        if not answer.done() or answer.cancelled() or answer.exception() is not None:
            return None
        text = answer.result()
    else:
        listing = "".join(f"\n  {i}. {label}" for i, label in enumerate(choices))
        text = await ask(f"{prompt}{listing}\n輸入序號（直接 Enter 選 {default}，q 取消）：", default=str(default), stop=stop)
    if stop is not None and stop.is_set():
        return None
    if text is None or not str(text).strip().isdigit():
        return None if text is None or str(text).strip().lower() == "q" else default
    index = int(str(text).strip())
    return index if 0 <= index < len(choices) else default
