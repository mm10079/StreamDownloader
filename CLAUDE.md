# StreamDownloader（streamdl）專案說明

給 Claude Code 與接手開發者的工作階段交接文件。最後更新：2026-12-20。
**一律以繁體中文回覆使用者。**

## 專案概要

- HLS（m3u8）/ DASH（mpd）串流下載器：直播監控、斷點續傳、回溯較早片段、AES-128 / CENC 解密、ffmpeg 合併。
- 網站適配器：ZAN-LIVE、SINGULAR LIVE、zaiko、Twitter（X）Space；沒有適配器時以「直接網址」或「瀏覽器監控」處理。
- 形式：CLI（`streamdl` / `python -m streamdl`）、Windows exe（內嵌 ffmpeg）、Python 套件（`streamdl.download()`）、簡易 GUI（`streamdl-gui` / `python -m streamdl_gui`，獨立套件 `streamdl_gui/`）。
- Repo：`github.com/mm10079/StreamDownloader`（公開；私人功能不可 commit 進來）。目前版本 **0.6.0**（`streamdl/__init__.py` 是唯一的版本來源，`setup.py` 會讀取）。
- 舊版專案（僅供參考，不再開發）：`M:\自製資料\開發中\專案進行中\m3u8下載器`。

## 新設備環境設定

```bash
git clone https://github.com/mm10079/StreamDownloader
pip install -e ".[browser,dev]"     # browser = undetected-chromedriver；dev = pytest、pyinstaller
python -m pytest                     # 不需要網路、Chrome 或 ffmpeg
```

- 需要：Python 3.11+、ffmpeg（PATH 或 `--ffmpeg`）、Google Chrome（瀏覽器相關功能）。
- 專案若放在網路磁碟，git 會出現 dubious ownership：指令加 `git -c safe.directory=*`，或 `git config --global --add safe.directory '*'`。
- GitHub CLI 在 Windows 的 Git Bash 可能不在 PATH：`"C:\Program Files\GitHub CLI\gh.exe"`。
- ZAN-LIVE / SINGULAR LIVE 帳密：環境變數 `STREAMDL_ACCOUNT` / `STREAMDL_PASSWORD`（PowerShell 用 `$env:X="..."`，不是 `set`），或執行時輸入。**不要把帳密寫進任何檔案或 commit。**

## 架構（`streamdl/`）

```
cli.py / api.py → core/pipeline.py：find_extractor → extract() → MediaJob → protocol.run() → ffmpeg 合併
extractor/      網站適配器（adapters/ 下的 InfoExtractor 子類別會自動載入，priority 小者先比對）
session/        Session：唯一的 CookieJar + headers + proxy；refresh() single-flight；瀏覽器可為 cookie 權威
fetcher/        把一個網址抓成一個檔案（httpx 預設 / curl / browser / aria2），並行限制在這層
protocol/       hls/、dash/、file/：解析清單、片段、加密、直播輪詢、本地清單
backfill/       回溯：由片段網址推出 {num} 模板並探測更早片段（預設關閉，--backfill 開啟）
postprocess/    ffmpeg 合併 / 封裝（含進度）、CENC 解密（cenc / cbcs，內建實作）
core/store.py   片段狀態 store.json（續傳）；core/result.py 回傳給 API 的結果
driver/         undetected-chromedriver（uc.py）、CDP 網路監聽（cdp_watch.py）、設定檔工具（profile.py）
utils/          console（Rich）、log（訊息 / 詢問）、reporters（logging / progress_hook）、paths
```

`streamdl_gui/`（獨立套件，只依賴 `streamdl` 的公開 API）：
```
assets/icon.ico 程式圖示（兩個 exe 的檔案圖示、GUI 視窗圖示；setup.py 的 package_data 與 GUI spec 的 datas 帶入）
app.py          tkinter 視窗：表單 ⇄ Options、進度 Treeview、訊息區、詢問對話框
runner.py       背景執行緒自己的事件迴圈跑 adownload；事件與詢問經 queue 交給 GUI 執行緒
config.py       設定檔「文件\StreamDownloader\config.json」（SHGetKnownFolderPath，跟著被移動的文件資料夾）
secret.py       記住密碼的加密 / 解密（DPAPI，ctypes 呼叫 CryptProtectData）
unlock.py       以代碼解鎖的功能（回溯、外掛資料夾）：只存代碼的 SHA-256；已解鎖清單存在設定檔 `unlocked`
```

