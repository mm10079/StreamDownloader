import re
from typing import Optional
from urllib.parse import urlsplit

MEDIA = "https://media.zaiko.io/zaiko"

# 主網域與各主辦單位的子網域（例如 riotmusic-live.zaiko.io）
DOMAIN_RE = r"(?:[a-z0-9-]+\.)*zaiko\.io"
_LANG = r"(?:/(?P<lang>[a-z]{2}(?:-[a-z]+)?))?"
_EVENT_RE = re.compile(r"https?://(?P<host>" + DOMAIN_RE + r")" + _LANG + r"/(?:e/(?P<slug>[^/?#]+)|item/(?P<id>\d+))",
                       re.IGNORECASE)
EVENT_URL_RE = r"https?://" + DOMAIN_RE + r"(?:/[a-z]{2}(?:-[a-z]+)?)?/(?:e/[^/?#]+|item/\d+)"
SITE_RE = r"https?://" + DOMAIN_RE + r"(?:[/?#:]|$)"

# 直播間：zaiko.io/event/{活動 id}/stream/{票券 id}/{場次 id}
_ROOM_RE = re.compile(r"https?://(?:www\.)?zaiko\.io/event/(?P<event>\d+)/stream/(?P<ticket>\d+)/(?P<stream>\d+)",
                      re.IGNORECASE)
ROOM_URL_RE = _ROOM_RE.pattern
# 電子票券：zaiko.io/account/eticket/{代碼}（頁面中 <eticket :ticket-details="..."> 有直播間網址與開始時間）
ETICKET_URL_RE = r"https?://(?:www\.)?zaiko\.io/account/eticket/[^/?#]+"
VALID_URL_RE = "|".join(f"(?:{r})" for r in (EVENT_URL_RE, ROOM_URL_RE, ETICKET_URL_RE))


def parse_room(url: str) -> Optional[dict]:
    """直播間網址 → {event, ticket, stream}"""
    m = _ROOM_RE.search(url or "")
    return {k: m.group(k) for k in ("event", "ticket", "stream")} if m else None


def room_url(event_id, ticket_id, stream_id) -> str:
    return f"https://zaiko.io/event/{event_id}/stream/{ticket_id}/{stream_id}"


def is_eticket(url: str) -> bool:
    return bool(re.search(ETICKET_URL_RE, url or "", re.IGNORECASE))


def renewed_url(old: str, candidates: list[str]) -> Optional[str]:
    """播放器換發的新串流網址：CDN 路徑第一段是簽章 token（例如 /{token}/out/v1/{id}/index.m3u8），
    去掉這段後路徑相同者即為同一個串流；只有同資料夾的其他畫質時，沿用舊網址的檔名"""
    o = urlsplit(old)
    tail = o.path.split("/")[2:]
    if len(tail) < 2:
        return None
    for c in candidates:
        p = urlsplit(c)
        if c != old and p.path.split("/")[2:] == tail:
            return c
    for c in candidates:
        p = urlsplit(c)
        parts = p.path.split("/")
        if c != old and parts[2:-1] == tail[:-1]:
            return p._replace(path="/".join(parts[:-1] + [tail[-1]]), query=o.query).geturl()
    return None


def event_page(event_id) -> str:
    """活動頁（event_item 路由；主網域會導向主辦單位的子網域）"""
    return f"https://zaiko.io/item/{event_id}"


def parse_event_url(url: str) -> Optional[dict]:
    """活動頁網址 → {host, lang, slug, id}"""
    m = _EVENT_RE.search(url)
    if not m:
        return None
    return {"host": m.group("host").lower(), "lang": m.group("lang"), "slug": m.group("slug"), "id": m.group("id")}


def login_url(page_url: str) -> str:
    """與目前頁面相同網域的登入頁（microsite.login 路由：{whitelabel}.zaiko.io/login）"""
    parts = urlsplit(page_url)
    host = parts.netloc if parts.netloc.endswith("zaiko.io") else "zaiko.io"
    return f"https://{host}/login"


def image_url(code: Optional[str]) -> Optional[str]:
    """不帶尺寸參數即為原始畫質"""
    return f"{MEDIA}/{code}" if code else None
