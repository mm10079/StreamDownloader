"""頁面解析（純函式，不做網路請求）

zaiko 是 Inertia.js 網站：頁面資料在 <script data-page="app" type="application/json">，
使用者相關資料（user、viewer）列在 deferredProps，載入頁面後才以 partial reload 另外取得。
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bs4 import BeautifulSoup
from bs4.element import Tag

from .urls import image_url, parse_room, room_url


class ZaikoError(Exception):
    pass


def parse_page(html: str) -> Optional[dict]:
    """Inertia 的頁面物件；沒有則回傳 None"""
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("script", attrs={"data-page": True})
    raw = tag.string if isinstance(tag, Tag) else None
    if raw is None:     # 舊版 Inertia：<div id="app" data-page="...">
        div = soup.find(attrs={"data-page": True, "id": "app"})
        raw = str(div["data-page"]) if isinstance(div, Tag) and div.get("data-page") not in (None, "app") else None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ZaikoError(f"data-page 不是合法的 JSON：{e}") from e


def page_event(page: Optional[dict]) -> Optional[dict]:
    event = ((page or {}).get("props") or {}).get("event")
    return event if isinstance(event, dict) and event.get("id") else None


def login_button(html: str) -> bool:
    """頁首的登入按鈕（未登入時出現）"""
    soup = BeautifulSoup(html, "html.parser")
    return soup.select_one('[data-testid="main-login-button"]') is not None


def logged_in(partial: Optional[dict], html: str = "") -> Optional[bool]:
    """partial：partial reload 取得的頁面物件（props.user）；取不到時以頁首登入按鈕判斷
    True：已登入；False：未登入；None：無法判斷"""
    if isinstance(partial, dict) and "user" in (partial.get("props") or {}):
        return bool(partial["props"]["user"])
    if html and login_button(html):
        return False
    return None


JST = timezone(timedelta(hours=9))


def parse_time(value: Any) -> Optional[datetime]:
    """ISO 字串、Unix 時間，或 {iso, timestamp} 物件"""
    if isinstance(value, dict):
        value = value.get("iso") or value.get("timestamp") or value.get("datetime")
    if isinstance(value, (int, float)) and value > 1e9:
        return datetime.fromtimestamp(value / 1000 if value > 1e12 else value, timezone.utc).astimezone()
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", value):
        try:
            t = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "T", 1))
        except ValueError:
            return None
        return (t if t.tzinfo else t.replace(tzinfo=JST)).astimezone()
    return None


def _stream_start(event: dict, s: dict) -> Optional[datetime]:
    """場次的 datetime_string（例如「11月22日 (週日) 20:30」，日本時間）；年份取自活動開始時間"""
    for key in ("start", "start_time", "starts_at"):
        if t := parse_time(s.get(key)):
            return t
    text = ((s.get("datetime_period") or {}).get("datetime_string")) or ""
    m = re.search(r"(\d{1,2})月\s*(\d{1,2})日.*?(\d{1,2}):(\d{2})", text)
    base = parse_time(((event.get("display_date_period") or {}).get("start")))
    if not m:
        return None
    year = base.astimezone(JST).year if base else datetime.now(JST).year
    try:
        return datetime(year, *map(int, m.groups()), tzinfo=JST).astimezone()
    except ValueError:
        return None


@dataclass
class StreamInfo:
    id: str
    name: str
    has_archive: bool = False
    archive_until: str = ""
    ticket_ids: list[str] = field(default_factory=list)
    start: Optional[datetime] = None


def streams(event: dict) -> list[StreamInfo]:
    items = []
    for s in event.get("streams") or []:
        if not isinstance(s, dict) or s.get("id") is None:
            continue
        until = (s.get("latest_archive_end_time") or {}).get("datetime_string_with_year") or ""
        items.append(StreamInfo(str(s["id"]), s.get("name") or str(s["id"]), bool(s.get("has_archive")), until,
                                [str(t) for t in s.get("ticket_ids") or []], _stream_start(event, s)))
    return items


# ---------------- 直播間 ----------------

@dataclass
class Room:
    stream_id: str
    name: str
    urls: list[str]                     # 候選直播間網址（場次對應多種票券時逐一嘗試）
    start: Optional[datetime] = None
    event_id: str = ""

    @property
    def label(self) -> str:
        """訊息用的顯示名稱（名稱未知時用場次 ID）"""
        return self.name or f"場次 {self.stream_id}"


def rooms_from_event(event: dict) -> list[Room]:
    """活動資料的每個場次 × 對應票券 → 直播間網址"""
    eid = str(event.get("id", ""))
    stream_tickets = {str(t.get("id")) for t in event.get("tickets") or [] if t.get("is_stream")}
    rooms = []
    for s in streams(event):
        tids = [t for t in s.ticket_ids if not stream_tickets or t in stream_tickets] or s.ticket_ids
        if tids:
            rooms.append(Room(s.id, s.name, [room_url(eid, t, s.id) for t in tids], s.start, eid))
    return rooms


def parse_ticket_details(html: str) -> Any:
    """電子票券頁 <eticket :ticket-details="..."> 的 JSON（Vue 屬性）"""
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find(attrs={":ticket-details": True}) or soup.find(attrs={"ticket-details": True})
    if not isinstance(tag, Tag):
        return None
    raw = tag.get(":ticket-details") or tag.get("ticket-details")
    try:
        return json.loads(str(raw))
    except json.JSONDecodeError as e:
        raise ZaikoError(f"ticket-details 不是合法的 JSON：{e}") from e


_START_KEY = re.compile(r"start|open|begin|from", re.IGNORECASE)
_NAME_KEYS = ("name", "stream_name", "title", "ref_name")


def rooms_from_ticket(details: Any) -> list[Room]:
    """在票券資料中找出所有直播間網址；同一層物件中名稱含 start / open 的欄位視為開始時間"""
    found: dict[str, Room] = {}

    def walk(obj: Any, parent_start: Optional[datetime], parent_name: str) -> None:
        if isinstance(obj, list):
            for item in obj:
                walk(item, parent_start, parent_name)
            return
        if not isinstance(obj, dict):
            return
        start = next((t for k, v in obj.items() if _START_KEY.search(k) and (t := parse_time(v))), None) or parent_start
        name = next((str(obj[k]) for k in _NAME_KEYS if isinstance(obj.get(k), str) and obj[k]), "") or parent_name
        for value in obj.values():
            if isinstance(value, str) and (room := parse_room(value)):
                url = room_url(room["event"], room["ticket"], room["stream"])
                if room["stream"] not in found:
                    found[room["stream"]] = Room(room["stream"], name, [url], start, room["event"])
        for value in obj.values():
            if isinstance(value, (dict, list)):
                walk(value, start, name)

    walk(details, None, "")
    return list(found.values())


def images(event: dict) -> list[tuple[str, str, str]]:
    """(子資料夾, 檔名不含副檔名, 網址)：封面與參演者照片（原始畫質）"""
    found = []
    if cover := image_url(event.get("image_code")):
        found.append(("", "cover", cover))
    for p in event.get("performers") or []:
        url = p.get("image_url") or image_url(p.get("image_code"))
        if url and p.get("name"):
            found.append(("performers", str(p["name"]), url))
    return found


_SITE_SUFFIX = re.compile(r"\s*[|｜]\s*ZAIKO(?:\s+LIVE)?\s*$", re.I)


def room_titles(html: str) -> tuple[str, str]:
    """直播間頁面的 (大標題, 小標題)：<title>（去掉「| ZAIKO LIVE」）與 h1[data-testid=stream-title]"""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.find("title")
    main = _SITE_SUFFIX.sub("", title.get_text(" ", strip=True)) if isinstance(title, Tag) else ""
    h1 = soup.find(attrs={"data-testid": "stream-title"})
    sub = h1.get_text(" ", strip=True) if isinstance(h1, Tag) else ""
    return main.strip(), sub.strip()
