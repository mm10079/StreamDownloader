"""TwitCasting：免費公開直播（HLS / fMP4），不登入即可下載

- streamserver.php 回傳直播狀態與 tc-hls 串流（鍵為 high / medium / low，不一定齊全）
- tc-hls 同層的 master.m3u8 會列出 API 沒給的畫質（例如 API 只有 low = 640x360，清單中另有 704x396），
  讀得到時優先使用；讀不到時退回 API 中最高的一個
- hls.source 為 true 時沒有另外的高畫質 HLS：舊的 {創作者}/metastream.m3u8?mode=source 已是 404，
  原始畫質（例如 1920x1080）就在上述清單中
- 媒體播放清單回應的 lvhls_ssid_{movie} cookie 由 Session 的 CookieJar 自動帶到片段請求
- 開播 / 重新連線時的前幾個片段是「載入中」佔位畫面（init.-1.mp4，1280x720），與正式畫面的 init 不同，
  併在一起合併出來的影像只剩佔位的幾秒，因此略過
- 存檔、限定 / 付費直播、API 沒有可用的 HLS：不使用本適配器的功能，改走預設的瀏覽器捕捉（匹配 m3u8 / mpd）
- llfmp4 / webrtc（wss）串流不使用
"""
import asyncio
import json
import re
import time
from html import unescape
from typing import NamedTuple, Optional
from urllib.parse import unquote

from ...core.models import MediaJob, StreamKind, StreamSpec
from ...fetcher import request_text
from ...protocol.hls import parser as hls
from ...session import Session
from ...session import cookies as cookie_tools
from ...utils import log
from ...utils.paths import sanitize_filename
from .._extractor import ExtractContext, ExtractorConfig, InfoExtractor
from .browser_watch import BrowserWatchExtractor

SITE = "https://twitcasting.tv"
STREAM_API = SITE + "/streamserver.php?target={}&mode=client&player=pc_web"
LOGIN_URL = SITE + "/indexcaslogin.php?redir=%2F&keep=1"
LOGIN_PAGE = "indexcaslogin.php"

_HOST = r"https?://(?:www\.|ssl\.)?twitcasting\.tv"
_CREATOR = r"(?:[a-z]+(?::|%3[Aa]))?[A-Za-z0-9_]+"     # 一般帳號，或 c: / g: / ig: / f: 開頭的外部帳號
LIVE_RE = re.compile(rf"^{_HOST}/(?P<creator>{_CREATOR})/?(?:[?#].*)?$")
ARCHIVE_RE = re.compile(rf"^{_HOST}/(?:{_CREATOR}/)?(?:movie|twplayer|archive|show)(?:[/?#]|$)")

PLACEHOLDER_INIT = r"/init\.-\d+\.mp4"
QUALITY_ORDER = {"high": 3, "medium": 2, "low": 1}
WAIT_INTERVAL = 15          # 等待開播的輪詢間隔（秒）
LOGIN_TIMEOUT = 90          # 送出登入後等待結果（秒），期間可在瀏覽器中手動完成驗證

_FILL_LOGIN = """
const [name, password, done] = arguments;
const form = document.querySelector('#login-form');
const user = form && form.querySelector('input[name=username]');
const pass = form && form.querySelector('input[name=password]');
const submit = form && form.querySelector('input[type=submit]');
if (!user || !pass || !submit) { done(false); return; }
user.value = name;
pass.value = password;
for (const el of [user, pass]) el.dispatchEvent(new Event('input', {bubbles: true}));
setTimeout(() => submit.click(), 500);
done(true);
"""


class TwitCastingError(Exception):
    pass


class Unsupported(TwitCastingError):
    """本適配器處理不了，交給預設的下載方式"""


class LiveInfo(NamedTuple):
    live: bool
    movie_id: str = ""
    url: str = ""           # API 中畫質最高的 tc-hls 網址；未開播時為空


def parse_creator(url: str) -> Optional[str]:
    m = LIVE_RE.match(url or "")
    return unquote(m.group("creator")) if m else None


def best_stream(streams: dict) -> Optional[str]:
    """tc-hls.streams 中畫質最高的網址；不認得的鍵排在已知的之後"""
    items = [(QUALITY_ORDER.get(name, 0), url) for name, url in (streams or {}).items() if url]
    return max(items, key=lambda i: i[0])[1] if items else None


