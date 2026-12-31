import os
from pathlib import Path
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..driver.browser.profile import default_profile_dir
from .keys import parse_keys

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


class Options(BaseModel):
    """使用者層級的設定，由 CLI 或其他前端填入，整個流程唯讀"""
    model_config = ConfigDict(extra="forbid")      # API 傳入拼錯的參數名稱時直接報錯，而不是默默忽略
    url: str = ""
    title: str = Field(default="media", description="無法從網站取得標題時使用的檔名")
    output: Path = Field(default=Path("downloads"), description="輸出資料夾")

    # 網路 / Session（只在直接下載串流網址時使用，網站提取器會自行決定）
    referer: str = Field(default="", description="Referer 標頭（直接下載串流網址時使用）")
    user_agent: str = Field(default=DEFAULT_USER_AGENT, description="User-Agent（使用瀏覽器時以瀏覽器實際值為準）")
    cookies: str = Field(default="", description="cookies 檔案路徑（Netscape 或 JSON）、JSON 內容或 'a=1; b=2' 字串")
    proxy: Optional[str] = Field(default=None, description="代理伺服器，例如 http://127.0.0.1:8080")

    # 下載
    fetcher: str = Field(default="httpx", description="httpx / aria2 / curl / browser")
    concurrency: int = Field(default=8, description="全域同時下載數")
    per_host: int = Field(default=6, description="單一主機同時下載數")
    retries: int = Field(default=5, description="每個片段的重試次數")
    quality: int = Field(default=0, description="畫質序號，0 為最高，數字越大畫質越低（HLS / DASH 影像軌）")
    quality_mode: Literal["index", "highest", "lowest", "ask"] = Field(
        default="index", description="畫質選擇方式：index 依 --quality 的序號、highest 最高、lowest 最低、ask 讀到清單時詢問"
                                     "（無法詢問時改依 --quality）")
    backfill: bool = Field(default=False, description="嘗試回溯播放清單以外的較早片段")
    backfill_distance: int = Field(default=10000, description="連續序號時往回搜尋的最大距離")
    decrypt: bool = Field(default=False, description="下載中同步解密片段")
    key: str = Field(default="", description="解密金鑰（hex）：KID:KEY，不知道 KID 時可只填 KEY；多組以逗號分隔。"
                                              "也可填金鑰檔路徑（每行一組，可混用 hex / UUID / base64 / ClearKey JSON / 16 bytes 二進位）。"
                                              "不確定哪一組正確時可全部列出，會依 KID 對應或以實際片段試解自動選出")
    merge: bool = Field(default=True, description="完成後以 ffmpeg 合併")
    keep_backup: bool = Field(default=True, description="保留 backup 資料夾（原始片段、播放清單、續傳狀態）。"
                                                         "關閉時在串流成功完成後刪除；有開啟同步解密（--decrypt）時保留解密後的檔案")
    ffmpeg: str = Field(default="ffmpeg", description="ffmpeg 路徑（exe 版已內嵌）")

    # 直播監控
    live_idle_limit: int = Field(default=10, description="連續幾次輪詢沒有新片段就視為結束")
    live_error_limit: int = Field(default=10, description="連續幾次讀取播放清單失敗就視為結束")

    # aria2
    aria2_rpc: str = Field(default="http://localhost:6800/jsonrpc", description="aria2 RPC 位址（--fetcher aria2）")
    aria2_secret: str = Field(default="", description="aria2 RPC 密鑰")

    # 網站帳號（建議用環境變數 STREAMDL_ACCOUNT / STREAMDL_PASSWORD，避免密碼出現在指令或 .cmd 檔）
    account: str = Field(default_factory=lambda: os.environ.get("STREAMDL_ACCOUNT", ""), description="網站登入帳號")
    password: str = Field(default_factory=lambda: os.environ.get("STREAMDL_PASSWORD", ""), description="網站登入密碼")

    # 依網站分別提供的帳密（API / GUI 用，CLI 沒有對應參數）：{提取器名稱: {"account": …, "password": …}}
    # 提供時（即使是空的）account / password 不再使用：每個網站提取器只拿得到自己的那一組
    accounts: Optional[dict[str, dict[str, str]]] = Field(default=None, repr=False, description="各網站帳密")

    # 網站內容
    media: bool = Field(default=True, description="下載影音串流")
    attachment: bool = Field(default=True, description="下載附件（留言、禮物、票券資訊、圖片等）")
    skip: str = Field(default="", description="略過的網址或 ID，以逗號分隔")
    wait: bool = Field(default=True, description="直播尚未開始時等待開播")
    plugins: str = Field(default="", description="外部外掛資料夾（載入其中名稱以 streamdl_ 開頭的套件），多個以分號 ; 分隔")

    # 除錯 / 記錄
    verbose: bool = Field(default=False, description="在畫面顯示詳細的除錯訊息（含程式位置），回報問題時請開啟")
    log_file: bool = Field(default=True, description="每次執行寫入詳細記錄檔（含完整錯誤追蹤，密碼等敏感資訊會遮蔽），回報問題時請附上")
    log_dir: str = Field(default="", description="記錄檔資料夾，預設為「文件\\StreamDownloader\\logs」")

    # 瀏覽器
    browser: Literal["auto", "always", "never"] = Field(
        default="auto", description="auto：網站需要時才開；always：以瀏覽器維持 session；never：完全不開")
    chrome_path: str = Field(default="", description="Chrome 執行檔路徑，預設自動尋找已安裝的 Chrome")
    chrome_profile: str = Field(default_factory=default_profile_dir,
                                description="固定的瀏覽器設定檔資料夾：保留登入狀態與自行安裝的擴充功能（如 VPN），"
                                            "同時開啟多個瀏覽器時後續的瀏覽器使用它的副本；填 none 改用每次全新的暫存設定檔")
    headless: bool = Field(default=False, description="瀏覽器無頭模式（需要手動登入或操作時無效）")
    keep_browser: bool = Field(default=True, description="全部任務結束後保持瀏覽器開啟（可繼續觀看直播），按 Enter 才關閉；"
                                                         "僅在終端機互動模式下有效")

    @field_validator("chrome_profile")
    @classmethod
    def _normalize_profile(cls, value: str) -> str:
        return "" if value.strip().lower() in ("", "none", "temp") else value

    @field_validator("plugins", mode="before")
    @classmethod
    def _join_plugins(cls, value):
        """API / GUI 可直接傳入資料夾清單"""
        if isinstance(value, (list, tuple)):
            return ";".join(str(v) for v in value)
        return str(value) if isinstance(value, Path) else value

    @field_validator("key")
    @classmethod
    def _normalize_key(cls, value: str) -> str:
        """讀取金鑰檔、辨識各種寫法，統一為「KID:KEY,KEY」（小寫 hex）；無法辨識時在建立 Options 時就報錯"""
        return ",".join(f"{kid}:{key}" if kid else key for kid, key in parse_keys(value))

    @property
    def key_list(self) -> list[tuple[str, str]]:
        """全部金鑰 [(kid, key)]，保留順序與未指定 KID 的多組金鑰"""
        return [(kid, key) for kid, _, key in (item.rpartition(":") for item in self.key.split(",") if item)]

    @property
    def key_map(self) -> dict[str, str]:
        """{kid: key}；未指定 KID 的金鑰放在 "" """
        return dict(self.key_list)

    @property
    def plugin_dirs(self) -> list[Path]:
        return [Path(p.strip().strip('"')) for p in self.plugins.split(";") if p.strip().strip('"')]

    @property
    def skip_set(self) -> set[str]:
        return {s.strip() for s in self.skip.split(",") if s.strip()}
