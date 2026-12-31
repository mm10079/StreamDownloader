# StreamDownloader（streamdl）開發指引

給 AI 代理與接手開發者的規則、架構與踩過的坑。目前狀態、下一步與已知限制見 `STATUS.md`。
**一律以繁體中文回覆使用者。**

開工前先讀本文件與 `STATUS.md`；完成後更新 `STATUS.md`。

## 專案概要

- HLS（m3u8）/ DASH（mpd）串流下載器：直播監控、斷點續傳、回溯較早片段、AES-128 / CENC 解密、ffmpeg 合併。
- 網站適配器：ZAN-LIVE、SINGULAR LIVE、zaiko、Twitter（X）Space、TwitCasting（免費公開直播）；沒有適配器時以「串流網址」（`direct`）或「瀏覽器捕捉」（`browser`）處理。
- 形式：CLI（`streamdl` / `python -m streamdl`）、Windows exe（內嵌 ffmpeg）、Python 套件（`streamdl.download()`）、GUI（`streamdl-gui` / `python -m streamdl_gui`，獨立套件 `streamdl_gui/`）。
- Repo：`github.com/mm10079/StreamDownloader`（公開；私人功能不可 commit 進來）。`streamdl/__init__.py` 是唯一的版本來源，`setup.py` 會讀取。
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
app.py          tkinter 主視窗：下載佇列頁、分頁設定、支援頁、右鍵選單動作、各種對話框
files.py        任務檔案的移動與移到資源回收筒（只處理傳入的項目）
sites.py        目前載入的適配器清單與支援頁分組（支援頁、帳號清單）
preview.py      預覽播放：片段回報的彙整、只追加的播放清單、本機服務、尋找與啟動 mpv / VLC（不依賴畫面元件）
plugins.py      ZIP 外掛包的驗證、安裝 / 停用 / 刪除、打包（不匯入外掛程式碼）
tasks.py        下載佇列：任務狀態、排程上限、同名輸出改名（不依賴畫面元件）
widgets.py      自繪元件：整列填充清單、可截斷標籤卡、扁平按鈕 / 勾選 / 數字箭頭 / 捲軸 / 右鍵選單（不用原生 `Scrollbar` / `Spinbox`：Windows 上無法配色）
layout.py       文字截斷與標籤寬度計算
theme.py        深色 / 淺色配色（新增顏色時兩套都要加）、Windows 深色標題列
update.py       從本專案 GitHub Releases 更新 GUI exe（大小與 SHA-256 驗證、改名替換、失敗還原）
runner.py       背景執行緒自己的事件迴圈跑 adownload；事件與詢問經 queue 交給 GUI 執行緒
config.py       設定檔「文件\StreamDownloader\config.json」（SHGetKnownFolderPath，跟著被移動的文件資料夾）
secret.py       記住密碼的加密 / 解密（DPAPI，ctypes 呼叫 CryptProtectData）
unlock.py       以代碼解鎖的功能（回溯、外掛資料夾）：只存代碼的 SHA-256；已解鎖清單存在設定檔 `unlocked`
```

詳細設計見 `docs/架構設計.md`；使用說明見 `README.md`。

### 提取器比對順序
1. 網站專用（priority 10）：`singular-live`、`twitter-space`、`zan-live`、`zaiko`、`twitcasting`
2. `direct`（1000）：網址含 `.m3u8` / `.mpd` / 媒體副檔名
3. `browser`（2000）：開瀏覽器，監聽頁面發出的 m3u8 / mpd 請求並詢問是否下載；進入支援的網站頁面時交給該網站的提取器

## 重要設計原則與踩過的坑

- **cookies 只有一份**：httpx client 共用 Session 的 CookieJar（不是複製）。外部工具需要時以 `headers_for(url)` 即時產生。瀏覽器為權威時只會「瀏覽器 → jar」。
- **ZAN-LIVE**：每個視角各自登入、各開一個瀏覽器，**由瀏覽器進入直播間後**才讀取 cookies 與串流網址；httpx 從不讀取直播間頁面（進出直播間會改變伺服器端播放狀態，下載會被踢）。下載期間每 10 秒從瀏覽器同步 cookies。
- **SINGULAR LIVE**：只處理已購買票券（`/api/mypage/available-tickets`）；直播已結束改下載關聯存檔；日本 IP 限定時提示開 VPN；登入頁有 Cloudflare Turnstile，按鈕可點擊後才點（等待使用者的瀏覽器自然通過或手動勾選）；ULIZA 播放器參數只對已購票券讀取。附件（`--no-attachment` 時全部不建立，與 ZAN-LIVE 相同）：`event.json`（data-event）、`uliza_params.json`（進入直播間後讀取）、封面 / 海報 / 章節截圖 / seek preview、演出者圖片 `static/performer/{performers[].id}` → `images/performers/{名稱}`（網址無副檔名，下載後依檔頭補上）。
- **Twitter Space**：片段位於 master playlist 的路徑下（以 media playlist 路徑解析會 HTTP 400），HLS 的替代路徑探測會同時嘗試兩者；資料夾 `{播出日期} - Twitter Space #{標題}`，日期取自 `EXT-X-PROGRAM-DATE-TIME`。
- **zaiko**：Inertia.js 網站，活動資料在 `<script data-page="app">` 的 `props.event`；user / viewer 為 deferredProps，以 partial reload（`X-Inertia-Partial-Data: user,viewer`）在瀏覽器內讀取來判斷登入。登入頁 `{子網域}.zaiko.io/login` 有 Cloudflare 驗證：只在 `cf-turnstile-response` 有值（驗證自然通過或使用者勾選）後才送出。直播間網址為 `zaiko.io/event/{活動}/stream/{票券}/{場次}`（名稱取自活動資料 `event.name` / `streams[].name` 或票券資訊；讀不到時才改用直播間的 `<title>`（去掉「| ZAIKO LIVE」）與 `h1[data-testid=stream-title]`）：活動頁由 `streams[].ticket_ids` 組出，電子票券頁（`account/eticket/…`）由 `<eticket :ticket-details>` 找出（含開始時間）。直播間的 m3u8 由瀏覽器播放時以 CDP 擷取（不知道播放器 API）；網站不限制同一帳號同時觀看，多場次各開一個瀏覽器同時下載。直播間網址路徑第一段是 CloudFront 簽章 token，播放器會換新（tokengenerate），舊網址失效時由 `Session.renew_url` 向瀏覽器取得新網址。串流每 150 片段（約 5 分鐘）輪替 AES 金鑰，回溯前以片段開頭試解（`_decryptable`）。圖片網址沒有副檔名，下載後依檔頭補上（`utils/paths.sniff_extension`）。
- **TwitCasting**：`streamserver.php` 回傳 `tc-hls`（high / medium / low 不一定齊全；未開播時可能仍帶上一場的網址，要先看 `movie.live`）。同層的 `hls/master.m3u8` 列出更高畫質，優先使用並以解析度排序（`extras["rank_by_resolution"]`，位元率不代表高低）。開播 / 重新連線的前幾段是 `init.-1.mp4` 佔位畫面，略過（`extras["skip_init"]`），否則合併後影像只剩佔位的幾秒。存檔、限定 / 付費直播、API 沒有可用的 HLS 時改走瀏覽器捕捉，並記在 `ExtractContext.declined` 避免監控又交回本適配器（無限循環）。登入為可選（有帳密才開瀏覽器，頁面有 reCAPTCHA，不繞過）。
- **瀏覽器捕捉**：performance log 看不到跨網站 iframe 與 Web Worker 的請求，因此另以 CDP 自動附加所有目標監聽（`driver/browser/cdp_watch.py`）。
- **當作套件使用時保持安靜**：import 不註冊 Rich；輸出走 contextvar `CURRENT_PUSHER` → CLI 的 RichPusher → logging（logger `streamdl`，掛 NullHandler）。API 預設不互動（`log.INTERACTIVE`）。前端可傳 `ask_handler`（`log.ASK_HANDLER`，收到 `log.AskRequest`），`log.ask` / `log.confirm` 改由它回答，GUI 以對話框實作。
- **GUI 代碼解鎖**：回溯（`backfill`）與外掛資料夾（`plugins`）預設隱藏，進階設定「解鎖測試功能…」輸入代碼後才顯示；未解鎖時送出的值一律為預設（關 / 空白）。目的只是避免一般使用者隨手啟用，不是安全機制（CLI 參數仍可用、設定檔可改）。**代碼明文不可寫進 repo**（公開）：程式只存雜湊，測試以 monkeypatch 的測試代碼進行；新增代碼用 `unlock.code_hash()` 算出雜湊加入 `_CODES`。
- **GUI**：設定檔不寫入明文密碼與網址（`config.NEVER_SAVE`）；使用者勾選「記住密碼」時只存 Windows DPAPI 加密結果（`credentials.password_dpapi`，`streamdl_gui/secret.py`，綁定目前的 Windows 使用者；無法解密時捨棄並提示重新輸入；非 Windows 不提供）；無主控台時（pythonw、視窗版 exe）`_prepare_windowed_process` 讓所有子程序預設 `CREATE_NO_WINDOW`（否則 ffmpeg、chromedriver 會跳出黑色視窗），並把為 None 的 stdout / stderr 導向 devnull。
- **GUI 多任務**：每個任務一個執行緒與事件迴圈。行程內共用的東西要能並行：提取器清單載入（鎖）、瀏覽器啟動（鎖；固定設定檔被前一個任務占用時改用副本）、輸出路徑（`core/claims.py`：另一個下載正在寫同名輸出時該串流失敗）。新增模組層級的可變狀態時要考慮這點。
- **ZIP 外掛**：匯入與管理時不可執行外掛程式碼；安裝的內容必須是使用者確認時檢查過的那一份（整包讀進記憶體）。載入清單在啟動時決定（`App.plugin_loaded`），之後的變更重開生效；安裝的外掛資料夾不寫進「外掛資料夾」設定。需解鎖 `plugins`。
- **單行輸入框**：一律用 `widgets.entry`（`LineEntry`），不要直接放 `tk.Entry`。Tk 排版單行長文字的時間隨長度平方成長，有換行時更慢（實測 4,000 字元含換行要 7 秒以上、介面凍結）；超過 2,000 字元或含換行的值只顯示摘要。\n- **cookies**：`session/cookies.load_user_cookies` 接受路徑、JSON、Netscape 或 `a=1; b=2`，無法辨識時丟 `ValueError`（訊息不可含內容）。GUI 的設定檔只明文保存路徑（`is_cookie_path`），內容以 DPAPI 存在 `cookies_dpapi`。\n- **彈出視窗**：GUI 不用 `messagebox` / `simpledialog`（無法配色），用 `App._message` / `_ask_string`（阻塞呼叫端但事件迴圈照跑）；`_poll` 裡只能用 `_notice`。
- **網站帳號範圍**：`Options.accounts` 非 None 時（GUI / API），`extractor._extractor.options_for` 只把該提取器的帳密交給網域相符的網址。新的需登入適配器要設 `need_auth`、`domains`、`display_name`、`url_types`。登入非必要的（TwitCasting）另設 `login_optional`：支援頁列在「不需登入」，帳號欄與帳密傳遞照舊。要讓使用者知道的已知限制寫在 `limitations`（選填，支援頁逐條顯示），不要在 GUI 依網站寫死。
- **任務檔案**：pipeline 以 `state: files` 事件回報 `used`（續傳資料）與 `created`（開始前不存在的項目）。刪除只動 `created`；新增會寫檔的協定要一併回報。刪除 / 移動前必須先確認下載執行緒已結束（ffmpeg 子程序在中斷時會結束）。檔案的存在檢查與移動一律用 `utils.paths.path_exists` / `long_path`：長路徑支援預設關閉時，`Path.exists()` 會把超過 260 字元的檔案當成不存在（`tests/unit/test_long_path.py` 模擬）。
- **畫質**：HLS / DASH 一律經 `protocol/quality.select_quality`（手動選擇記在 `backup/{標題}/quality.json`）。
- **預覽播放**：HLS 協定以 `state: segments` 回報每個片段（排入時 pending、完成時 done / failed，只給本地檔名，不含金鑰內容），pipeline 回報 `stream` / `output`。不可依賴 `store.json`（每 20 段才寫一次）。清單只能往後追加：列到第一個未完成的片段為止。移動 / 刪除任務檔案前必須先 `App.stop_preview`（它會等播放器與請求結束）。本機服務不可記錄任何要求（網址有 token）。打包版啟動外部程式前要 `SetDllDirectoryW(None)`。
- **progress_hook 事件**：進度事件有 `stage`；另有 `type: state` 事件（`log.state()`，終端機與記錄檔忽略）。提取器在等待開播時要呼叫 `log.state("waiting")`。
- **GUI 的 `_poll`**：事件迴圈裡不可開阻塞的訊息框（沒按掉前進度與排隊都停住），通知用 `_notice`；任何詢問視窗開著時不可自動套用更新重啟（`confirming_close`）。
- **GUI 更新**：release 資產名稱必須是 `StreamDownloaderGUI.exe`、tag 為 `vX.Y.Z`，否則舊版找不到或無法驗證。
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

- `python -m pytest`：單元與端對端測試（本機模擬伺服器、假瀏覽器、CENC 測試加密器 `tests/unit/cenc_fixture.py`）。目前通過數見 `STATUS.md`。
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

流程：改 `streamdl/__init__.py` 的 `__version__` 與 `__release_date__`（發布當天）→ commit「Release vX.Y.Z」→ push → 打包 → 驗證 exe → `git tag -a vX.Y.Z` → push tag → `gh release create vX.Y.Z dist/StreamDownloader.exe dist/StreamDownloaderGUI.exe dist/streamdl-X.Y.Z-py3-none-any.whl --notes-file 說明.md`。CLI 版與 GUI 版 exe 每次都一起發布（兩者各自獨立、各自內嵌 ffmpeg）。

開發習慣：較大的功能開 `feature/*` 分支 → PR → merge；小修正與版本號可直接在 main。
