"""密碼加密：Windows DPAPI（CryptProtectData）

- 金鑰由 Windows 依「目前登入的使用者帳號」管理，程式與設定檔中都沒有金鑰
- 只有同一台電腦、同一個 Windows 使用者能解密；設定檔被複製到別處或別人登入都無法還原密碼
- 其他作業系統沒有對應的機制，不提供儲存密碼（available() 為 False）
"""
import base64
import sys
from typing import Optional

# 附加熵：只有本程式以相同值才能解密（避免其他程式誤用同一份資料）
_ENTROPY = b"StreamDownloader GUI password v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def available() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(func, data: bytes) -> Optional[bytes]:
        src, _keep1 = _blob(data)
        entropy, _keep2 = _blob(_ENTROPY)
        out = _Blob()
        if not func(ctypes.byref(src), None, ctypes.byref(entropy), None, None,
                    _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def _protect(data: bytes) -> Optional[bytes]:
        return _call(lambda src, _desc, *rest: _crypt32.CryptProtectData(src, "StreamDownloader", *rest), data)

    def _unprotect(data: bytes) -> Optional[bytes]:
        return _call(lambda src, _desc, *rest: _crypt32.CryptUnprotectData(src, None, *rest), data)


def encrypt(password: str) -> str:
    """加密後以 base64 文字回傳，可直接寫入 JSON"""
    if not available():
        raise RuntimeError("此作業系統不支援加密儲存密碼")
    blob = _protect(password.encode("utf-8"))
    if blob is None:
        raise OSError("Windows 無法加密密碼（CryptProtectData 失敗）")
    return base64.b64encode(blob).decode("ascii")


def decrypt(token: str) -> Optional[str]:
    """無法解密（不同使用者 / 電腦、資料損毀）時回傳 None"""
    if not available() or not token:
        return None
    try:
        blob = base64.b64decode(token, validate=True)
    except ValueError:
        return None
    data = _unprotect(blob)
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None
