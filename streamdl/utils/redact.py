"""記錄檔的敏感資訊遮蔽

記錄檔會被使用者貼到 issue 或聊天中，寫入前一律遮蔽：
- 網址：帳密（user:pass@）、像簽章 / token 的查詢參數值、像簽章的長路徑段（例如 zaiko 的 CloudFront token）
- 標頭：Cookie / Set-Cookie / Authorization
- 32 碼 hex（AES / CENC 金鑰）：只留前 4 碼
- 電子郵件：只留第一個字元與網域
- 使用者資料夾（含 Windows 使用者名稱）→ %USERPROFILE%
- Options：密碼、cookies、金鑰、aria2 密鑰、代理帳密、帳號
"""
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from ..session.cookies import is_cookie_path

MASK = "***"

_URL = re.compile(r"""https?://[^\s"'<>（）「」\]\[]+""")
_SENSITIVE_PARAM = re.compile(
    r"token|sig|signature|policy|key|auth|session|hmac|hash|secret|pass|credential|acl|hdn|jwt", re.I)
_SIGNED_SEGMENT = re.compile(r"^[A-Za-z0-9_\-~.=+]{40,}$")
_HEADER = re.compile(r"(?i)\b(cookie|set-cookie|authorization)(\s*[:=]\s*)([^\r\n]+)")
_HEX32 = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{4})[0-9a-fA-F]{28}(?![0-9a-fA-F])")
_EMAIL = re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")


def mask_email(text: str) -> str:
    return _EMAIL.sub(lambda m: f"{m.group(1)}{MASK}@{m.group(2)}", text)


def redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{MASK}@{netloc.rsplit('@', 1)[1]}"
    segments = [MASK if _SIGNED_SEGMENT.match(seg) else seg for seg in parts.path.split("/")]
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = "&".join(f"{quote(k, safe='-_.~')}={MASK if _SENSITIVE_PARAM.search(k) and v else quote(v, safe='-_.~/:')}"
                         for k, v in pairs)
    return urlunsplit((parts.scheme, netloc, "/".join(segments), query, parts.fragment))


def _home_pattern() -> "re.Pattern[str] | None":
    home = str(Path.home()).rstrip("\\/")
    if len(home) < 4:
        return None
    variants = {home, home.replace("\\", "/")}
    alternatives = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
    return re.compile(f"(?:{alternatives})(?![\\w.-])", re.I)     # 不比對 C:\\Users\\名稱X 之類的其他使用者


_HOME = _home_pattern()


def redact_text(text: str) -> str:
    """寫入記錄檔前遮蔽敏感資訊；使用者資料夾改為 %USERPROFILE%（路徑含 Windows 使用者名稱）"""
    if not text:
        return text
    if _HOME is not None:
        text = _HOME.sub("%USERPROFILE%", text)
    text = _HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    text = _URL.sub(lambda m: redact_url(m.group(0)), text)
    text = _HEX32.sub(lambda m: f"{m.group(1)}…", text)
    return mask_email(text)


def redact_options(options: dict[str, Any]) -> dict[str, Any]:
    """Options.model_dump() → 可寫入記錄檔的版本"""
    out: dict[str, Any] = {}
    for name, value in options.items():
        if name == "accounts" and value is not None:
            out[name] = f"{MASK}（{'、'.join(value) or '無'}）"
        elif value in ("", None) or isinstance(value, bool):
            out[name] = value
        elif name in ("password", "aria2_secret"):
            out[name] = MASK
        elif name == "key":
            out[name] = f"{MASK}（{len(str(value).split(','))} 組）"
        elif name == "cookies":
            out[name] = str(value) if is_cookie_path(str(value)) else f"{MASK}（{len(str(value))} 字元）"
        elif name == "account":
            out[name] = mask_email(str(value)) if "@" in str(value) else str(value)[:1] + MASK
        elif name in ("proxy", "url", "referer", "aria2_rpc"):
            out[name] = redact_text(str(value))
        else:
            out[name] = str(value) if isinstance(value, Path) else value
    return out


_SECRET_FLAGS = {"--password", "--cookies", "--key", "--aria2-secret", "--account", "--proxy"}


def redact_argv(argv: list[str]) -> list[str]:
    out: list[str] = []
    hide_next = False
    for arg in argv:
        if hide_next:
            out.append(MASK)
            hide_next = False
            continue
        flag, eq, _ = arg.partition("=")
        if flag in _SECRET_FLAGS:
            if eq:
                out.append(f"{flag}={MASK}")
            else:
                out.append(arg)
                hide_next = True
            continue
        out.append(redact_text(arg))
    return out