def parse_stream_info(data) -> LiveInfo:
    movie = data.get("movie") if isinstance(data, dict) else None
    if not isinstance(movie, dict):
        raise Unsupported("API 沒有這個頻道的直播資訊")
    if not movie.get("live"):       # 未開播時 tc-hls 仍可能帶著上一場的網址，不可使用
        return LiveInfo(False, str(movie.get("id") or ""))
    url = best_stream((data.get("tc-hls") or {}).get("streams"))
    if not url:
        raise Unsupported("沒有可用的 HLS（tc-hls），可能是限定、付費或需要密碼的直播")
    return LiveInfo(True, str(movie.get("id") or ""), url)


def master_url(media_url: str) -> Optional[str]:
    """…/hls/{畫質}/media.m3u8 → …/hls/master.m3u8"""
    m = re.match(r"^(.*/hls)/[^/]+/media\.m3u8(\?.*)?$", media_url)
    return f"{m.group(1)}/master.m3u8{m.group(2) or ''}" if m else None


def page_title(html: str) -> str:
    m = re.search(r'<meta\s+(?:property="og:title"|name="twitter:title")\s+content="([^"]*)"', html or "")
    return unescape(m.group(1)).strip() if m else ""


class TwitCastingExtractor(InfoExtractor):
    config = ExtractorConfig(
        name="twitcasting",
        display_name="TwitCasting",
        url_types=["直播頁（twitcasting.tv/{創作者}，僅免費公開直播）"],
        description="TwitCasting 免費公開直播",
        limitations=[
            "只支援免費公開直播；存檔、付費和限定直播會改用瀏覽器捕捉。",
            "直播中途切換解析度時，合併的影片可能缺少後段畫面，建議保留 backup（不要關閉「保留備份」）。",
        ],
        valid_url_regex=f"{LIVE_RE.pattern.replace('?P<creator>', '?:')}|{ARCHIVE_RE.pattern}",
        site_url_regex=rf"{_HOST}(?:[/?#]|$)",
        domains=["twitcasting.tv"],
        need_auth=True,
        login_optional=True,    # 有提供帳密時才登入
        priority=10,
        backfill=False,
    )

    async def extract(self, url: str, ctx: ExtractContext) -> MediaJob:
        if not ctx.options.media:
            await log.info("TwitCasting：--no-media：沒有可下載的附件")
            return MediaJob()
        try:
            return await self._extract_live(url, ctx)
        except Unsupported as e:
            await log.info(f"TwitCasting：略過專用功能（{e}），改用預設方式匹配 m3u8 / mpd")
            ctx.declined.add(self.config.name)      # 瀏覽器捕捉不可再交回本適配器
            return await BrowserWatchExtractor().extract(url, ctx)

    async def _extract_live(self, url: str, ctx: ExtractContext) -> MediaJob:
        opts = ctx.options
        creator = parse_creator(url)
        if creator is None:
            raise Unsupported("尚未支援存檔")

        session = ctx.new_session({"Referer": f"{SITE}/", "Origin": SITE})
        if opts.cookies:
            session.set_cookies(cookie_tools.load_user_cookies(opts.cookies, default_domain=".twitcasting.tv"))
        if opts.account and opts.password:
            await self._login_for(session, ctx)

        info = await self._wait_live(session, creator, ctx)
        stream_url, extras = await self._pick_source(session, info.url)

        title = opts.title
        if title in ("", "media"):
            page, _ = await request_text(session, f"{SITE}/{creator}", retries=1)
            title = page_title(page) or creator
        title = sanitize_filename(title)
        await log.info(f"TwitCasting：{creator}「{title}」直播中")
        name = sanitize_filename(f"{title} ({info.movie_id})")      # 場次編號：不同場次不共用續傳資料
        return MediaJob(
            title=title,
            output_dir=opts.output / sanitize_filename(f"TwitCasting - {creator}"),
            streams=[StreamSpec(kind=StreamKind.HLS, url=stream_url, title=name, session_id=session.id,
                                quality=opts.quality, backfill=self.config.backfill, extras=extras)],
        )

    async def _wait_live(self, session: Session, creator: str, ctx: ExtractContext) -> LiveInfo:
        waiting = False
        while True:
            text, status = await request_text(session, STREAM_API.format(creator))
            info = None
            if text is not None:
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if data is not None:
                    info = parse_stream_info(data)
            if info is None and not waiting:
                raise Unsupported(f"無法讀取直播狀態 API（HTTP {status}）")
            if info is not None and info.live:
                return info
            if not ctx.options.wait:
                raise TwitCastingError("目前沒有直播（未啟用 --wait）")
            if not waiting:
                waiting = True
                await log.info(f"TwitCasting：{creator} 尚未開播，每 {WAIT_INTERVAL} 秒檢查一次（Ctrl+C 停止）")
                await log.state("waiting")
            try:
                await asyncio.wait_for(ctx.stop.wait(), timeout=WAIT_INTERVAL)
                raise TwitCastingError("已停止等待")
            except asyncio.TimeoutError:
                pass

    async def _pick_source(self, session: Session, media_url: str) -> tuple[str, dict]:
        """回傳 (串流網址, extras)：優先使用列出全部畫質的 master.m3u8"""
        master = master_url(media_url)
        if master:
            text, _ = await request_text(session, master, retries=1)
            if text and hls.is_master(text) and hls.parse_master(text, master).variants:
                # 清單的位元率是量測值，720p 可能接近甚至超過 1080p，因此以解析度排序
                return master, {"rank_by_resolution": True, "skip_init": PLACEHOLDER_INIT}
        text, status = await request_text(session, media_url, retries=1)
        if text is None and status in (401, 403):
            raise Unsupported(f"串流拒絕存取（HTTP {status}），可能是限定或付費直播")
        return media_url, {"skip_init": PLACEHOLDER_INIT}

    # ======================================================================
    # 登入（可選）
    # ======================================================================
    async def _login_for(self, session: Session, ctx: ExtractContext) -> None:
        """以瀏覽器登入並把 cookies 交給下載端；失敗不中斷（免費直播不需要登入）"""
        if ctx.options.browser == "never":
            await log.warning("TwitCasting：--browser never，略過登入")
            return
        browser, borrowed = None, ctx.handoff is not None
        try:
            browser = await ctx.new_browser(headless=False, profile=True)
            if await self._login(browser, ctx):
                session.set_cookies(cookie_tools.from_browser(await asyncio.to_thread(lambda: browser.cookies)))
        except Exception as e:
            await log.warning(f"TwitCasting：登入失敗（{type(e).__name__}: {e}），改以未登入下載")
        finally:
            if borrowed and browser is not None:
                ctx.handoff = browser           # 瀏覽器捕捉的瀏覽器：還回去，改走預設方式時沿用
            elif browser is not None:
                await ctx.close_browser(browser)

    async def prepare_browser(self, url: str, browser, ctx: ExtractContext) -> None:
        """瀏覽器捕捉中使用者進入 TwitCasting 時，有提供帳密就先登入"""
        if ctx.options.account and ctx.options.password:
            if await self._login(browser, ctx):
                await asyncio.to_thread(browser.goto, url)

    async def _login(self, browser, ctx: ExtractContext) -> bool:
        await asyncio.to_thread(browser.goto, LOGIN_URL)
        await asyncio.sleep(2)
        if not await self._on_login_page(browser):
            await log.info("TwitCasting：已登入")
            return True
        filled = await asyncio.to_thread(browser.execute_async_script, _FILL_LOGIN,
                                         ctx.options.account, ctx.options.password)
        if not filled:
            await log.warning("TwitCasting：找不到登入表單，改以未登入下載")
            return False
        await log.info("TwitCasting：登入中…若瀏覽器要求人機驗證，請手動完成")
        end = time.monotonic() + LOGIN_TIMEOUT
        while time.monotonic() < end and not ctx.stop.is_set():
            await asyncio.sleep(1)
            if not await self._on_login_page(browser):
                await log.info("TwitCasting：登入成功")
                return True
        await log.warning("TwitCasting：登入未完成（帳號密碼錯誤或需要額外驗證），改以未登入下載")
        return False

    @staticmethod
    async def _on_login_page(browser) -> bool:
        """已登入時登入頁會直接導向其他頁面"""
        return LOGIN_PAGE in await asyncio.to_thread(lambda: browser.current_url)
