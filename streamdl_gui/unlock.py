"""以代碼解鎖的 GUI 功能

目的只是避免一般使用者隨手啟用（例如回溯會下載播放清單以外的大量片段），不是安全機制：
CLI 參數仍然存在，設定檔也能直接修改。程式中只存代碼的 SHA-256，不存代碼本身。

新增功能：在 FEATURES 加上名稱，並把代碼的雜湊加入 _CODES（一組代碼可解鎖多個功能）：
    python -c "from streamdl_gui.unlock import code_hash; print(code_hash('代碼'))"
"""
import hashlib
import unicodedata
from typing import Iterable

# 功能名稱 → 顯示名稱
FEATURES: dict[str, str] = {
    "backfill": "回溯較早片段",
    "plugins": "外掛資料夾",
}

# 代碼雜湊 → 解鎖的功能
_CODES: dict[str, tuple[str, ...]] = {
    "170340ee0bacc4f5138b53531e775e68aaf82f715fa4e4bfb351cd420046e93b": ("backfill",),
    "fbe897ce73b630b83e2464f43fecf968349b2f72f731c7784cd7c3baf115c95b": ("backfill", "plugins"),
}


def code_hash(code: str) -> str:
    normalized = unicodedata.normalize("NFKC", code).strip()
    return hashlib.sha256(f"streamdl-unlock:{normalized}".encode("utf-8")).hexdigest()


def features_for(code: str) -> tuple[str, ...]:
    """代碼可解鎖的功能；代碼不正確時為空"""
    return _CODES.get(code_hash(code), ())


def known(features: Iterable) -> list[str]:
    """過濾設定檔中的功能名稱，只保留存在的功能"""
    return sorted({f for f in features if isinstance(f, str) and f in FEATURES})
