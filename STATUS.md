# 專案狀態

目前狀態、下一步與已知限制；規則與架構見 `AGENTS.md`。最後更新：2026-12-31（Claude-Sonnet-5-6）。

## 目前狀態（2026-12-31）

- 測試：**485 passed**（2026-12-31，Python 3.12，Windows 10）
- **已發布 v0.7.0**（2026-12-31，tag `v0.7.0` → `0f4a88d`）：三個檔案已上傳，大小與 SHA-256 與本機一致。打包版實測：GUI / CLI exe 與乾淨環境的 wheel 版本正確、7 個適配器載入、本機測試串流下載完成；舊設定移轉與不可寫入時的退回以 `852ccdb` 的 GUI exe 實測（之後只補兩個空的 `__init__.py`）；發布後「立即檢查更新」顯示已是最新版本。`Program Files` 退回以唯讀權限的資料夾模擬，未放進真正的 `Program Files`
- 0.6.0 的 wheel 安裝後無法匯入（資料夾缺 `__init__.py`），0.7.0 修正；exe 不受影響
- #6–#9、#11（支援頁調整）、#12（TwitCasting）都已合併到 `main`
- **已發布 v0.7.1**（2026-12-31，tag `v0.7.1` → `afa023c`）：修正貼上大量 cookies 時介面凍結、支援 JSON cookies、貼上內容以 DPAPI 加密、無法辨識的 cookies 改為報錯（CLI 也是）。三個檔案的大小與 SHA-256 與本機一致。打包版以需要 cookies 的本機串流與 200 筆假資料實測（貼上、系統選檔視窗選 JSON、重開）；CLI exe 與 wheel 可下載。已發布的 0.7.0 GUI exe 在程式內更新到 0.7.1 成功（通知、下載、驗證、重啟、設定沿用）。尚未以真實網站的 cookies 實測
- v0.7.0 包含的變更：
  - TwitCasting 適配器（AIT-51）：免費公開直播；其他類型改走瀏覽器捕捉。已實錄 1080p 與 704x396 直播約 1 分鐘並完整解碼通過。未實測：帳號登入、限定 / 付費直播、實際開瀏覽器的退回流程、GUI 下載
  - 支援頁限制說明（AIT-51）：適配器可宣告 `limitations`，目前只有 TwitCasting；已實際開啟支援頁確認深色 / 淺色與窄視窗換行
  - GUI 改版（AIT-49）：下載佇列（同時上限預設 3）、分頁設定、深色 / 淺色、貼上網址自動帶入、更新提示與自我更新；依審查修正扁平捲軸與箭頭、窄視窗進度寬度、更新失敗提示不阻塞、關閉確認期間不套用更新
  - mm10079 試用後的六項（AIT-49）：彈出視窗配色、任務右鍵選單（移動 / 刪除）、支援頁、併發下載數、畫質四種模式（CLI `--quality-mode`）、各網站帳號
  - ZIP 匯入外掛（AIT-49）
  - 預覽播放（AIT-49）：右鍵選單以 mpv / VLC 播放下載中或完成的任務
  - 支援頁調整（AIT-49，PR #11）：依登入需求分區、同適配器的原生 / 外掛併成一項、「串流網址」「瀏覽器捕捉」改名。同名同 `priority` 的外掛目前排在原生之後不會生效，是否提供取代方式待決定
  - 核心：進度事件加 `stage`、新增 `state` 事件；同時下載的保護（同名輸出、瀏覽器啟動、提取器載入、記錄檔名）
  - `CLAUDE.md` 拆成 `AGENTS.md` 與 `STATUS.md`；新增 `.gitignore`
- 決定：兩套配色可切換、更新先通知按下才下載、佇列可同時多任務。原因：mm10079 於 AIT-49 選定
- 尚未實測：真實網站（ZAN-LIVE / SINGULAR LIVE / zaiko / Twitter Space）在佇列中下載與等待開播；多個任務同時需要瀏覽器（第二個使用設定檔副本，可能需要重新登入）；高 DPI（150% 以上）版面；各網站帳號實際登入；跨磁碟移動、網路磁碟的資源回收筒
- mm10079 於 AIT-49 選定：外掛先做 ZIP 匯入；預覽播放呼叫已安裝的 mpv / VLC（mpv 優先）；猴子腳本、贊助頁簽先不做；訊息區的 AES 金鑰維持顯示（記錄檔照舊遮蔽）
- 預覽播放尚未實測：mpv 實際聽到聲音與滑鼠拖曳時間軸（VLC 已由 mm10079 確認聲音、影音同步、拖曳正常）、有硬體加速的顯示卡、真實網站的串流、DASH 合併檔、HEVC / AV1
- 預覽播放已實測（mpv 0.42.0、VLC 3.0.24）：約 32 分鐘持續增加的清單（本機模擬直播、片段預先產生）；打包的 GUI exe 可開啟兩個播放器
- 外掛尚未實測：以系統的選檔視窗在 exe 中匯入（匯入流程由測試外掛呼叫）、含編譯模組的外掛
- 限制：超過 259 字元的路徑無法移到資源回收筒（提示手動刪除）；重開程式後任務清單清空，先前產生的檔案不再能由介面刪除

已發布 v0.6.0（`feature/gui` 已以 PR #5 合併）。相較 v0.5.6：
- 簡易 GUI（`streamdl_gui/`、`StreamDownloaderGUI.exe`）：設定檔「文件\StreamDownloader\config.json」、DPAPI 記住密碼、詢問對話框（`ask_handler`）、代碼解鎖回溯與外掛資料夾。使用者已以 GUI exe 實際下載測試
- 執行記錄檔（`--log-file` 預設開、`--log-dir`）與敏感資訊遮蔽；`-v/--verbose`
- `--keep-backup` / `--no-keep-backup`
- 外掛資料夾只由 `--plugins` 指定
- 進度列在中日文 cmd 長標題時換行堆疊的修正
- SINGULAR LIVE 演出者圖片；附件 JSON 依 `--no-attachment` 建立
- httpx 傳輸停滯偵測；程式圖示

v0.5.6 相較 v0.5.5：
- `--no-media`：各網站只下載活動資訊與圖片，不需購票、不進入直播間，結束後不保留瀏覽器（見 `AGENTS.md`「重要設計原則與踩過的坑」；測試 `test_no_media_*`）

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

- HLS 中途更換 init（`EXT-X-MAP`，例如直播中切換解析度）時，合併出的 mp4 影像可能在更換處之後遺失（TwitCasting 的佔位片段已略過；其他情況未處理，片段都保留在 backup）。
- DASH 多 Period 只下載第一個（直播為目前的 Period）；字幕軌略過。
- aria2 下載方式已實作但未實測。
- 播放清單回傳 403 且網址疑似被 `&` 截斷時，可提示使用者加引號（尚未實作）。
- HLS 的 master 階段可提早依 `EXT-X-SESSION-KEY` 回報 DRM（目前在 media playlist 階段判斷）。
- Python 3.12 以上的全新環境缺少 `distutils`，`undetected-chromedriver` 無法匯入，瀏覽器功能會誤報「請安裝 streamdl[browser]」；暫時以 `pip install setuptools` 解決（尚未修正相依宣告與錯誤訊息）。
- `docs/架構設計.md` 部分過時：HLS 獨立音軌已支援（文件仍寫只下載影像軌），且缺少 zaiko、GUI、執行記錄檔的說明。
