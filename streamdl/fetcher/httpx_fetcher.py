import os
import time

from ..session import Session
from .base import Fetcher, FetchRequest, FetchResult

# 停滯偵測：每個時間窗內收到的資料少於下限就中斷重試（重試由 fetch_with_retry 處理）
# 完全沒有資料時由 httpx 的讀取逾時處理；這裡處理的是伺服器持續緩慢送出少量資料、讀取逾時永遠不會觸發的情況。
# 不設總時限：直接下載大型媒體檔（protocol/file）或慢速網路下的大片段可以合法地傳很久。
STALL_WINDOW = 60.0
STALL_MIN_BYTES = 64 * 1024


class StallGuard:
    def __init__(self, window: float | None = None, min_bytes: int | None = None):
        self.window = STALL_WINDOW if window is None else window
        self.min_bytes = STALL_MIN_BYTES if min_bytes is None else min_bytes
        self.window_start = time.monotonic()
        self.window_bytes = 0
        self.tripped = False

    def stalled(self, received: int) -> bool:
        self.window_bytes += received
        now = time.monotonic()
        if now - self.window_start >= self.window:
            if self.window_bytes < self.min_bytes:
                self.tripped = True
                return True
            self.window_start, self.window_bytes = now, 0
        return False


class HttpxFetcher(Fetcher):
    """預設 Fetcher：直接使用 Session 的 httpx client，cookies 自動雙向同步"""
    name = "httpx"
    capabilities = frozenset({"range"})

    async def _fetch(self, req: FetchRequest, session: Session) -> FetchResult:
        headers = dict(req.headers)
        if req.byte_range:
            headers["Range"] = f"bytes={req.byte_range[0]}-{req.byte_range[1]}"
        part = self.part_path(req.dest)

        guard = StallGuard()
        async with session.client().stream("GET", req.url, headers=headers) as resp:
            if resp.status_code not in (200, 206):
                return FetchResult(ok=False, status=resp.status_code, error=f"HTTP {resp.status_code}")
            expected = int(resp.headers.get("Content-Length", 0) or 0)
            size = 0
            with open(part, "wb") as f:
                # 不指定 chunk 大小：每次網路讀取都會回來，停滯偵測才看得到「很慢但沒有完全斷線」的傳輸
                async for chunk in resp.aiter_bytes():
                    f.write(chunk)
                    size += len(chunk)
                    if guard.stalled(len(chunk)):
                        break
        if guard.tripped:
            part.unlink(missing_ok=True)
            return FetchResult(ok=False, status=resp.status_code,
                               error=f"傳輸停滯（{guard.window:g} 秒內少於 {guard.min_bytes // 1024} KiB），重新連線")

        # 有 Content-Encoding 時長度以壓縮後計算，無法比對
        if expected and size != expected and "content-encoding" not in resp.headers:
            part.unlink(missing_ok=True)
            return FetchResult(ok=False, status=resp.status_code, error=f"大小不符 {size}/{expected}")
        if size == 0:
            part.unlink(missing_ok=True)
            return FetchResult(ok=False, status=resp.status_code, error="空檔案")
        os.replace(part, req.dest)      # 寫完才改名 → 存在的檔案必定完整
        return FetchResult(ok=True, status=resp.status_code, size=size)
