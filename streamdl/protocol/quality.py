"""畫質選擇（HLS 主播放清單與 DASH 影像軌共用）

清單一律由高到低排序。手動選擇的結果寫在 backup/{標題}/quality.json，續傳時沿用同一個畫質，
避免同一份備份混入不同畫質的片段。
"""
import json
from typing import Optional, Sequence

from ..utils import log
from ..utils.paths import StreamPaths
from .base import SelectionCancelled, StreamContext


async def select_quality(ctx: StreamContext, options: Sequence[tuple[str, int]]) -> int:
    """options：[(解析度, 位元率 bps)]，由高到低。回傳要下載的索引"""
    if ctx.quality_index is not None:       # 同一串流已決定（音訊軌、清單重新讀取）
        return min(ctx.quality_index, len(options) - 1)
    mode = ctx.options.quality_mode
    fallback = min(max(ctx.stream.quality, 0), len(options) - 1)
    if mode == "highest":
        index = 0
    elif mode == "lowest":
        index = len(options) - 1
    elif mode == "ask":
        index = await _ask(ctx, options, fallback)
    else:
        index = fallback
    ctx.quality_index = index
    return index


async def _ask(ctx: StreamContext, options: Sequence[tuple[str, int]], fallback: int) -> int:
    if len(set(options)) <= 1:
        return 0
    saved = StreamPaths(ctx.output_dir, ctx.stream.title).backup / "quality.json"
    previous = _load(saved)
    if previous in options:
        await log.info(f"[{ctx.stream.title}] 沿用上次選擇的畫質：{describe(*previous)}")
        return list(options).index(previous)
    if not log.interactive():
        return fallback
    await log.state("choosing")
    try:
        index = await log.choose(f"選擇「{ctx.stream.title}」的畫質", [describe(*o) for o in options],
                                 default=fallback, stop=ctx.stop)
    finally:
        await log.state("chosen")
    if index is None:
        raise SelectionCancelled("已取消選擇畫質")
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(list(options[index])), encoding="utf-8")
    return index


def _load(path) -> Optional[tuple[str, int]]:
    try:
        resolution, bandwidth = json.loads(path.read_text(encoding="utf-8"))
        return str(resolution), int(bandwidth)
    except (OSError, ValueError, TypeError):
        return None


def describe(resolution: str, bandwidth: int) -> str:
    rate = f"{bandwidth // 1000:,} kbps" if bandwidth else "位元率未知"
    return f"{resolution or '解析度未知'}　{rate}"
