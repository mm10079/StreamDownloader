"""zaiko 提取器

可輸入：活動頁（*.zaiko.io/e/{slug}、/item/{id}）、電子票券頁（zaiko.io/account/eticket/{代碼}）、
直播間（zaiko.io/event/{活動 id}/stream/{票券 id}/{場次 id}）

流程
1. 由瀏覽器（cookie 權威）開啟輸入的頁面並確認登入：以 Inertia partial reload 讀取 user / viewer；
   未登入時自動登入（登入頁有 Cloudflare 驗證：只在驗證於瀏覽器中自然通過、或使用者手動完成後才送出，不繞過）
2. 找出直播間
   - 活動頁：data-page 的 streams[]（場次）× ticket_ids → 直播間網址；has_purchased_tickets 為 false 時不下載
   - 電子票券頁：<eticket :ticket-details="..."> 中的直播間網址與開始時間
3. 選出已開始的場次（都還沒開始時等待最早的一場）；多個場次同時下載（網站不限制同一帳號同時觀看）
4. 每個場次各用一個瀏覽器進入直播間，以 CDP 擷取播放器發出的 m3u8 / mpd（涵蓋 iframe 與 Worker）；
   開演後仍未偵測到串流時定期重新整理直播間
5. 附件（與 ZAN-LIVE / SINGULAR LIVE 相同的布局）：
   {場次名稱}/
   ├── images/                 cover、performers/（參演者照片，原始畫質）
   └── web info/
       ├── tickets/            viewer.json（觀看者資料）、ticket_details.json（電子票券）
       └── attachments/        event.json（data-page 的活動資料）
"""
import asyncio
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any, Optional

from ....core.models import AttachmentKind, AttachmentSpec, MediaJob, StreamKind, StreamSpec
from ....utils import log
from ....utils.paths import sanitize_filename
from ..._extractor import ExtractContext, ExtractorConfig, InfoExtractor
from ..browser_watch import BrowserWatchExtractor
from ..direct import DirectExtractor
from . import pages
from .pages import Room, ZaikoError
from .urls import SITE_RE, VALID_URL_RE, event_page, is_eticket, login_url, parse_event_url, parse_room, renewed_url

LOGIN_TIMEOUT = 600         # 等待手動登入（秒）
LOGIN_READY_WAIT = 120      # 等待 Cloudflare 驗證通過、可以送出的上限（秒）
LOGIN_CLICK_WAIT = 10       # 送出後等待結果（秒）
FORM_SETTLE = 3             # 登入表單出現後至少等幾秒才送出（驗證元件可能稍後才載入）
MANUAL_HINT_AFTER = 30      # 驗證超過幾秒仍未自動通過時，提示使用者手動勾選
PAGE_LOAD_WAIT = 20         # 等待頁面資料出現（秒）
ROOM_LOAD = 5               # 進入直播間後等待導向的時間（秒）
REMIND_EVERY = 120          # 等待串流時重複提醒的間隔（秒）
RELOAD_EVERY = 180          # 開演後仍未偵測到串流時，重新整理直播間的間隔（秒）
RENEW_PASSIVE_WAIT = 15   # 串流網址失效時，等待播放器自行換發新網址（秒）
RENEW_RELOAD_WAIT = 45    # 重新整理直播間後等待新網址（秒）
POLL = 1.0
SYNC_INTERVAL = 10
ACCOUNT_PAGE = "https://zaiko.io/account/upcoming"

# 讀取 deferredProps 的 user / viewer（與頁面載入後自行發出的 partial reload 相同）
_PARTIAL = """
const done = arguments[arguments.length - 1];
const el = document.querySelector('script[data-page]') || document.querySelector('#app[data-page]');
let page;
try { page = JSON.parse(el.tagName === 'SCRIPT' ? el.textContent : el.dataset.page); } catch (e) { done(null); return; }
fetch(location.href, {credentials: 'include', headers: {
  'X-Inertia': 'true', 'X-Inertia-Version': page.version || '', 'X-Requested-With': 'XMLHttpRequest',
  'X-Inertia-Partial-Component': page.component, 'X-Inertia-Partial-Data': 'user,viewer',
  'Accept': 'text/html, application/xhtml+xml'}})
  .then(r => r.ok ? r.json() : null).then(done).catch(() => done(null));
"""

