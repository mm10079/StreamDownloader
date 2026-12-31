"""Cookie 轉換工具。

所有 cookie 一律以 http.cookiejar.Cookie 保存完整屬性（domain / path / secure / expires），
避免舊版只複製 name=value 導致 cookie 被送到錯誤網域的問題。
"""
import json
import urllib.request
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Iterable, Optional


def make_cookie(
    name: str,
    value: str,
    domain: str = "",
    path: str = "/",
    secure: bool = False,
    expires: Optional[int] = None,
    http_only: bool = False,
) -> Cookie:
    return Cookie(
        version=0, name=name, value=value,
        port=None, port_specified=False,
        domain=domain, domain_specified=bool(domain), domain_initial_dot=domain.startswith("."),
        path=path or "/", path_specified=True,
        secure=secure, expires=expires, discard=expires is None,
        comment=None, comment_url=None,
        rest={"HttpOnly": ""} if http_only else {},
    )


# ---------- 瀏覽器（Selenium / CDP / 擴充功能匯出的格式）----------

def from_browser(cookies: Iterable[dict]) -> list[Cookie]:
    result = []
    for c in cookies:
        # Selenium 用 expiry、擴充功能匯出用 expirationDate、CDP / Puppeteer 用 expires（-1 為工作階段 cookie）
        expiry = next((c[k] for k in ("expiry", "expirationDate", "expires") if c.get(k)), None)
        result.append(make_cookie(
            name=c["name"], value=c["value"],
            domain=c.get("domain", ""), path=c.get("path", "/"),
            secure=bool(c.get("secure")), expires=int(expiry) if expiry and expiry > 0 else None,
            http_only=bool(c.get("httpOnly")),
        ))
    return result


def to_browser(jar: CookieJar) -> list[dict]:
    result = []
    for c in jar:
        item = {"name": c.name, "value": c.value or "", "domain": c.domain, "path": c.path, "secure": c.secure}
        if c.expires:
            item["expiry"] = int(c.expires)
        result.append(item)
    return result


# ---------- Netscape cookies.txt ----------

def parse_netscape(text: str) -> list[Cookie]:
    result = []
    for line in text.splitlines():
        http_only = False
        if line.startswith("#HttpOnly_"):
            line, http_only = line[len("#HttpOnly_"):], True
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.rstrip("\n").split("\t")
        if len(parts) != 7:
            continue
        domain, _flag, path, secure, expires, name, value = parts
        result.append(make_cookie(
            name, value, domain=domain, path=path,
            secure=secure.upper() == "TRUE",
            expires=int(expires) if expires.isdigit() and int(expires) > 0 else None,
            http_only=http_only,
        ))
    return result


def to_netscape(jar: CookieJar) -> str:
    lines = ["# Netscape HTTP Cookie File"]
    for c in jar:
        prefix = "#HttpOnly_" if c.has_nonstandard_attr("HttpOnly") else ""
        lines.append("\t".join([
            prefix + c.domain,
            "TRUE" if c.domain.startswith(".") else "FALSE",
            c.path,
            "TRUE" if c.secure else "FALSE",
            str(int(c.expires or 0)),
            c.name,
            c.value or "",
        ]))
    return "\n".join(lines) + "\n"


def parse_header_string(text: str, domain: str = "") -> list[Cookie]:
    """'a=1; b=2' 形式；沒有網域資訊，因此需要指定 domain"""
    result = []
    for pair in text.split(";"):
        if "=" in pair:
            name, value = pair.split("=", 1)
            result.append(make_cookie(name.strip(), value.strip(), domain=domain))
    return result


# ---------- JSON（瀏覽器擴充功能匯出）----------

def parse_json(text: str, default_domain: str = "") -> list[Cookie]:
    """[{name, value, domain, ...}] 或 {"cookies": [...]}。錯誤訊息不可包含 cookies 內容"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"cookies 的 JSON 格式錯誤（第 {e.lineno} 行第 {e.colno} 個字元），請確認是否完整複製") from None
    if isinstance(data, dict):
        data = data.get("cookies", [data])
    if not isinstance(data, list):
        raise ValueError("cookies 的 JSON 應該是陣列")
    items = []
    for number, item in enumerate(data, 1):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) \
                or not isinstance(item.get("value"), str):
            raise ValueError(f"cookies 第 {number} 筆缺少文字欄位 name / value")
        if any(ch in item["name"] + item["value"] for ch in "\r\n\t"):
            raise ValueError(f"cookies 第 {number} 筆的 name / value 含有換行或定位字元")
        for key in ("expiry", "expirationDate", "expires"):
            if item.get(key) is not None and type(item[key]) not in (int, float):
                raise ValueError(f"cookies 第 {number} 筆的 {key} 不是數字")
        if item["name"]:
            domain = item.get("domain") or default_domain
            items.append({**item, "domain": str(domain), "path": str(item.get("path") or "/")})
    if not items:
        raise ValueError("cookies 的 JSON 沒有任何可用的項目")
    return from_browser(items)


def _is_file(source: str) -> bool:
    """貼上的內容很長或有多行時不可拿去查檔案系統（Windows 會丟出例外）"""
    if not source or len(source) > 1024 or "\n" in source or source.lstrip()[:1] in ("[", "{"):
        return False
    try:
        return Path(source).is_file()
    except (OSError, ValueError):
        return False


def is_cookie_path(source: str) -> bool:
    """是檔案路徑（可明文保存）而不是 cookies 內容。標頭字串與 JSON / Netscape 內容都不會通過"""
    if _is_file(source):
        return True
    return len(source) <= 1024 and not any(c in source for c in "=\n\t\"{[")


def parse_cookies(text: str, default_domain: str = "") -> list[Cookie]:
    """內容（非路徑）：JSON、Netscape cookies.txt 或 'a=1; b=2'"""
    text = text.lstrip("\ufeff").strip()
    if text[:1] in ("[", "{"):
        return parse_json(text, default_domain)
    result = parse_netscape(text) if "\t" in text else parse_header_string(text, default_domain)
    if not result:
        raise ValueError("無法辨識 cookies：請使用 JSON、Netscape cookies.txt 或 'a=1; b=2'")
    return result


def load_user_cookies(source: str, default_domain: str = "") -> list[Cookie]:
    """使用者輸入的 --cookies：檔案路徑或內容；無法辨識時丟出 ValueError"""
    source = source.strip()
    if not source:
        return []
    if _is_file(source):
        try:
            return parse_cookies(Path(source).read_text(encoding="utf-8-sig"), default_domain)
        except UnicodeDecodeError:
            raise ValueError("cookies 檔案不是 UTF-8 文字檔") from None
    if is_cookie_path(source):
        raise ValueError("找不到 cookies 檔案，或內容無法辨識")
    return parse_cookies(source, default_domain)


def cookie_header(jar: CookieJar, url: str) -> str:
    """依 RFC 規則（網域 / 路徑 / secure / 過期）算出某網址該送的 Cookie 標頭"""
    req = urllib.request.Request(url)
    jar.add_cookie_header(req)
    return req.get_header("Cookie", "")
