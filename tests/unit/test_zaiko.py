import asyncio
import html as htmlmod
import json
from datetime import datetime
from pathlib import Path

from streamdl.core.models import AttachmentKind, StreamKind
from streamdl.core.options import Options
from streamdl.extractor import ExtractContext, find_extractor
from streamdl.extractor.adapters.zaiko import extractor as zx
from streamdl.extractor.adapters.zaiko import pages, urls
from streamdl.extractor.adapters.zaiko.extractor import ZaikoExtractor
from streamdl.session import SessionManager
from streamdl.utils import log
from streamdl.utils.paths import sniff_extension

EVENT_URL = "https://riotmusic-live.zaiko.io/zh-hant/e/espera-adhoc-2026"
ETICKET_URL = "https://zaiko.io/account/eticket/TESTCODE0123="
ROOM_DAY = "https://zaiko.io/event/385658/stream/212888/171706"
ROOM_NIGHT = "https://zaiko.io/event/385658/stream/212888/171707"


def event(purchased=False):
    """晝場已開始（2020 年）、夜場尚未開始（2099 年）"""
    return {
        "id": 385658, "name": "ESPERA -AdHoc Live Festival 2026 -", "image_code": "1_4c3y5nm05edga7rojjaeh",
        "display_date_period": {"start": {"iso": "2020-11-22T04:30:00.000000Z"}},
        "performers": [{"id": 1, "name": "白河しらせ", "image_url": "https://media.zaiko.io/zaiko/1_aaa"},
                       {"id": 2, "name": "A/B", "image_code": "1_bbb"}],
        "tickets": [{"id": 212888, "ref_name": "配信チケット", "is_stream": True},
                    {"id": 212887, "ref_name": "VRChat", "is_stream": False}],
        "streams": [{"id": 171706, "name": "配信チケット_昼", "has_archive": True, "ticket_ids": [212888, 212887],
                     "datetime_period": {"datetime_string": "11月22日 (週日) 13:30"},
                     "latest_archive_end_time": {"datetime_string_with_year": "11月29日 (週日) 23:59 JST"}},
                    {"id": 171707, "name": "配信チケット_夜", "has_archive": True, "ticket_ids": [212888],
                     "start": "2099-11-22T20:30:00+09:00"}],
        "has_purchased_tickets": purchased,
    }


def ticket_details():
    return {"ticket": {"id": 1, "ref_name": "配信チケット(ZAIKOでの視聴)"},
            "streams": [{"name": "配信チケット_昼", "start_time": {"iso": "2020-11-22T04:30:00Z"}, "url": ROOM_DAY},
                        {"name": "配信チケット_夜", "starts_at": "2099-11-22 20:30:00",
                         "links": {"watch": ROOM_NIGHT + "?x=1"}}]}


def page_html(ev, login_button=False):
    page = {"component": "Microsite/MicrositeEventItem", "props": {"event": ev}, "version": "v1",
            "deferredProps": {"viewer": ["user", "viewer"]}}
    button = '<a href="/login" data-testid="main-login-button">登入</a>' if login_button else ""
    return (f'<html><body>{button}<script data-page="app" type="application/json">'
            f'{json.dumps(page, ensure_ascii=False).replace("/", chr(92) + "/")}</script></body></html>')


def eticket_html():
    return f'<eticket :ticket-details="{htmlmod.escape(json.dumps(ticket_details()))}"></eticket>'


# ---------------- 網址 ----------------

def test_event_url_matching():
    assert urls.parse_event_url(EVENT_URL) == {"host": "riotmusic-live.zaiko.io", "lang": "zh-hant",
                                               "slug": "espera-adhoc-2026", "id": None}
    assert urls.parse_event_url("https://zaiko.io/item/385658")["id"] == "385658"
    assert urls.parse_event_url("https://riotmusic-live.zaiko.io/e/foo")["slug"] == "foo"
    assert urls.parse_event_url("https://zaiko.io/account/upcoming") is None
    assert not ZaikoExtractor().match("https://zaiko.io/account/upcoming")
    assert ZaikoExtractor().match_site("https://zaiko.io/account/upcoming")
    assert not ZaikoExtractor().match_site("https://notzaiko.io.example.com/")


def test_room_and_eticket_urls():
    assert urls.parse_room(ROOM_DAY) == {"event": "385658", "ticket": "212888", "stream": "171706"}
    assert urls.room_url(385658, 212888, 171706) == ROOM_DAY
    assert urls.is_eticket(ETICKET_URL)
    for u in (ROOM_DAY, ETICKET_URL, EVENT_URL, "https://zaiko.io/item/385658"):
        assert isinstance(find_extractor(u), ZaikoExtractor), u


def test_login_url_and_images():
    assert urls.login_url(EVENT_URL) == "https://riotmusic-live.zaiko.io/login"
    assert urls.login_url(ETICKET_URL) == "https://zaiko.io/login"
    assert urls.image_url("1_x") == "https://media.zaiko.io/zaiko/1_x"
    assert pages.images(event()) == [
        ("", "cover", "https://media.zaiko.io/zaiko/1_4c3y5nm05edga7rojjaeh"),
        ("performers", "白河しらせ", "https://media.zaiko.io/zaiko/1_aaa"),
        ("performers", "A/B", "https://media.zaiko.io/zaiko/1_bbb"),
    ]