# 登入表單：填入帳密，只在可以送出時（驗證通過）才點擊；每次呼叫只檢查一次並回傳狀態
#   clicked / waiting / challenge（整頁驗證中）/ no-form；turnstile 表示表單上有驗證元件
_FILL_LOGIN = """
const [account, password, allowClick, done] = [arguments[0], arguments[1], arguments[2], arguments[arguments.length - 1]];
const challenge = !!document.querySelector('#challenge-form, #challenge-stage, script[src*="/cdn-cgi/challenge-platform/"]')
  && !document.querySelector('input[name="password"]');
const turnstile = !!document.querySelector('.cf-turnstile, iframe[src*="challenges.cloudflare.com"], input[name="cf-turnstile-response"]');
const idEl = document.getElementById('identifier-input') || document.querySelector('input[name="identifier"]');
const pwEl = document.querySelector('input[name="password"][type="password"]');
if (!idEl || !pwEl) { done({state: challenge ? 'challenge' : 'no-form', turnstile}); return; }
const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
const fill = (el, value) => {
  el.focus();
  setter.call(el, value);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
};
if (idEl.value !== account) fill(idEl, account);
if (pwEl.value !== password) fill(pwEl, password);
const form = pwEl.form || document;
const button = form.querySelector('input[type="submit"], button[type="submit"]');
const token = form.querySelector('input[name="cf-turnstile-response"]') || document.querySelector('input[name="cf-turnstile-response"]');
// Cloudflare 驗證自動通過後，cf-turnstile-response 才會有值；有驗證元件但還沒有 token 欄位時也要等
const verified = token ? token.value.length > 0 : !turnstile;
const ready = button && !button.disabled && button.getAttribute('aria-disabled') !== 'true';
if (ready && verified && idEl.value === account && pwEl.value === password) {
  if (!allowClick) { done({state: 'ready', turnstile}); return; }
  button.click(); done({state: 'clicked', turnstile}); return;
}
done({state: verified ? 'waiting' : 'verifying', turnstile});
"""


