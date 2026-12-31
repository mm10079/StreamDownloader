# StreamDownloader

串流下載器：支援 **HLS（m3u8）** 與 **DASH（mpd）**，可下載直播與存檔。支援的網站可自動登入並找出串流，其他網站可用瀏覽器捕捉自動找出串流。

## 功能

- **HLS / DASH**：可選畫質，影像與音訊分軌時自動一併下載並合併
- **直播**：持續追蹤直到直播結束；可選擇回溯下載播放清單以外的較早片段
- **加密內容**：一般 HLS 加密自動解密；DASH ClearKey 自動取得金鑰；持有金鑰時可用 `--key` 解密
- **斷點續傳**：中斷後重新執行相同指令即可接續
- **瀏覽器捕捉**：沒有網址或網站不支援時，開啟瀏覽器偵測頁面中的串流，逐一詢問是否下載
- **合併**：以 ffmpeg 合併為 mp4 / m4a（不重新編碼）。限制：HLS 直播中途切換解析度時，合併的影片可能缺少後段畫面，建議保留 `backup/`（原始片段）

## 安裝

### 方式一：執行檔（Windows）

從 [Releases](../../releases) 下載 `StreamDownloader.exe`。已內嵌 Python 與 ffmpeg，不需另外安裝。

- 需要瀏覽器的功能（網站自動登入、瀏覽器捕捉）需安裝 Google Chrome
- 執行檔未簽章，第一次執行時 SmartScreen 可能警告，點「其他資訊」→「仍要執行」

### 方式二：pip 安裝（命令列與 Python 套件）

需要 Python 3.11 以上與 ffmpeg（加入 PATH，或以 `--ffmpeg` 指定）。

```bash
# 基本：直接下載串流網址（HLS / DASH / 一般檔案）
pip install "streamdl @ git+https://github.com/mm10079/StreamDownloader"

# 加上瀏覽器功能：網站自動登入、瀏覽器捕捉、--fetcher browser
pip install "streamdl[browser] @ git+https://github.com/mm10079/StreamDownloader"
```

安裝後可使用 `streamdl` 指令，或 `python -m streamdl`。

## 使用方式

### 直接雙擊執行檔

會詢問網址；直接按 Enter 則開啟瀏覽器，自行前往播放頁面。結束後按 Enter 關閉視窗。

### 圖形介面（GUI）

不想寫 .bat / .cmd 時可使用圖形介面：

```bash
streamdl-gui            # pip 安裝後
python -m streamdl_gui  # 或從原始碼執行
```

- 按「新增下載」，或在視窗內按 Ctrl+V 貼上網址；網址留空則開啟瀏覽器捕捉
- **下載佇列**：可同時下載多個任務（預設上限 3，可在「設定 → 一般」調整），超過的排隊。整列依進度填色並標示狀態
- 「停止」：停止追蹤直播並完成進行中的下載；再按一次強制停止，之後按「續傳」繼續
- 串流網址的預設檔名是 `media`，不同來源會自動改為 `media (2)`、`media (3)`…
- 帳密、是否下載偵測到的串流等詢問以對話框顯示
- **右鍵選單**（任務列）：開啟資料夾；移動路徑（下載中的任務在結束後才移動，目的地有同名項目時不動任何檔案）；刪除任務（只移除，或連同這個任務產生的檔案移到資源回收筒）
- **預覽播放**（右鍵選單）：用已安裝的 mpv（建議）或 VLC 播放下載中、已停止或已完成的任務。見下方「預覽播放」
- **畫質**：最高、最低、輸入次序、手動選擇（讀到清單時列出解析度與位元率；續傳沿用同一個畫質）
- **併發下載數**：每個任務同時下載的片段數（預設 8）
- **網站帳號**：每個網站各存一組，只交給該網站。舊版的單一帳號需在此指定網站後才會使用
- **支援**：列出目前載入的適配器（含外掛），依「不需登入」、「需要登入」、「下載器預設支援」（串流網址、瀏覽器捕捉）分區，載入失敗的另列一區。同一適配器的原生與外掛功能併成一項並加上標籤；適配器有已知限制時列在該項目下
- **外掛**（解鎖後顯示）：匯入 ZIP 外掛包、停用、刪除；變更在重新啟動程式後生效。格式見下方「外掛包」
- 「設定」以標籤分類；配色可選深色（預設）或淺色
- **更新**：啟動時查詢本專案的 GitHub Releases，有新版只通知；按「下載更新」才下載，驗證大小與 SHA-256 後，等所有任務結束才替換並重新啟動（僅 exe 版；其他安裝方式開啟下載頁面）。可在「關於與更新」關閉自動檢查
- 設定自動存到 `文件\StreamDownloader\config.json`，下次開啟時帶入
- 下載預設存到程式所在資料夾的 `downloads`（從原始碼執行時是啟動時工作目錄的 `downloads`）。該位置無法寫入時（例如 `Program Files`）改用 `文件\StreamDownloader\downloads` 並提示。可在「設定 → 一般」改成其他資料夾
- 密碼預設不儲存；勾選「記住密碼」時以 Windows 帳號加密（DPAPI）後存入設定檔，只有同一台電腦的同一個 Windows 使用者能解開。取消勾選即刪除