# ---------------- 頁面 ----------------

def test_parse_page_script_and_legacy_div():
    ev = event()
    assert pages.page_event(pages.parse_page(page_html(ev)))["id"] == 385658
    legacy = f'<div id="app" data-page="{htmlmod.escape(json.dumps({"props": {"event": ev}}))}"></div>'
    assert pages.page_event(pages.parse_page(legacy))["name"] == ev["name"]
    assert pages.parse_page("<html></html>") is None


def test_login_state():
    assert pages.logged_in({"props": {"user": {"id": 1}}}) is True
    assert pages.logged_in({"props": {"user": None}}, page_html(event())) is False
    assert pages.logged_in(None, page_html(event(), login_button=True)) is False
    assert pages.logged_in(None, page_html(event())) is None


def test_rooms_from_event_and_start_time():
    rooms = pages.rooms_from_event(event())
    # 非直播票（VRChat）不產生直播間網址
    assert [(r.stream_id, r.name, r.urls) for r in rooms] == [
        ("171706", "配信チケット_昼", [ROOM_DAY]), ("171707", "配信チケット_夜", [ROOM_NIGHT])]
    assert rooms[0].start == datetime.fromisoformat("2020-11-22T13:30:00+09:00")
    assert rooms[1].start.year == 2099


def test_ticket_details_rooms():
    rooms = pages.rooms_from_ticket(pages.parse_ticket_details(eticket_html()))
    assert [(r.stream_id, r.name, r.event_id) for r in rooms] == [
        ("171706", "配信チケット_昼", "385658"), ("171707", "配信チケット_夜", "385658")]
    assert rooms[0].start == datetime.fromisoformat("2020-11-22T13:30:00+09:00")
    assert rooms[1].urls == [ROOM_NIGHT]
    assert rooms[1].start.year == 2099
    assert pages.parse_ticket_details("<html></html>") is None