class ZaikoExtractor(InfoExtractor):
    config = ExtractorConfig(
        name="zaiko",
        display_name="zaiko",
        url_types=["活動頁", "電子票券頁", "直播間"],
        domains=["zaiko.io"],
        description="zaiko 線上直播 / 存檔（進入直播間擷取串流）與附件",
        valid_url_regex=VALID_URL_RE,
        site_url_regex=SITE_RE,
        priority=10,
        need_driver=True,
        need_auth=True,
    )

    # ======================================================================
    async def extract(self, url: str, ctx: ExtractContext) -> MediaJob:
        opts = ctx.options
        if opts.browser == "never":
            raise ZaikoError("zaiko 需要以瀏覽器登入與播放，無法使用 --browser never")
        room_in, eticket = parse_room(url), is_eticket(url)
        if not (room_in or eticket or parse_event_url(url)):
            raise ZaikoError(f"無法辨識的 zaiko 網址：{url}")

        no_media = not opts.media       # 只下載活動資訊與圖片：不進入直播間，不需要購票
        browser = await ctx.new_browser(headless=False, profile=True)
        session = ctx.new_session({"Referer": "https://zaiko.io/"})
        await session.attach_browser(browser, authority=True)
        session.start_browser_sync(SYNC_INTERVAL)

        # 1. 登入（電子票券與直播間需要登入；活動頁登入後已購票狀態才正確）
        #    --no-media 時直播間網址改開活動頁；只有電子票券一定要登入
        start = event_page(room_in["event"]) if (no_media and room_in) else url
        await asyncio.to_thread(browser.goto, start)
        await asyncio.sleep(2)
        viewer = await self._ensure_login(browser, start, ctx, required=not no_media or eticket)
        await session.pull_from_browser()

        # 2. 直播間與活動資料
        details: Any = None
        rooms: list[Room] = []
        event_id: Optional[str] = None
        if eticket:
            details = await self._load_ticket(browser, url)
            rooms = pages.rooms_from_ticket(details)
            if not rooms:
                raise ZaikoError("電子票券中找不到直播間網址（此票券可能不是線上直播票）")
            event_id = rooms[0].event_id
        elif room_in:
            rooms = [Room(room_in["stream"], "", [url.split("?")[0].split("#")[0]], None, room_in["event"])]
            event_id = room_in["event"]
        try:
            event = await self._load_event(browser, event_page(event_id) if event_id else url)
        except ZaikoError as e:
            if not event_id:
                raise
            await log.warning(f"zaiko：讀取活動資料失敗（{e}），不下載活動資訊與圖片")
            event = {}

        title = sanitize_filename(event.get("name") or opts.title)
        await log.info(f"zaiko：{title}")
        job = MediaJob(title=title, output_dir=opts.output / title)
        if no_media:
            await log.info("zaiko：--no-media：只下載活動資訊、票券資訊與圖片，不進入直播間")
            job.attachments += self._attachments(Path("."), event, viewer, details, session.id, opts)
            return job
        if not event_id:
            if event.get("has_purchased_tickets") is False:
                await log.warning("zaiko：此帳號沒有購買這個活動的票券，只下載活動資訊與圖片")
                job.attachments += self._attachments(Path("."), event, viewer, details, session.id, opts)
                return job
            rooms = pages.rooms_from_event(event)
        by_id = {s.id: s for s in pages.streams(event)}
        for r in rooms:     # 補上活動資料中的場次名稱與開始時間
            info = by_id.get(r.stream_id)
            r.name = (info.name if info else "") or r.name     # 都沒有時進入直播間後讀取頁面標題
            r.start = r.start or (info.start if info else None)
        rooms = [r for r in rooms if not ({r.stream_id, r.name} & opts.skip_set)]
        if not rooms:
            await log.warning("zaiko：沒有可下載的場次")
            job.attachments += self._attachments(Path("."), event, viewer, details, session.id, opts)
            return job
        for r in rooms:
            when = f"{r.start:%Y-%m-%d %H:%M}" if r.start else "時間不明"
            await log.info(f"  - {r.label}（{when}）{r.urls[0]}")

        # 3. 選擇場次（直接指定直播間時立即進入，在直播間內等待開播）
        if not room_in:
            rooms = await self._choose(rooms, opts.wait, ctx)

        # 4. 每個場次各用一個瀏覽器進入直播間並擷取串流
        browsers = [browser]
        for r in rooms[1:]:
            await log.info(f"zaiko：為「{r.label}」開啟另一個瀏覽器")
            extra = await ctx.new_browser(headless=False, profile=True)
            await asyncio.to_thread(extra.goto, ACCOUNT_PAGE)
            await asyncio.sleep(2)
            await self._ensure_login(extra, ACCOUNT_PAGE, ctx)
            browsers.append(extra)
        if len(rooms) > 1:
            for r, b in zip(rooms, browsers):
                try:
                    await asyncio.to_thread(b.set_label, r.label)    # 視窗標題標記負責的場次
                except Exception:
                    pass
        captured = await asyncio.gather(*(self._capture_room(b, r, ctx) for b, r in zip(browsers, rooms)))

        page_title = next((t[0] for _, _, t in captured if t[0]), "")
        if not event.get("name") and page_title:     # 活動資料讀取失敗時，大標題改用直播間頁面的 <title>
            title = sanitize_filename(page_title)
            job.title, job.output_dir = title, opts.output / title
            await log.info(f"zaiko：{title}")
        for r, b, (req, room_page, (_, sub)) in zip(rooms, browsers, captured):
            if req is None:
                continue
            r.name = r.name or sub or f"stream_{r.stream_id}"   # 活動 / 票券資料沒有名稱時用直播間的 stream-title
            name = sanitize_filename(r.name)
            stream_session = await BrowserWatchExtractor()._session_for(ctx, b, room_page, req)
            stream_session.set_url_renewer(self._renewer(b, room_page, r.name, ctx))
            job.streams.append(StreamSpec(
                kind=DirectExtractor.detect_kind(req["url"]) or StreamKind.HLS, url=req["url"], title=name,
                session_id=stream_session.id, quality=opts.quality, backfill=opts.backfill,
                extras={"event_id": event_id or event.get("id"), "stream_id": r.stream_id, "room": room_page},
            ))
            job.attachments += self._attachments(Path(name), event, viewer, details, session.id, opts)
            await log.info(f"zaiko：「{name}」串流 {req['url']}")
        if job.streams:
            await log.info("zaiko：下載期間請保持瀏覽器開啟（可以繼續觀看）")
        else:
            job.attachments += self._attachments(Path("."), event, viewer, details, session.id, opts)
        return job

    async def _choose(self, rooms: list[Room], wait: bool, ctx: ExtractContext) -> list[Room]:
        """已開始（或時間不明）的場次；都還沒開始時等待最早的一場"""
        now = datetime.now().astimezone()
        ready = [r for r in rooms if r.start is None or r.start <= now]
        if not ready:
            first = min(r.start for r in rooms if r.start)
            if not wait:
                raise ZaikoError(f"尚未開始（{first:%Y-%m-%d %H:%M}），未啟用 --wait")
            await log.info(f"zaiko：等待開始 {first:%Y-%m-%d %H:%M:%S}（開演前 1 分鐘進入直播間）")
            await log.state("waiting")
            while (remain := (first - datetime.now().astimezone()).total_seconds() - 60) > 0:
                try:
                    await asyncio.wait_for(ctx.stop.wait(), timeout=min(remain, 600))
                    raise ZaikoError("已停止等待")
                except asyncio.TimeoutError:
                    pass
            ready = [r for r in rooms if r.start and r.start <= first]
        if len(ready) > 1:      # 網站不限制同一帳號同時觀看：各開一個瀏覽器同時下載
            await log.info(f"zaiko：同時下載 {len(ready)} 個場次：{'、'.join(r.label for r in ready)}")
        return ready

    # ======================================================================
    # 頁面資料
    # ======================================================================
    @staticmethod
    async def _load_event(browser, url: str) -> dict:
        await asyncio.to_thread(browser.goto, url)
        end = time.monotonic() + PAGE_LOAD_WAIT
        while True:
            html = await asyncio.to_thread(lambda: browser.content)
            event = pages.page_event(pages.parse_page(html))
            if event is not None:
                return event
            if time.monotonic() > end:
                raise ZaikoError("活動頁中找不到活動資料（data-page），請確認網址是活動頁")
            await asyncio.sleep(1)

    @staticmethod
    async def _load_ticket(browser, url: str) -> Any:
        if "/eticket/" not in await asyncio.to_thread(lambda: browser.current_url):
            await asyncio.to_thread(browser.goto, url)
        end = time.monotonic() + PAGE_LOAD_WAIT
        while True:
            html = await asyncio.to_thread(lambda: browser.content)
            details = pages.parse_ticket_details(html)
            if details is not None:
                return details
            if time.monotonic() > end:
                raise ZaikoError("電子票券頁中找不到票券資料（ticket-details）")
            await asyncio.sleep(1)

    @staticmethod
    async def _partial(browser) -> Optional[dict]:
        try:
            data = await asyncio.to_thread(browser.execute_async_script, _PARTIAL)
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    async def _login_state(self, browser) -> tuple[Optional[bool], Optional[dict]]:
        current = await asyncio.to_thread(lambda: browser.current_url)
        if "/login" in current:         # 需要登入的頁面（電子票券、直播間）被導向登入頁
            return False, None
        partial = await self._partial(browser)
        html = await asyncio.to_thread(lambda: browser.content)
        viewer = ((partial or {}).get("props") or {}).get("viewer")
        return pages.logged_in(partial, html), viewer

    # ======================================================================
    # 登入
    # ======================================================================
    async def prepare_browser(self, url: str, browser, ctx: ExtractContext) -> None:
        """瀏覽器監控中使用者進入 zaiko（任何頁面）時，未登入就先自動登入"""
        await asyncio.sleep(2)      # 等待頁首載入
        state, _ = await self._login_state(browser)
        if state is not False:
            return
        if await self._auto_login(browser, url, ctx):
            await asyncio.to_thread(browser.goto, url if "/login" not in url else ACCOUNT_PAGE)
        else:
            await log.info("zaiko：請在瀏覽器中手動登入後繼續瀏覽")

    async def _ensure_login(self, browser, url: str, ctx: ExtractContext,
                            required: bool = True) -> Optional[dict]:
        """回傳 viewer（無法取得時為 None）；required=False 時自動登入失敗就略過，不等待手動登入"""
        state, viewer = await self._login_state(browser)
        if state is True:
            await log.info("zaiko：已登入")
            return viewer
        if state is None:
            await log.debug("zaiko：無法確認登入狀態，繼續")
            return viewer
        if await self._auto_login(browser, url, ctx):
            await asyncio.to_thread(browser.goto, url)
            await asyncio.sleep(2)
            state, viewer = await self._login_state(browser)
            if state is not False:
                return viewer
        if not required:
            await log.info("zaiko：未登入，略過需要登入的資訊（帳號的票券資訊）")
            await asyncio.to_thread(browser.goto, url)
            return None

        await asyncio.to_thread(browser.goto, login_url(url))
        await log.info(f"zaiko：請在瀏覽器中登入（{LOGIN_TIMEOUT // 60} 分鐘內），登入後會自動繼續")
        deadline = time.monotonic() + LOGIN_TIMEOUT
        while not ctx.stop.is_set():
            if time.monotonic() > deadline:
                raise ZaikoError("等待登入逾時")
            await asyncio.sleep(3)
            current = await asyncio.to_thread(lambda: browser.current_url)
            if "/login" in current:
                continue
            await asyncio.to_thread(browser.goto, url)
            await asyncio.sleep(2)
            state, viewer = await self._login_state(browser)
            if state is not False:
                await log.info("zaiko：已登入")
                return viewer
            await asyncio.to_thread(browser.goto, login_url(url))
        raise ZaikoError("已停止")

    async def _auto_login(self, browser, url: str, ctx: ExtractContext) -> bool:
        opts = ctx.options
        if not (opts.account and opts.password) and log.interactive():
            if not opts.account:
                opts.account = await log.ask("zaiko 帳號（電子郵件或 ID，直接 Enter 改為在瀏覽器手動登入）：")
            if opts.account and not opts.password:
                opts.password = await log.ask("zaiko 密碼（輸入時不會顯示）：", secret=True)
        if not (opts.account and opts.password):
            return False

        await log.info("zaiko：自動登入中…")
        await asyncio.to_thread(browser.goto, login_url(url))
        start = time.monotonic()
        form_at: Optional[float] = None
        announced = hinted = False
        status: dict = {}
        while time.monotonic() - start < LOGIN_READY_WAIT and not ctx.stop.is_set():
            host = urlsplit(await asyncio.to_thread(lambda: browser.current_url)).hostname or ""
            if not (host == "zaiko.io" or host.endswith(".zaiko.io")):
                await asyncio.sleep(POLL)       # 被導到其他網站：不填帳密
                continue
            now = time.monotonic()
            allow = form_at is not None and now - form_at >= FORM_SETTLE
            try:
                status = await asyncio.to_thread(browser.execute_async_script, _FILL_LOGIN,
                                                 opts.account, opts.password, allow)
            except Exception as e:
                status = {"state": f"error: {type(e).__name__}"}
            status = status if isinstance(status, dict) else {"state": str(status)}
            state = status.get("state")
            if state == "clicked":
                return await self._wait_after_submit(browser)
            if state in ("ready", "waiting", "verifying") and form_at is None:
                form_at = now
            if state == "no-form" and now - start > 20:
                await log.warning("zaiko：找不到登入表單，改為手動登入")
                return False
            if state in ("challenge", "verifying"):
                if not announced:
                    await log.info("zaiko：等待 Cloudflare 驗證自動通過後送出登入…")
                    announced = True
                if not hinted and now - start > MANUAL_HINT_AFTER:
                    await log.info("zaiko：驗證尚未自動通過；若瀏覽器中出現勾選框，請手動勾選")
                    hinted = True
            await asyncio.sleep(1)
        await log.warning("zaiko：驗證未完成或無法送出登入表單，改為手動登入")
        return False

    async def _wait_after_submit(self, browser) -> bool:
        end = time.monotonic() + LOGIN_CLICK_WAIT
        while time.monotonic() < end:
            await asyncio.sleep(1)
            current = await asyncio.to_thread(lambda: browser.current_url)
            if "/login" not in current:
                await log.info("zaiko：自動登入成功")
                return True
        await log.warning("zaiko：自動登入失敗（帳號密碼錯誤或需要額外驗證），改為手動登入")
        return False

    # ======================================================================
    # 直播間
    # ======================================================================
    async def _capture_room(self, browser, room: Room,
                            ctx: ExtractContext) -> tuple[Optional[dict], str, tuple[str, str]]:
        """進入直播間（場次對應多種票券時逐一嘗試），等待播放器請求串流；
        回傳 (串流請求, 直播間網址, (大標題, 小標題))"""
        target = None
        for url in room.urls:
            await asyncio.to_thread(browser.goto, url)
            await asyncio.sleep(ROOM_LOAD)
            current = await asyncio.to_thread(lambda: browser.current_url)
            if "/stream/" in current:
                target = url
                break
            await log.debug(f"zaiko：無法進入 {url}（被導向 {current}）")
        if target is None:
            target = room.urls[0]
            await log.warning(f"zaiko：無法進入「{room.label}」的直播間（未購買此場次的票券？），"
                              f"可以在瀏覽器中自行進入並開始播放：{target}")
        else:
            await log.info(f"zaiko：已進入「{room.label}」直播間，等待播放器載入串流（未自動播放時請按播放）")
        await log.state("waiting")
        last_remind = last_reload = time.monotonic()
        while not ctx.stop.is_set():
            try:
                requests = await asyncio.to_thread(browser.drain_media_requests)
                current = await asyncio.to_thread(lambda: browser.current_url)
            except Exception as e:
                raise ZaikoError(f"瀏覽器已關閉或無回應：{type(e).__name__}") from e
            for req in requests:
                if DirectExtractor.detect_kind(req["url"]) in (StreamKind.HLS, StreamKind.DASH):
                    return req, current if "/stream/" in current else target, await self._room_titles(browser)
            now = time.monotonic()
            started = room.start is None or room.start <= datetime.now().astimezone()
            if started and "/stream/" in current and now - last_reload > RELOAD_EVERY:
                await log.debug(f"zaiko：「{room.label}」仍未偵測到串流，重新整理直播間")
                await asyncio.to_thread(browser.goto, current)
                last_reload = now
            if now - last_remind > REMIND_EVERY:
                await log.info(f"zaiko：「{room.label}」仍在等待串流（直播尚未開始，或需要在瀏覽器中按播放）")
                last_remind = now
            await asyncio.sleep(POLL)
        return None, target, ("", "")

    @staticmethod
    async def _room_titles(browser) -> tuple[str, str]:
        try:
            return pages.room_titles(await asyncio.to_thread(lambda: browser.content))
        except Exception:
            return "", ""

    def _renewer(self, browser, room: str, name: str, ctx: ExtractContext):
        """串流網址路徑中的簽章 token 會過期或被播放器換新（tokengenerate），舊網址隨即失效：
        先等播放器自行換發；沒有時重新整理直播間，讓播放器重新取得"""
        async def renew(old: str) -> Optional[str]:
            await log.info(f"zaiko：「{name}」串流網址已失效，從瀏覽器取得新的網址…")
            new = await self._wait_renewed(browser, old, RENEW_PASSIVE_WAIT, ctx)
            if new is None:
                await log.info(f"zaiko：「{name}」重新整理直播間以取得新的串流網址")
                try:
                    await asyncio.to_thread(browser.goto, room)
                except Exception:
                    return None
                new = await self._wait_renewed(browser, old, RENEW_RELOAD_WAIT, ctx)
            if new is None:
                await log.warning(f"zaiko：「{name}」無法取得新的串流網址（請確認瀏覽器仍在直播間播放）")
            return new
        return renew

    @staticmethod
    async def _wait_renewed(browser, old: str, seconds: float, ctx: ExtractContext) -> Optional[str]:
        seen: list[str] = []
        end = time.monotonic() + seconds
        while time.monotonic() < end and not ctx.stop.is_set():
            try:
                requests = await asyncio.to_thread(browser.drain_media_requests)
            except Exception:
                return None
            seen += [r["url"] for r in requests
                     if DirectExtractor.detect_kind(r["url"]) in (StreamKind.HLS, StreamKind.DASH)]
            if new := renewed_url(old, seen):
                return new
            await asyncio.sleep(POLL)
        return None

    # ======================================================================
    # 附件
    # ======================================================================
    @staticmethod
    def _attachments(root: Path, event: dict, viewer: Optional[dict], details: Any, session_id: str,
                     opts) -> list[AttachmentSpec]:
        web = root / "web info"
        items = []
        if event:
            items.append(AttachmentSpec(kind=AttachmentKind.JSON, path=web / "attachments" / "event.json", data=event))
        if details:
            items.append(AttachmentSpec(kind=AttachmentKind.JSON, path=web / "tickets" / "ticket_details.json",
                                        data=details))
        if viewer:
            items.append(AttachmentSpec(kind=AttachmentKind.JSON, path=web / "tickets" / "viewer.json", data=viewer))
        if opts.attachment and event:
            for folder, stem, url in pages.images(event):
                # 網址沒有副檔名：下載後依檔案內容補上
                path = root / "images" / folder / sanitize_filename(stem) if folder else root / "images" / stem
                items.append(AttachmentSpec(kind=AttachmentKind.URL, path=path, url=url, session_id=session_id))
        return items