#### 預覽播放

- 需要自行安裝 [mpv](https://mpv.io/installation/) 或 [VLC](https://www.videolan.org/vlc/)，程式不會下載。自動尋找時 mpv 優先；免安裝版在「設定 → 一般 → 播放器」指定
- 有合併檔時直接播放合併檔；否則播放已下載完成的片段（HLS，含 AES-128 與獨立音訊軌）。下載中至少要有 3 段
- 下載中：清單隨下載增加；下載失敗的片段跳過。VLC 無法從頭看，會從接近最新的位置開始
- DASH、單一檔案要下載完成才能預覽；SAMPLE-AES 不支援。不能預覽時選單會顯示原因
- 由只綁定 `127.0.0.1` 的本機服務提供給播放器；關閉播放器、移除 / 移動 / 刪除任務或結束程式時停止
- 「保留備份」關閉時，下載成功後片段會被刪除，進行中的片段預覽會中斷，請重新開啟以播放合併檔

#### 外掛包（ZIP）

外掛是一般的 Python 程式，可以執行任何動作，包括讀取已儲存的帳號密碼；只安裝信任來源的外掛。ZIP 根目錄只能有：

```
plugin.json          {"format": 1, "id": "example", "name": "範例網站", "version": "1.0.0",
                      "package": "streamdl_example", "min_version": "0.6.0", "max_version": ""}
streamdl_example/    含 __init__.py，寫法與 --plugins 的套件相同
README*、LICENSE*    可有可無
```

- `id`：小寫英文開頭，可用數字、`-`、`_`，2–40 字；同一個 `id` 再匯入視為更新。`package` 以 `streamdl_` 開頭，各外掛不可重複
- 外掛要併入某個適配器的支援項目時，在提取器的 `ExtractorConfig` 加 `adapter="zan-live"`（可填 `zan-live`、`singular-live`、`zaiko`、`twitter-space`、`direct`、`browser` 或其他外掛的 `name`）；沒填時只和 `name` 相同的合併。這只影響顯示，帳號仍依外掛自己的 `name` 分開保存
- 比對順序依 `priority`（小者先），相同時原生在外掛之前：要讓外掛取代原生功能，`priority` 必須比原生的小（網站適配器是 10）
- `min_version` / `max_version`：相容的程式版本，空白表示不限
- 打包現有套件（需原始碼或 pip 安裝）：`python -m streamdl_gui.plugins pack 路徑/streamdl_example --name 範例網站 --version 1.0.0`
- 安裝位置：`文件\StreamDownloader\plugins\{id}\`，只供 GUI 使用；CLI 仍用 `--plugins 資料夾`
- 限制：ZIP 20 MB、解開後 50 MB、500 個項目
- exe 版的外掛只能匯入程式內已打包的模組：`streamdl`、`httpx`、`requests`、`pydantic`、`rich`、`bs4`、`lxml` 與多數標準函式庫（實測 `sqlite3` 沒有）。外掛無法自行安裝其他套件

### 命令列

```bash
# HLS / DASH 串流網址
StreamDownloader.exe "https://example.com/live/master.m3u8" -o downloads -t 標題
StreamDownloader.exe "https://example.com/stream/manifest.mpd" -o downloads

# 需要 Referer / Cookies 的串流
StreamDownloader.exe "https://example.com/index.m3u8" --referer "https://example.com/" --cookies cookies.txt

# 直播：一併回溯下載較早的片段
StreamDownloader.exe "https://example.com/live/master.m3u8" --backfill

# 一般網頁：開啟瀏覽器捕捉串流
StreamDownloader.exe "https://example.com/watch/123"
```

pip 安裝後把 `StreamDownloader.exe` 換成 `streamdl`；從原始碼執行則換成 `python -m streamdl`。

### 停止與續傳

- 第一次 **Ctrl+C**：停止追蹤直播的新片段，等待進行中的下載完成後照常合併
- 第二次 **Ctrl+C**：立即中斷
- 中斷或有片段失敗時，重新執行相同指令即可從進度接續
- 全部任務結束後，若還有開啟的瀏覽器，會保持開啟並等待按 Enter 才關閉，方便繼續觀看直播；`--no-keep-browser` 則直接關閉

### 網站登入

輸入支援的網站網址時會自動登入。帳密依序取自 `--account` / `--password`、環境變數 `STREAMDL_ACCOUNT` / `STREAMDL_PASSWORD`，都沒有時於終端機詢問；帳號直接按 Enter，或自動登入失敗時，改為在開啟的瀏覽器中手動登入。建議用環境變數，避免密碼出現在指令與 `.cmd` 檔中：

```powershell
# PowerShell
$env:STREAMDL_ACCOUNT="信箱"
$env:STREAMDL_PASSWORD="密碼"
```

```bat
:: 命令提示字元 / .cmd
set STREAMDL_ACCOUNT=信箱
set STREAMDL_PASSWORD=密碼
```

### 支援的網站

| 網站 | 輸入網址 | 說明 |
|---|---|---|
| ZAN-LIVE | 直播頁 | 每個視角各自登入、各開一個瀏覽器 |
| SINGULAR LIVE | 活動資訊頁 / 直播間 | 只處理已購買的票券；直播結束後改下載存檔 |
| zaiko | 活動頁（`*.zaiko.io/e/…`）、電子票券（`zaiko.io/account/eticket/…`）、直播間（`zaiko.io/event/…/stream/…`） | 確認已購票後自動進入已開始場次的直播間（尚未開始時等待），擷取播放器的串流 |
| Twitter（X）Space | Space 的 m3u8 | 依錄音時間命名資料夾 |
| TwitCasting | 直播頁（`twitcasting.tv/{創作者}`） | 只支援免費公開直播，不需登入（有提供帳密才登入）；尚未開播時等待。存檔、限定 / 付費直播改用瀏覽器捕捉 |

網站附件（封面、參演者照片、活動 / 票券 JSON）存放於各內容資料夾的 `images/` 與 `web info/`。
登入頁有 Cloudflare 等人機驗證時，程式會等待驗證在瀏覽器中完成（必要時請手動勾選）後才送出，不會繞過驗證。

### 瀏覽器捕捉

1. 開啟瀏覽器後自行登入、前往播放頁面並開始播放。
2. 偵測到 m3u8 / mpd 時會在終端機詢問「下載這個串流？」。
3. 進入支援的網站（任何頁面，例如首頁）時會先自動登入；前往活動 / 播放頁面後，交給該網站的流程處理，並沿用同一個瀏覽器（不重開）。
4. 下載期間請保持瀏覽器開啟。

### 固定瀏覽器設定檔（`--chrome-profile`）

瀏覽器預設使用固定的設定檔（`%LOCALAPPDATA%\StreamDownloader\chrome`），**登入狀態與自行安裝的擴充功能（例如 VPN）在重新執行後都會保留**。第一次使用時在開啟的瀏覽器中安裝需要的擴充功能即可。

- 同一個設定檔同時只能由一個 Chrome 使用。需要多個瀏覽器時（例如 SINGULAR LIVE 多視角各自一個），後續的瀏覽器會自動使用**設定檔副本**（含擴充功能與登入 cookies），結束後刪除。
- 擴充功能本身的連線（例如 VPN 是否已連上）可能需要在每個瀏覽器中各自開啟。

> **需要 VPN 才能觀看的影片（例如僅限日本 IP）**：抓到直播間 / 播放頁之後，程式可能會**重新開啟瀏覽器**（例如瀏覽器捕捉交給網站流程、多視角或多場次各開一個瀏覽器、固定設定檔被占用而改用副本）。新開的瀏覽器雖然保留了 VPN 擴充功能，但**VPN 不會自動連線，請在新的瀏覽器中再次開啟 VPN**，否則串流會因區域限制而無法播放或下載。SINGULAR LIVE 偵測到區域限制時會提示，VPN 連上後自動重新進入直播間。
- 改用其他資料夾：`--chrome-profile "D:\chrome-profile"`；每次都用全新的暫存設定檔：`--chrome-profile none`。

### 加密內容

一般的 HLS 加密與 DASH ClearKey 會自動處理。持有金鑰時以 `--key` 提供：

```bash
StreamDownloader.exe "https://example.com/manifest.mpd" --key KID:KEY
```

- 格式為 `KID:KEY`（32 位 hex），多組以逗號分隔；只有一組時可只填 `KEY`
- 也可直接填金鑰檔路徑，例如 `--key keys.txt`（每行一組）
- 不確定哪一組正確時可全部列出，會自動選出正確的一組
- Widevine / PlayReady / FairPlay 等 DRM 在沒有金鑰時無法下載

### 播放下載中的片段（`tools/play_m3u8.bat`）

把 `backup/標題/` 中的 `media.m3u8` 拖曳到 `tools/play_m3u8.bat` 上，即以 ffplay 播放（需 ffplay 在 PATH 或放在同資料夾）。加密片段與分軌的音訊會一併處理。

## 參數

| 參數 | 預設 | 說明 |
|---|---|---|
| `url` | | 串流或網站網址；省略則詢問，直接 Enter 開啟瀏覽器 |
| `-t`, `--title` | media | 無法從網站取得標題時使用的檔名 |
| `-o`, `--output` | downloads | 輸出資料夾 |
| `-q`, `--quality` | 0 | 畫質序號，0 為最高 |
| `--quality-mode` | index | `index` 依 `--quality`、`highest`、`lowest`、`ask` 讀到清單時詢問 |
| `--referer` | | Referer 標頭（直接下載串流網址時使用） |
| `--user-agent` | Chrome UA | User-Agent（使用瀏覽器時以瀏覽器實際值為準） |
| `--cookies` | | cookies 檔案（Netscape `cookies.txt` 或瀏覽器擴充功能匯出的 JSON）、JSON 內容或 `a=1; b=2` 字串 |
| `--proxy` | | 代理伺服器，例如 `http://127.0.0.1:8080` |
| `-f`, `--fetcher` | httpx | 下載工具：`httpx` / `curl` / `browser` / `aria2` |
| `--concurrency` | 8 | 全域同時下載數 |
| `--per-host` | 6 | 單一主機同時下載數 |
| `--retries` | 5 | 每個片段的重試次數 |
| `--backfill` / `--no-backfill` | 關 | 回溯下載播放清單以外、伺服器上仍存在的較早片段（直播只列出最近片段時有用；部分網站不支援） |
| `--backfill-distance` | 10000 | 回溯時每輪往回探測的距離 |
| `--decrypt` / `--no-decrypt` | 關 | 下載中同步解密 HLS AES-128 片段 |
| `--key` | | 解密金鑰 `KID:KEY` 或 `KEY`，或金鑰檔路徑；多組以逗號分隔 |
| `--merge` / `--no-merge` | 開 | 完成後以 ffmpeg 合併 |
| `--keep-backup` / `--no-keep-backup` | 開 | 保留 `backup/`（原始片段、播放清單、續傳進度）。關閉時在串流成功完成後刪除；有 `--decrypt` 時保留解密後的檔案（`decrypted/`），其餘刪除。沒有合併也沒有解密結果時不會刪除 |
| `--ffmpeg` | ffmpeg | ffmpeg 路徑（exe 版已內嵌） |
| `--live-idle-limit` | 10 | 直播連續幾次沒有新片段就視為結束 |
| `--live-error-limit` | 10 | 連續幾次讀取播放清單失敗就視為結束 |
| `--account` / `--password` | 環境變數 | 支援的網站自動登入用的帳密 |
| `--media` / `--no-media` | 開 | 下載影音串流。`--no-media` 只下載活動資訊與圖片：不需要購票、不進入直播間（需要進入直播間才能取得的資料會略過），結束後也不保留瀏覽器；網站適配器請使用活動頁網址（zaiko 的直播間網址會改讀活動頁） |
| `--attachment` / `--no-attachment` | 開 | 下載附件 |
| `--skip` | | 略過的網址或 ID，以逗號分隔 |
| `--wait` / `--no-wait` | 開 | 直播尚未開始時等待開播 |
| `--browser` | auto | `auto` 需要時才開、`always`、`never` 不開瀏覽器 |
| `--chrome-path` | 自動尋找 | Chrome 執行檔路徑 |
| `--chrome-profile` | | 固定的瀏覽器設定檔資料夾（預設 `%LOCALAPPDATA%\StreamDownloader\chrome`；`none` 為暫存設定檔） |
| `--headless` / `--no-headless` | 關 | 瀏覽器無頭模式（需要手動登入或操作時無效） |
| `--keep-browser` / `--no-keep-browser` | 開 | 全部任務結束後保持瀏覽器開啟，按 Enter 才關閉 |
| `--aria2-rpc` / `--aria2-secret` | | aria2 RPC 位址與密鑰（需先啟動 `aria2c --enable-rpc`） |
| `-v` / `--verbose` | 關 | 顯示詳細的除錯訊息（含程式位置），回報問題時請開啟 |
| `--log-file` / `--no-log-file` | 開 | 每次執行寫一份詳細記錄檔（含除錯訊息與完整錯誤追蹤），保留最近 20 份；密碼、cookies、金鑰、網址中的簽章會先遮蔽 |
| `--log-dir` | `文件\StreamDownloader\logs` | 記錄檔資料夾 |

## 輸出資料夾結構

```
downloads/
├── 標題.mp4                    合併完成的檔案
└── backup/標題/                下載的片段與續傳進度
```

確認合併結果無誤後，`backup/` 可以刪除；或加上 `--no-keep-backup` 在成功完成後自動刪除（失敗或未完成時保留，以便續傳）。

<details>
<summary>backup 資料夾詳細內容</summary>

```
backup/標題/
├── playlists/              原始 m3u8 / mpd 備份
├── fragments/              HLS 片段、金鑰、media.m3u8（可手動以 ffmpeg 合併）
├── decrypted/              --decrypt 時的解密片段
├── video/ audio/           分軌下載時各軌的片段（結構同上）
├── play.m3u8               以 tools/play_m3u8.bat 播放分軌時產生
└── store.json              片段下載狀態（續傳用）
```

</details>

## 限制

- Widevine / PlayReady / FairPlay 等 DRM 沒有金鑰時無法下載。
- HLS 獨立音軌只下載一條（優先預設音軌），目前無法指定語言。
- DASH 影像與音訊兩軌起點不同時，合併後可能影音不同步。
- DASH 多 Period（例如插入廣告）只下載第一個 Period。
- 字幕軌目前略過。
- aria2 下載方式尚未實測。

---

## 在 Python 程式中使用

```python
import streamdl

result = streamdl.download(
    "https://example.com/live/master.m3u8",
    output="downloads",
    title="標題",
    quality=0,                   # 所有命令列參數都可使用（底線取代連字號）
)
if result.ok:
    print(result.files)          # 產生的檔案（串流輸出與附件）
else:
    print(result.error)          # 解析階段的錯誤
    for s in result.streams:
        print(s.title, s.ok, s.error, len(s.failed))
```

非同步程式（例如 FastAPI、discord.py）請使用 `await streamdl.adownload(...)`。

**進度**：傳入 `progress_hook`，會收到 dict 事件：

```python
def hook(event):
    if event["type"] == "progress":
        # status：started / running / finished / error；stage：download / live / decrypt / concat / merge
        print(event["description"], event["completed"], event["total"], event["status"])
    else:                        # {"type": "log", "level": "INFO", "message": "..."}
        print(event["level"], event["message"])

streamdl.download(url, progress_hook=hook)
```

**當作套件使用時的行為**

| 項目 | 行為 |
|---|---|
| 終端機輸出 | 不顯示 Rich 畫面；訊息寫入 `logging`（logger 名稱 `streamdl`），未設定 logging 時完全安靜 |
| 互動詢問 | 不詢問（帳密、標題等）；需要時以參數傳入，例如 `account=…`、`password=…`。可用 `interactive=True` 開啟 |
| 瀏覽器 | 下載完成後立即關閉（`interactive=True` 時才會等待 Enter） |
| 停止 | 傳入 `stop=asyncio.Event()`，設定後停止追蹤直播並完成進行中的下載 |
| 參數檢查 | 參數名稱拼錯會拋出 `pydantic.ValidationError` |
| 任務狀態 | 另有 `type == "state"` 事件（`job`、`downloading`、`waiting`、`lingering`），不需要時忽略即可 |
| 並行 | 可同時執行多個 `adownload`，各自的 `progress_hook` 互不干擾；寫入同名輸出的第二個串流會回報錯誤 |

回傳的 `DownloadResult`：

| 欄位 | 說明 |
|---|---|
| `ok` | 沒有錯誤、有內容，且所有串流與附件都成功 |
| `files` | 所有成功產生的檔案 |
| `title` / `output_dir` / `extractor` | 標題、輸出資料夾、使用的提取器 |
| `error` | 解析階段錯誤（不支援的網址、登入失敗等） |
| `streams` | 每條串流：`title`、`kind`、`url`、`ok`、`output`（最終檔案）、`backup`（片段資料夾）、`failed`（失敗片段網址）、`error` |
| `attachments` | 每個附件：`path`、`ok`、`url` |

## 開發

```bash
pip install -e ".[browser,dev]"
python -m pytest            # 測試（不需要網路、Chrome 或 ffmpeg）
python -m streamdl --help   # 從原始碼執行
```

打包執行檔（Windows）：

```bash
pip install pyinstaller
python -m PyInstaller StreamDownloader.spec --noconfirm
```

會自動尋找 ffmpeg 並內嵌；可用環境變數 `FFMPEG_BIN` 指定。產出位於 `dist/StreamDownloader.exe`。

架構說明（各層分工、新增網站提取器的方式）請見 [docs/架構設計.md](docs/架構設計.md)。