def test_sniff_extension(tmp_path):
    for data, ext in ((b"\xff\xd8\xff\xe0", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"),
                      (b"RIFF\0\0\0\0WEBPVP8 ", ".webp"), (b"???", ".bin")):
        p = tmp_path / "x"
        p.write_bytes(data)
        assert sniff_extension(p) == ext


# ---------------- 流程（假瀏覽器） ----------------

class FakeZaikoBrowser:
    def __init__(self, purchased=True, logged_in=True, media_after=3, room_title="ESPERA 直播間標題"):
        self.room_title = room_title
        self.purchased = purchased
        self.logged_in = logged_in
        self.media_after = media_after
        self.url = ""
        self.visited = []
        self.drains = 0
        self.filled = []
        self.waited = 0

    def goto(self, url):
        self.visited.append(url)
        self.url = url
        if ("/eticket/" in url or "/stream/" in url) and not self.logged_in:
            self.url = "https://zaiko.io/login"       # 需要登入的頁面

    @property
    def current_url(self):
        return self.url

    @property
    def content(self):
        if "/login" in self.url:
            return "<html><form><input id='identifier-input'></form></html>"
        if "/eticket/" in self.url:
            return eticket_html()
        if "/stream/" in self.url:          # 直播間：大標題在 <title>，小標題在 stream-title
            sub = "昼の部" if self.url.endswith("171706") else "夜の部"
            return (f'<html><head><title data-inertia="">{self.room_title} | ZAIKO LIVE</title></head><body>'
                    f'<h1 class="truncate" data-testid="stream-title"><!--[--><!--[-->{sub}<!--]--><!--]--></h1>'
                    '</body></html>')
        return page_html(event(self.purchased), login_button=not self.logged_in)

    @property
    def cookies(self):
        return []

    @property
    def user_agent(self):
        return "UA"

    def execute_async_script(self, script, *args):
        if "X-Inertia" in script:
            if "/stream/" in self.url or "/eticket/" in self.url:
                return None         # 非 Inertia 頁面
            return {"props": {"user": {"id": 9} if self.logged_in else None,
                              "viewer": {"tickets": [212888]} if self.logged_in else None}}
        if "identifier-input" in script:
            if not args[2]:             # 表單剛出現：先等驗證元件載入，不點擊
                self.waited += 1
                return {"state": "ready", "turnstile": True}
            self.filled.append(args[:2])
            self.logged_in = True
            self.url = "https://zaiko.io/"      # 送出後離開登入頁
            return {"state": "clicked", "turnstile": True}
        return None

    def drain_media_requests(self):
        if "/stream/" not in self.url:
            return []
        self.drains += 1
        if self.drains < self.media_after:
            return []
        return [{"url": "https://cdn.example/live/master.m3u8?token=1", "headers": {"Referer": "https://zaiko.io/"},
                 "document_url": "https://player.example/embed"}]

    def set_label(self, label):
        pass

    def close(self):
        pass


def make_ctx(fake, tmp_path, **opts):
    ctx = ExtractContext(options=Options(output=tmp_path, **opts), sessions=SessionManager())

    async def new_browser(headless=None, profile=False):
        ctx.browsers.append(fake)
        return fake

    ctx.new_browser = new_browser
    return ctx


def run(fake, tmp_path, monkeypatch, url=EVENT_URL, **opts):
    monkeypatch.setattr(zx, "POLL", 0)
    monkeypatch.setattr(zx, "FORM_SETTLE", 0)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(zx.asyncio, "sleep", lambda s: real_sleep(0))

    async def main():
        log.INTERACTIVE.set(False)
        return await ZaikoExtractor().extract(url, make_ctx(fake, tmp_path, **opts))
    return asyncio.run(main())


def test_event_page_enters_started_room(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser()
    job = run(fake, tmp_path, monkeypatch)
    assert job.title == "ESPERA -AdHoc Live Festival 2026 -"     # 活動資料優先，不用直播間標題
    assert job.output_dir == tmp_path / "ESPERA -AdHoc Live Festival 2026 -"
    [s] = job.streams                   # 夜場尚未開始，只下載晝場
    assert s.kind == StreamKind.HLS and s.url.endswith("master.m3u8?token=1")
    assert s.title == "配信チケット_昼" and s.extras["stream_id"] == "171706"
    assert ROOM_DAY in fake.visited and ROOM_NIGHT not in fake.visited
    paths = {str(a.path).replace("\\", "/"): a for a in job.attachments}
    assert paths["配信チケット_昼/web info/attachments/event.json"].kind is AttachmentKind.JSON
    assert paths["配信チケット_昼/web info/tickets/viewer.json"].data == {"tickets": [212888]}
    assert paths["配信チケット_昼/images/cover"].url == "https://media.zaiko.io/zaiko/1_4c3y5nm05edga7rojjaeh"
    assert "配信チケット_昼/images/performers/A⧸B" in paths


def test_eticket_page(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser()
    job = run(fake, tmp_path, monkeypatch, ETICKET_URL)
    [s] = job.streams
    assert s.title == "配信チケット_昼"
    assert "https://zaiko.io/item/385658" in fake.visited       # 活動資料（附件）
    names = {Path(a.path).name for a in job.attachments}
    assert {"ticket_details.json", "event.json"} <= names


def test_room_url_with_auto_login(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser(logged_in=False)
    job = run(fake, tmp_path, monkeypatch, ROOM_NIGHT, account="acc", password="pw")
    assert fake.filled == [("acc", "pw")]
    assert fake.waited == 1             # 表單出現後先等待一輪才送出
    assert "https://zaiko.io/login" in fake.visited
    [s] = job.streams                   # 直接指定直播間：不論開始時間
    assert s.title == "配信チケット_夜" and s.extras["room"] == ROOM_NIGHT


def test_not_purchased(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser(purchased=False)
    job = run(fake, tmp_path, monkeypatch)
    assert job.streams == [] and fake.drains == 0
    assert any(Path(a.path).name == "event.json" for a in job.attachments)


def test_room_titles_used_when_event_data_missing(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser()
    real = pages.page_event
    monkeypatch.setattr(pages, "page_event", lambda page: None if fake.url.endswith("/item/385658") else real(page))
    monkeypatch.setattr(zx, "PAGE_LOAD_WAIT", 0)
    job = run(fake, tmp_path, monkeypatch, ROOM_NIGHT)      # 活動頁讀取失敗 → 改用直播間頁面的標題
    assert job.title == "ESPERA 直播間標題"
    [s] = job.streams
    assert s.title == "夜の部"


def test_room_titles_parse():
    html = ('<title data-inertia="">ESPERA -AdHoc Live Festival 2026 - | ZAIKO LIVE</title>'
            '<h1 data-testid="stream-title"><!--[--><!--[-->配信チケット_昼<!--]--><!--]--></h1>')
    assert pages.room_titles(html) == ("ESPERA -AdHoc Live Festival 2026 -", "配信チケット_昼")
    assert pages.room_titles("<html></html>") == ("", "")


def test_no_media_room_url_without_login_or_purchase(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser(purchased=False, logged_in=False)
    job = run(fake, tmp_path, monkeypatch, ROOM_NIGHT, media=False)
    assert job.streams == [] and fake.drains == 0
    assert not any("/stream/" in u for u in fake.visited)          # 不進入直播間
    assert not any("/login" in u for u in fake.visited)            # 沒有帳密時不等待登入
    assert fake.visited[0] == "https://zaiko.io/item/385658"       # 改開活動頁
    paths = {str(a.path).replace("\\", "/") for a in job.attachments}
    assert "web info/attachments/event.json" in paths and "images/cover" in paths


def test_no_media_event_page_purchased(tmp_path, monkeypatch):
    fake = FakeZaikoBrowser()
    job = run(fake, tmp_path, monkeypatch, media=False)
    assert job.streams == [] and fake.drains == 0
    assert not any("/stream/" in u for u in fake.visited)
    paths = {str(a.path).replace("\\", "/"): a for a in job.attachments}
    assert paths["web info/tickets/viewer.json"].data == {"tickets": [212888]}     # 已登入時仍保存帳號的票券資訊
