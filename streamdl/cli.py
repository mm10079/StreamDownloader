import argparse
import asyncio
import signal
import sys
from pathlib import Path
from typing import Literal, get_args, get_origin, Optional, Union

from pydantic import ValidationError

from .core.options import Options
from .core.pipeline import Pipeline
from .utils import log, runlog
from .utils.console import LogLevel, Message, RichPusher

SHORT = {"output": "-o", "title": "-t", "quality": "-q", "fetcher": "-f", "verbose": "-v"}


def build_parser() -> argparse.ArgumentParser:
    """依 Options 欄位自動產生參數（沿用舊專案的作法）"""
    parser = argparse.ArgumentParser(prog="streamdl", description="串流下載器")
    for name, field in Options.model_fields.items():
        if name == "accounts":      # 只供 API / GUI：密碼不放在命令列
            continue
        if name == "url":
            parser.add_argument("url", nargs="?", default="", help="串流或網站網址")
            continue
        flags = [f"--{name.replace('_', '-')}"] + ([SHORT[name]] if name in SHORT else [])
        tp = field.annotation
        if get_origin(tp) is Union:     # Optional[X]
            tp = next(a for a in get_args(tp) if a is not type(None))
        default = field.get_default(call_default_factory=True)
        if name == "password":
            default = argparse.SUPPRESS     # 不在 --help 顯示環境變數中的密碼
        kwargs = {"help": field.description or "", "default": default}
        if tp is bool:
            kwargs["action"] = argparse.BooleanOptionalAction
        elif get_origin(tp) is Literal:
            kwargs["choices"] = list(get_args(tp))
        else:
            kwargs["type"] = tp if tp in (int, float, str, Path) else str
        parser.add_argument(*flags, **kwargs)
    return parser


def install_stop_handler(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """第一次 Ctrl+C：軟停止（停止追蹤直播、完成進行中下載並合併）；第二次：強制中斷"""
    def handler(signum, frame):
        if stop.is_set():
            raise KeyboardInterrupt
        loop.call_soon_threadsafe(stop.set)
        print("\n收到中斷訊號：停止追蹤新片段，等待進行中的下載完成（再按一次強制結束）")
    signal.signal(signal.SIGINT, handler)


async def amain(argv: Optional[list[str]] = None) -> int:
    pusher = RichPusher()
    Message.register_pusher(pusher)     # 命令列使用 Rich 進度畫面；當作套件使用時不註冊
    args = build_parser().parse_args(argv)
    try:
        options = Options(**vars(args))
    except ValidationError as e:        # 參數內容錯誤（例如 --key 無法辨識）：只顯示原因
        for err in e.errors():
            print(str(err["msg"]).removeprefix("Value error, "))
        return 2
    if options.verbose:
        pusher.loglevel = LogLevel.DEBUG    # 顯示除錯訊息，並在每則訊息前加上程式位置
    if not options.url:
        options.url = await log.ask("請輸入網址（直接 Enter 開啟瀏覽器，手動前往播放頁面）：")
    stop = asyncio.Event()
    install_stop_handler(asyncio.get_running_loop(), stop)
    try:
        result = await Pipeline(options, stop).run(options.url)
    finally:
        await RichPusher.shutdown()
    if not result.ok:
        await log.warning("部分項目未完成")
    return 0 if result.ok else 1


def _launched_by_double_click(argv: Optional[list[str]]) -> bool:
    """打包後的 exe 沒帶任何參數 → 多半是直接雙擊開啟，結束時視窗會立刻關閉"""
    return getattr(sys, "frozen", False) and argv is None and len(sys.argv) == 1


def main(argv: Optional[list[str]] = None) -> None:
    code = 1
    try:
        code = asyncio.run(amain(argv))
    except KeyboardInterrupt:
        print("已強制中斷；重新執行相同指令可從進度續傳")
        code = 130
    except Exception as e:
        print(f"發生未預期的錯誤：{type(e).__name__}: {e}")
        if runlog.LAST_PATH:
            print(f"詳細記錄（含完整錯誤追蹤）：{runlog.LAST_PATH}（回報問題時請附上）")
    if _launched_by_double_click(argv):
        try:
            input("\n按 Enter 關閉視窗…")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(code)