詳細設計見 `docs/架構設計.md`；使用說明見 `README.md`。

### 提取器比對順序
1. 網站專用（priority 10）：`singular-live`、`twitter-space`、`zan-live`、`zaiko`
2. `direct`（1000）：網址含 `.m3u8` / `.mpd` / 媒體副檔名
3. `browser`（2000）：開瀏覽器，監聽頁面發出的 m3u8 / mpd 請求並詢問是否下載；進入支援的網站頁面時交給該網站的提取器

## 重要設計原則與踩過的坑

- **cookies 只有一份**：httpx client 共用 Session 的 CookieJar（不是複製）。外部工具需要時以 `headers_for(url)` 即時產生。瀏覽器為權威時只會「瀏覽器 → jar」。
- **ZAN-LIVE**：每個視角各自登入、各開一個瀏覽器，**由瀏覽器進入直播間後**才讀取 cookies 與串流網址；httpx 從不讀取直播間頁面（進出直播間會改變伺服器端播放狀態，下載會被踢）。下載期間每 10 秒從瀏覽器同步 cookies。
- **SINGULAR LIVE**：只處理已購買票券（`/api/mypage/available-tickets`）；直播已結束改下載關聯存檔；日本 IP 限定時提示開 VPN；登入頁有 Cloudflare Turnstile，按鈕可點擊後才點（等待使用者的瀏覽器自然通過或手動勾選）；ULIZA 播放器參數只對已購票券讀取。附件（`--no-attachment` 時全部不建立，與 ZAN-LIVE 相同）：`event.json`（data-event）、`uliza_params.json`（進入直播間後讀取）、封面 / 海報 / 章節截圖 / seek preview、演出者圖片 `static/performer/{performers[].id}` → `images/performers/{名稱}`（網址無副檔名，下載後依檔頭補上）。
- **Twitter Space**：片段位於 master playlist 的路徑下（以 media playlist 路徑解析會 HTTP 400），HLS 的替代路徑探測會同時嘗試兩者；資料夾 `{播出日期} - Twitter Space #{標題}`，日期取自 `EXT-X-PROGRAM-DATE-TIME`。
- **zaiko**：Inertia.js 網站，活動資料在 `<script data-page="app">` 的 `props.event`；user / viewer 為 deferredProps，以 partial reload（`X-Inertia-Partial-Data: user,viewer`）在瀏覽器內讀取來判斷登入。登入頁 `{子網域}.zaiko.io/login` 有 Cloudflare 驗證：只在 `cf-turnstile-response` 有值（驗證自然通過或使用者勾選）後才送出。直播間網址為 `zaiko.io/event/{活動}/stream/{票券}/{場次}`（名稱取自活動資料 `event.name` / `streams[].name` 或票券資訊；讀不到時才改用直播間的 `<title>`（去掉「| ZAIKO LIVE」）與 `h1[data-testid=stream-title]`）：活動頁由 `streams[].ticket_ids` 組出，電子票券頁（`account/eticket/…`）由 `<eticket :ticket-details>` 找出（含開始時間）。直播間的 m3u8 由瀏覽器播放時以 CDP 擷取（不知道播放器 API）；網站不限制同一帳號同時觀看，多場次各開一個瀏覽器同時下載。直播間網址路徑第一段是 CloudFront 簽章 token，播放器會換新（tokengenerate），舊網址失效時由 `Session.renew_url` 向瀏覽器取得新網址。串流每 150 片段（約 5 分鐘）輪替 AES 金鑰，回溯前以片段開頭試解（`_decryptable`）。圖片網址沒有副檔名，下載後依檔頭補上（`utils/paths.sniff_extension`）。
- **瀏覽器監控**：performance log 看不到跨網站 iframe 與 Web Worker 的請求，因此另以 CDP 自動附加所有目標監聽（`driver/browser/cdp_watch.py`）。
- **當作套件使用時保持安靜**：import 不註冊 Rich；輸出走 contextvar `CURRENT_PUSHER` → CLI 的 RichPusher → logging（logger `streamdl`，掛 NullHandler）。API 預設不互動（`log.INTERACTIVE`）。前端可傳 `ask_handler`（`log.ASK_HANDLER`，收到 `log.AskRequest`），`log.ask` / `log.confirm` 改由它回答，GUI 以對話框實作。
- **GUI 代碼解鎖**：回溯（`backfill`）與外掛資料夾（`plugins`）預設隱藏，進階設定「解鎖功能…」輸入代碼後才顯示；未解鎖時送出的值一律為預設（關 / 空白）。目的只是避免一般使用者隨手啟用，不是安全機制（CLI 參數仍可用、設定檔可改）。**代碼明文不可寫進 repo**（公開）：程式只存雜湊，測試以 monkeypatch 的測試代碼進行；新增代碼用 `unlock.code_hash()` 算出雜湊加入 `_CODES`。
- **GUI**：設定檔不寫入明文密碼與網址（`config.NEVER_SAVE`）；使用者勾選「記住密碼」時只存 Windows DPAPI 加密結果（`credentials.password_dpapi`，`streamdl_gui/secret.py`，綁定目前的 Windows 使用者；無法解密時捨棄並提示重新輸入；非 Windows 不提供）；無主控台時（pythonw、視窗版 exe）`_prepare_windowed_process` 讓所有子程序預設 `CREATE_NO_WINDOW`（否則 ffmpeg、chromedriver 會跳出黑色視窗），並把為 None 的 stdout / stderr 導向 devnull。
- **`--no-media`**：各網站適配器只下載活動資訊與圖片，不檢查購票、不進入直播間（直播間內才有的資料略過），SINGULAR LIVE 不登入、ZAN-LIVE 不開瀏覽器、zaiko 只有電子票券必須登入；播放頁 / 直播間網址（zaiko 除外）會提示改用活動頁網址；結束後不保留瀏覽器。
- **執行記錄檔**（`--log-file` 預設開，API 預設關）：`Pipeline.run` 開檔（`文件\StreamDownloader\logs\streamdl-*.log`，保留最近 20 份；`utils/paths.app_data_dir()` 與 GUI 設定檔共用），以 contextvar `runlog.CURRENT` 對應本次執行。`Message.push` 時一律寫入（所有等級，與畫面等級無關）；訊息在 `except` 區塊中送出時自動附上完整 traceback，警告 / 錯誤附上程式位置——所以既有的 `except Exception: await log.warning(...)` 不必逐一修改。開頭寫入環境資訊（版本、OS、ffmpeg、Chrome、提取器、遮蔽後的參數），`-v` 時也顯示在畫面。寫入前一律經 `redact.redact_text`：網址帳密、簽章類查詢參數、像簽章的長路徑段、Cookie / Authorization、32 碼 hex 金鑰、電子郵件。失敗或有錯誤時提示記錄檔位置；CLI 未預期的例外也提示。測試以 `tests/conftest.py` 把預設資料夾改到暫存資料夾。
- **回溯與續傳**：關閉回溯時會移除上次回溯加入的片段；續傳時沿用上次的排序鍵模式，避免同一片段存兩份。
- **檔案寫入**：片段先寫 `.part` 再改名，存在的檔案必定完整。
- **傳輸停滯**（`fetcher/httpx_fetcher.py` 的 `StallGuard`）：每 60 秒窗收到少於 64 KiB 就中斷、交給 `fetch_with_retry` 重試（伺服器持續慢慢送少量資料時，httpx 的讀取逾時永遠不會觸發）。**不要改成總時限**：同一個 fetcher 也下載整個媒體檔（`protocol/file`），大檔或慢速網路可以合法地傳很久。迭代時不指定 chunk 大小，否則 httpx 會累積到 chunk 大小才回來，看不到慢速傳輸。
- **`--no-keep-backup`**：串流成功後才刪除 `backup/{標題}/`（`postprocess/cleanup.py`）。`--decrypt` 時保留 `decrypted/` 與 `*.decrypted.*`；HLS 的 `decrypted/media.m3u8` 以 `../fragments/` 參照 init 與未加密片段，刪除前先移進 `decrypted/` 並改寫參照。沒有合併檔也沒有解密結果時不刪除。長路徑一律以 `\\?\` 操作。
- **Windows 注意**：ffmpeg 一律以絕對路徑呼叫、不設定工作目錄（標題很長時 `backup/{標題}/decrypted` 超過 260 字元，即使開啟長路徑也無法作為子程序的工作目錄，會導致合併失敗）；網址含 `&` 必須加引號；PowerShell 5.1 傳遞含雙引號的長字串會被切碎，發布說明用 `gh release create --notes-file`；stdin 導向 NUL 時 `isatty()` 仍為 True（`log.ask` 已處理 EOF）；Rich 把寬度不明確的字元（`Ⅳ`、`…` 等）算成 1 格，中日文 cmd 顯示為 2 格，長標題的進度列會換行並在重繪時堆疊，因此進度描述由 `SafeDescriptionColumn` 以保守寬度截斷（`tests/unit/test_progress_width.py`）。

## 範圍界線（不要實作）

- 不支援 Widevine / PlayReady / FairPlay 等 DRM 的解密或金鑰取得；偵測到時停止並說明。`--key` 僅用於使用者合法持有金鑰的內容（DASH CENC、ClearKey）。
- 不開發、不整合用來繞過 Cloudflare 或其他機器人偵測、人機驗證的功能；驗證一律由使用者在瀏覽器中完成。
- 不做「對任意網站自動填入帳密」：帳密可能被送到錯誤網站。建議以 `--chrome-profile` 搭配 Chrome 記住密碼。
- 不預設安裝第三方 VPN 擴充功能（隱私疑慮；Chrome 137+ 也不支援以參數載入擴充功能）。

## 測試與驗證

- `python -m pytest`：單元與端對端測試（本機模擬伺服器、假瀏覽器、CENC 測試加密器 `tests/unit/cenc_fixture.py`）。2026-12-20 為 **230 passed**。
- 真實檔案驗證：以 ffmpeg 產生測試資料（`testsrc` + `sine`，`-f hls` 加 `-hls_key_info_file`、`-f dash -use_template 1 -use_timeline 1`），以 cenc_fixture 加密成 cenc / cbcs 版本，再用本機 HTTP 伺服器跑 CLI 或 exe，以 ffprobe 檢查時長、framemd5 比對。
- 驗證 exe 時把 ffmpeg 從 PATH 移除（`PATH=C:\Windows\System32;C:\Windows`），確認使用的是內嵌版。

## 打包與發布

```bash
rm -rf build                                              # 舊的 build/lib 會被打包進 wheel
python -m PyInstaller StreamDownloader.spec --noconfirm   # → dist/StreamDownloader.exe（自動內嵌 ffmpeg，可用 FFMPEG_BIN 指定）
python -m PyInstaller StreamDownloaderGUI.spec --noconfirm  # → dist/StreamDownloaderGUI.exe（視窗版 GUI，不開主控台）
# 平常測試只重壓 GUI 版；發布時才兩個都打包
python -m pip wheel . --no-deps -w dist                   # → dist/streamdl-<版本>-py3-none-any.whl
```

流程：改 `streamdl/__init__.py` 的 `__version__` → commit「Release vX.Y.Z」→ push → 打包 → 驗證 exe → `git tag -a vX.Y.Z` → push tag → `gh release create vX.Y.Z dist/StreamDownloader.exe dist/StreamDownloaderGUI.exe dist/streamdl-X.Y.Z-py3-none-any.whl --notes-file 說明.md`。CLI 版與 GUI 版 exe 每次都一起發布（兩者各自獨立、各自內嵌 ffmpeg）。

開發習慣：較大的功能開 `feature/*` 分支 → PR → merge；小修正與版本號可直接在 main。

## 目前狀態（2026-12-20）

已發布 v0.6.0（`feature/gui` 已以 PR #5 合併）。相較 v0.5.6：
- 簡易 GUI（`streamdl_gui/`、`StreamDownloaderGUI.exe`）：設定檔「文件\StreamDownloader\config.json」、DPAPI 記住密碼、詢問對話框（`ask_handler`）、代碼解鎖回溯與外掛資料夾。使用者已以 GUI exe 實際下載測試
- 執行記錄檔（`--log-file` 預設開、`--log-dir`）與敏感資訊遮蔽；`-v/--verbose`
- `--keep-backup` / `--no-keep-backup`
- 外掛資料夾只由 `--plugins` 指定
- 進度列在中日文 cmd 長標題時換行堆疊的修正
- SINGULAR LIVE 演出者圖片；附件 JSON 依 `--no-attachment` 建立
- httpx 傳輸停滯偵測；程式圖示

v0.5.6 相較 v0.5.5：
- `--no-media`：各網站只下載活動資訊與圖片，不需購票、不進入直播間，結束後不保留瀏覽器（見上方「重要設計原則」；測試 `test_no_media_*`）

下一步（已討論、尚未實作）：**私人功能不進公開版**。結論是不要用密碼 / 隱藏參數上鎖（exe 與 wheel 都能還原原始碼），改為：
1. ✅（v0.6.0）外部外掛資料夾只由參數指定：CLI `--plugins 資料夾1;資料夾2`、API `plugins=` 字串或清單（方便日後 GUI 傳入）。不讀環境變數、不自動搜尋任何位置，沒指定就不載入（測試因此不受本機外掛影響）。載入資料夾第一層名稱以 `streamdl_` 開頭的套件，沿用 `adapters/` 的掃描方式（`extractor.load_plugins`，測試 `test_plugins.py`）
2. 私人功能放在另一個私人 repo，clone 到外掛資料夾；公開版打包內容不變
3. 若私人功能不只是提取器，在主程式加 hook（例如下載完成後、合併前）
4. 加測試確認公開版 exe / wheel 不含私人模組
尚待使用者說明要保留的是哪一類功能。

v0.5.5 相較 v0.5.4：
- 修正：標題很長時（`backup/{標題}/decrypted` 超過 260 字元）合併靜默失敗、沒有輸出影片。原因是 Windows 無法以長路徑作為子程序工作目錄；`merge_playlist` 改以絕對路徑呼叫 ffmpeg，合併時的例外也會立即顯示（`tests/unit/test_merge_long_path.py`）
- README：需要 VPN 的影片在重新開啟的瀏覽器中要再次開啟 VPN

v0.5.4（實測下載 zaiko 直播成功）相較 v0.5.3：
- 新增 zaiko 適配器（`extractor/adapters/zaiko/`）：活動頁 / 電子票券 / 直播間網址；自動登入等 Cloudflare 驗證自然通過；已開始的場次各開一個瀏覽器同時下載；活動資訊、票券資訊、封面與演出者圖片
- 串流網址的簽章 token 失效時由 `Session.renew_url` 向瀏覽器取得新網址（HLS `_renew` / `_move_segments`）
- 回溯前以片段開頭試解，跳過金鑰已輪替的片段（`_decryptable`、`decrypt.head_signature`）
- 固定設定檔被上一次執行的 Chrome 占用時改用設定檔副本（`profile_in_use`），不再卡在新分頁
- 沒有副檔名的附件下載後依檔頭補上（`sniff_extension`）
- 打包前清除 `build/`：v0.5.1~0.5.3 的 wheel 誤含舊的 `build/lib/src/`

## 已知限制 / 可能的後續工作

- DASH 多 Period 只下載第一個（直播為目前的 Period）；字幕軌略過。
- aria2 下載方式已實作但未實測。
- 播放清單回傳 403 且網址疑似被 `&` 截斷時，可提示使用者加引號（尚未實作）。
- HLS 的 master 階段可提早依 `EXT-X-SESSION-KEY` 回報 DRM（目前在 media playlist 階段判斷）。
