"""在背景執行緒以自己的事件迴圈執行 streamdl.adownload，事件經由 queue 交給 GUI 執行緒

GUI 執行緒（tkinter）不可在其他執行緒操作，因此：
- 進度 / 訊息：progress_hook → events 佇列，GUI 定時取出
- 詢問（帳密、是否下載）：ask_handler 放入佇列並等待 GUI 以 answer() 回覆
"""
import asyncio
import concurrent.futures
import queue
import threading
from typing import Any, Optional

from streamdl.api import adownload
from streamdl.utils.log import AskRequest


class DownloadRunner:
    def __init__(self, url: str, options: dict[str, Any], events: "queue.Queue[tuple]"):
        self.url = url
        self.options = options
        self.events = events
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.stop_event: Optional[asyncio.Event] = None
        self.task: Optional[asyncio.Task] = None
        self._stop_requested = self._cancel_requested = False   # 事件迴圈建立前就按下停止
        self.thread = threading.Thread(target=self._thread_main, name="streamdl-download", daemon=True)

    # ---------------- GUI 執行緒呼叫 ----------------
    def start(self) -> None:
        self.thread.start()

    def is_alive(self) -> bool:
        return self.thread.is_alive()

    def soft_stop(self) -> None:
        """停止追蹤直播、完成進行中的下載並合併（相當於 CLI 第一次 Ctrl+C）"""
        self._stop_requested = True
        if self.loop and self.stop_event:
            self.loop.call_soon_threadsafe(self.stop_event.set)

    def force_stop(self) -> None:
        """立即中斷；已下載的片段保留，下次可續傳"""
        self._cancel_requested = True
        if self.loop and self.task:
            self.loop.call_soon_threadsafe(self.task.cancel)

    # ---------------- 背景執行緒 ----------------
    def _thread_main(self) -> None:
        try:
            result = asyncio.run(self._main())
            self.events.put(("done", result))
        except asyncio.CancelledError:
            self.events.put(("cancelled", None))
        except Exception as e:
            self.events.put(("failed", f"{type(e).__name__}: {e}"))

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.stop_event = asyncio.Event()
        self.task = asyncio.current_task()
        if self._stop_requested:
            self.stop_event.set()
        if self._cancel_requested:
            raise asyncio.CancelledError
        return await adownload(self.url, progress_hook=self._hook, ask_handler=self._ask,
                               stop=self.stop_event, **self.options)

    def _hook(self, event: dict[str, Any]) -> None:
        self.events.put(("event", event))

    async def _ask(self, request: AskRequest) -> Optional[str]:
        future: concurrent.futures.Future = concurrent.futures.Future()
        self.events.put(("ask", request, future))
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            future.cancel()
            raise
