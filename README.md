# AGY Screen Share 2.7.0

> 讓 Antigravity 像開 Teams 一樣共享畫面與系統聲音，支援語音協作、論文精準讀字、瞬閃回顧與隱私黑框，純記憶體運作、免 API Key。

**使用 Windows 版 Codex？** 請參閱 [GitHub 的 Codex 安裝說明](https://github.com/chad910213-spec/agy-screen-share/tree/main/codex)。兩個版本可以並存，根目錄的安裝程式供 Antigravity 使用。

## 示範 10–30 秒的操作給 AGY 看

1. 開啟控制列，在「設定」按 **「即時演示」→「套用並儲存」**。選擇要分享的視窗，視需要先畫遮罩，再開始分享。
2. 示範操作後直接問 **「剛才 15 秒我點了哪裡？有什麼訊息閃過？請放大核對。」**
3. AGY 可以用 `get_demo_recap(seconds=15)` 一次取回操作順序、點擊、短暫變化、新出現的文字和局部放大的連環圖。按「AGY 視角」可核對送出的圖片。

即時演示會開啟動態取樣與背景 OCR，取樣間隔 0.2 秒，OCR 基準間隔 1 秒，緩衝 60 秒、300 幀、256 MiB，JPEG 品質 82，變化靈敏度 1.6。最快檔約連續靜止 30 秒後才降低取樣頻率，CPU 用量可能增加。未套用時沿用現有設定。

### 回顧如何找出重點

- 本機會比對已套遮罩影格的色彩變化，記錄點擊位置及後續影格。若變化區域在 1.5 秒內大致恢復，回顧會標為「短暫變化」。閃爍游標、動畫也可能觸發。完全落在兩次取樣之間的提示仍可能漏掉。
- 回顧會檢查時間範圍內所有仍有圖片的保留影格，從中選出文字摘要和預設 6 格圖片。首尾顯示全圖，中間優先顯示點擊、警示文字與短暫變化。可指定 `seconds=1–30`、`max_frames=2–9` 或 `include_image=false`。回顧不會觸發新的桌面擷取。
- 要讀小字可用 `get_screen_timeline(frames=[{"seq":12,"box":[100,200,700,600]}])`，代入事件回傳的編號與全圖千分比座標。要追蹤每一步則用 `get_screen_timeline(before_seq=...)`，從回顧的 `timeline.before_seq` 依 `next_before_seq` 往前翻至 `timeline.oldest_seq`。緩衝會持續更新，`evidence_only_seqs` 中的圖片另用編號讀取。
- 本機負責畫面差異偵測、文字辨識和事件索引。AGY 在使用工具時才取得回傳的圖片與文字進行推理。OCR 可能讀錯字，點擊紀錄也無法證明操作成功。

### 背景記憶與負載

- 背景 OCR 依時間順序辨識，佇列最多 8 張、8 MiB。塞滿時優先保留點擊、短暫提示與其前後畫面。啟動逾時為 5 秒，單次辨識逾時為 2 秒。發生逾時會重啟辨識程序，連續失敗時逐步延長重試間隔。查詢 `get_share_status` 可看 `ocr_queue`、`last_ocr_age_sec`、`ocr_failures` 和 `last_ocr_error`。
- OCR 事件最多額外保留 64 張或 12 MiB 的已遮罩 JPEG 參照，受相同時長限制。主緩衝先達張數或容量上限時，仍可查詢部分事件原圖。`search_screen_memory` 的 `image_available` 表示查詢當時是否還能讀圖。排隊、最新一張及處理中的影格可能另占 RAM。
- 關閉背景事件記憶後仍可檢視影格與點擊變化。停止分享或切換來源後無法再查詢舊事件。

## 長影片與跨時間問答

1. 在「設定」勾選「修改緩衝時長時自動配平其他參數」，選 **900s**，確認已開啟背景事件記憶，再按「套用並儲存」。升級會保留原設定。
2. 選好播放器視窗，先開始分享再播放。播完保持分享開啟，直接提問。例如「開始時選了哪個專案？第 32 秒跳出什麼提示？最後成功了嗎？附時間。」
3. AGY 可用 `find_screen_evidence` 一次搜尋多個時間點、文字或型號，取回對應局部圖。每組最多 6 張，合計最多 12 張。若只需文字索引可設 `include_images=false`。AGY 視角只顯示該批最後一張。
4. 900 秒設定的基準取樣間隔為 0.3 秒，OCR 基準間隔為 1 秒，上限為 3,450 張和 832 MiB JPEG。快速變化時可能增加辨識頻率與 CPU 用量。時間、張數或容量任一達上限就會淘汰舊圖，另有背景事件和處理影像的記憶體用量。請看 `retained_sec` 確認可查範圍。

時間從首次取樣起算，暫停、快轉或延遲播放都會影響對齊。`at_sec` 預設允許 0.75 秒誤差。`region` 限制 OCR 文字中心的位置，`crop` 指定要看的範圍，兩者均使用全圖千分比 [左,上,右,下]。搜尋可能漏字，重要細節請以回圖確認。

## 影片與遊戲的同一時刻比較

先開始分享播放器視窗，播放至少 30 秒。到要提問的時刻，立即說 **「用 review_screen 定格現在和前 15、30 秒，後面各題沿用這次定格」**，再送出問題。需要精準對齊時可先暫停播放器並立即定格。若暫停後等很久才定格，回看的會是暫停畫面。時間以實際經過的秒數計算。

- `review_screen` 保留一張已套遮罩的原尺寸畫面和最近最多 32 秒、64 MiB 的歷史影格參照。會額外占用 RAM。重新定格、停止分享或切換來源後，舊編號失效。定格期間背景仍會持續取樣。AGY 視角只顯示該批最後一張。
- 用相同的 `review_id` 搭配 `box=[左,上,右,下]`（全圖千分比）先裁切再縮圖。用 `seconds_ago=[30,15,0]` 比較時間點，或用 `page_start=0` 開始每次讀六張連續影格，再依 `next_start` 逐頁讀取。缺少的時間點列在 `missing_sec`。
- `get_screen_timeline(before_seq=0)` 從最新九張開始，傳入 `next_before_seq` 往前翻。這是仍在滾動的緩衝，舊幀可能過期。逐頁查看會增加模型用量，建議只讀相關時段。
- 0.2 秒取樣、1,000 幀且每幀都保留時約涵蓋 200 秒。長影片可使用上方的 900 秒設定，已淘汰的畫面無法補回。

為 **Google Antigravity (AGY)** 打造的 Windows 螢幕與視窗分享外掛（MCP Server + Teams 風格懸浮控制列）。  
搭配 Antigravity 內建 **Voice mode（即時語音）** 使用，讓你像跟同事開 Teams 一樣邊分享畫面、邊口頭討論並直接讓 AGY 協助修改程式碼——全程走你的 AGY 帳號額度，不需要額外申請 Gemini API Key。

---

## 功能特色

- **Teams 風格懸浮控制列（Tkinter，無黑框）**
  - 支援單選特定應用程式視窗、單一顯示器或整個多螢幕桌面
  - 使用 **「預覽與遮罩」** 拖曳框選多個敏感區域，按 **「套用遮罩並分享」** 後，黑色遮罩會套用到即時截圖、游標局部圖與歷史影格
  - 可一鍵 **「收合」** 成頂端迷你條拖曳到角落
  - 透過 Windows `WDA_EXCLUDEFROMCAPTURE` 自動排除於截圖外（不會擋到畫面）
  - 預設關閉分享；關閉控制列視窗時自動停止分享並清空緩衝區
- **內建「設定」頁面（以緩衝時長為主控，自動雙向配平＋可手動微調）**
  - 將 **緩衝時長（`10s`–`900s`）** 設為主要調整項，提供 `15s`／`30s`／`60s`／`120s`／`300s`／`600s`／`900s` 快捷鍵；自動連動配平**取樣間隔（`0.05s`–`5.0s`，最高 20 FPS）**、**最大影格數（最高 `3,500` 幀）**、**JPEG 上限（最高 `1,024 MiB`）**、**OCR 間隔**與**文字事件上限（900 秒時預設 `3,600` 筆）**。
  - 配平後仍可隨時手動覆寫任意欄位；變更取樣間隔時也會即時重算張數與 RAM 上限，底部估算列會顯示實際可涵蓋秒數並在不足時以黃字提醒。
  - 內建**「文件／網頁精準讀字（UI Automation）」**與**「系統聲音緩衝（WASAPI Loopback）」**獨立開關。
- **雙軌背景文字記憶（UI Automation＋ROI WinRT OCR，`search_screen_memory`）**
  - 分享無遮罩的 **PDF 論文、Word、PPT、網頁、VS Code** 單一視窗時，優先透過 Windows `UIAutomation` 直接讀取當前可見範圍的真實文字（零 OCR 錯字、低 CPU，強制跳過密碼欄；**只要啟用任何隱私黑框遮罩就自動停用 UIA**，防止繞過遮罩）。
  - 遊戲與影片畫面自動切換為 **ROI（局部變動區域）WinRT OCR**（實測較全圖掃描快 **3.28 倍**），內建模糊去重與優先權佇列，純記憶體執行、零 API 費用。
  - 支援**批次多關鍵字搜尋（`queries=[...]` 或 `|` 分隔 OR 查詢）**與自動計算 **`context_box`**；搭配 `get_screen_timeline(frames=[...])` **一次工具呼叫即可批次拉回最多 6 個歷史畫面／裁切圖**。
- **純記憶體系統聲音緩衝（WASAPI Process Loopback，`get_shared_audio`）**
  - 分享**單一視窗**時只擷取該視窗行程樹的音訊；分享**整個螢幕**時自動排除 Antigravity 本身行程的語音輸出，**不碰麥克風、絕不干擾語音對話**。
  - 16 kHz 單聲道 PCM 預設保留最近 **60 秒**（約 **`1.9 MB` RAM**），不存長期記憶；停止分享或切換來源時立即清空。
- **高效能動態取樣與記憶體限制**
  - 預設基準間隔 0.8 秒。連續靜止時逐步放慢。偵測到分享範圍內的滑鼠左鍵或右鍵按下時，優先取樣並於約 0.2 秒後再查看。可在設定取消勾選「動態取樣」以固定間隔。
  - 時間、張數、JPEG 資料量三項限制同時生效，預設 120 秒、300 幀、128 MiB。達到任一上限時移除最舊影格。容量可調為 16–512 MiB，程式本身及處理中的原圖會另占記憶體。
- **游標局部高清圖（`get_cursor_region`）**
  - 以游標為中心，預設擷取半徑 400 像素的原始尺寸區域。靠近邊界時只保留分享範圍內的部分。以座標指出游標位置，避免箭頭蓋住文字。
- **時間軸連環圖回看（`get_screen_timeline`）**
  - 優先選入點擊、局部變動及短暫出現的畫面，依時間排列。可針對任一格 `#seq` 檢視儲存的 JPEG（最長邊 1280 像素，JPEG 上限設為 256 MiB 以上時為 1920 像素）。`max_frames=1` 回傳最新一格。輪詢可能漏掉快速點擊或瞬間訊息。
- **高可視滑鼠游標繪製**
  - 一般截圖和歷史影格會在游標可見且位於分享範圍內時繪製箭頭與光圈
- **64 位元 DPI 感知＋局部區域放大**
  - 透過 Win32 `PrintWindow` 與 `DwmGetWindowAttribute` 精準擷取視窗（即使部分被遮擋也能讀取），支援放大檢視左／右／上下／角落小字
- **零外部 MCP SDK 相依**
  - 內建輕量純 Python MCP stdio server，只需要標準 Python 3.10+ 與 `Pillow`

---

## 系統需求

- Windows 10 / 11（64 位元）
- Python 3.10+（含預設 `tkinter`）
- `Pillow`（安裝腳本會自動檢查並安裝）
- Google Antigravity（App 或 CLI）

---

## 快速安裝

升級時請先停止分享、關閉控制列與 Antigravity。使用 ZIP 時請先完整解壓縮，直接從第 2 步開始。安裝後重新開啟 Antigravity，讓 MCP 重新載入工具清單。

1. 下載或 Clone 本專案：
   ```powershell
   git clone https://github.com/chad910213-spec/agy-screen-share.git
   cd agy-screen-share
   ```
2. 雙擊 **`安裝外掛.cmd`**，或在 PowerShell 執行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```
   安裝腳本會自動：
   - 偵測本機 Python 路徑並確認 `Pillow` 已安裝
   - 將外掛複製到 `%USERPROFILE%\.gemini\config\plugins\screen-share`
   - 自動產生對應本機路徑的 `mcp_config.json` 與控制列啟動檔
3. 打開 Antigravity，左側 **外掛程式（Plugins）** 確認 **Screen Share** 已啟用（若畫面尚未刷新，重新整理或重開 App 即可）。

---

## 使用方式

1. 開啟控制列：直接跟 AGY 說 **「打開螢幕分享控制列」**，或雙擊安裝目錄中的 `啟動螢幕分享控制列.cmd`。
2. 選擇視窗或螢幕。一般分享按 **「開始分享」**。若有敏感資訊，先按 **「預覽與遮罩」**，拖曳框選後按 **「套用遮罩並分享」**。需要更改遮罩或切換遮罩來源時，請先停止分享。
3. 開啟 Antigravity **Voice mode**（空輸入框點 **Start Voice mode**，或 CLI 輸入 `/voice live`／按 `F6`），直接像開 Teams 一樣對話：
   - 「你看我滑鼠指的這裡哪裡怪怪的？」
   - 「我剛剛點了幾下都沒反應，幫我看剛才這 15 秒發生什麼事」
   - 「幫我放大看右下角那個終端機報錯」
   - 「幫我切換分享到 VS Code 視窗」
4. 結束時點 **「停止分享」**、關閉控制列，或直接說 **「停止螢幕分享」**。

---

## 提供的 MCP 工具（`screen-share-mcp`）

| 工具名稱 | 說明 |
| --- | --- |
| `open_share_bar` | 開啟或帶至前景 Teams 風格懸浮控制列 |
| `get_share_status` | 查詢目前是否分享中、目標、採樣間隔與緩衝影格統計 |
| `list_share_targets` | 列出所有顯示器與可見視窗標題（不截圖） |
| `set_share_target` | 依使用者明確指令切換分享特定視窗、單一螢幕或整個桌面 |
| `get_shared_screen` | 擷取目前畫面（含游標），支援 `region` 區域放大與 `include_timeline` |
| `find_screen_evidence` | 批次搜尋歷史影格，依時間、區域、文字、型號或事件直接回傳局部圖 |
| `review_screen` | 定格、原尺寸裁切、指定秒數對照及逐頁查閱 |
| `get_demo_recap` | 回顧最近 1–30 秒的操作、短暫提示、文字變化、系統聲音狀態及局部放大圖 |
| `get_shared_audio` | 聽取最近 2–60 秒的電腦／指定視窗系統聲音（純記憶體 WASAPI Loopback，不錄麥克風、自動排除 AGY 語音） |
| `get_cursor_region` | 原始尺寸的游標局部圖，`radius` 為 1–1280 像素，游標隱藏或超出分享範圍時回報錯誤 |
| `search_screen_memory` | 零圖片 Token 搜尋／批次多關鍵字查詢（`queries`／`|`）背景雙軌文字記憶（無遮罩文件優先 UI Automation 精準讀字＋ROI WinRT OCR 備援） |
| `get_screen_timeline` | 輸出最近 N 秒連環圖、用 `before_seq` 連續分頁、用 `frame_seq` 單張檢視，或用 `frames=[{seq, box?}, ...]` 一次批次檢視最多 6 個歷史畫面／裁切圖 |
| `show_what_i_saw` | 在桌面彈出／聚焦「AGY 視角」同步視窗，直接確認 AGY 剛才實際看到的畫面 |
| `stop_sharing` | 立即停止分享並清空記憶體中的暫存影格 |

---

## 專案結構

```text
agy-screen-share/
├── plugin.json                # Antigravity 外掛定義
├── mcp_config.example.json    # MCP 設定範本（安裝腳本會自動產生 mcp_config.json）
├── install.ps1                # Windows 一鍵安裝腳本
├── 安裝外掛.cmd               # 雙擊安裝入口
├── 啟動螢幕分享控制列.cmd     # 可攜版控制列啟動檔
├── rules/AGENTS.md            # 常駐觸發規則
├── skills/screen-share/SKILL.md # AGY 操作指引
└── server/
    ├── win_capture.py         # 64-bit Win32 DPI 感知視窗／螢幕擷取與游標繪製
    ├── redaction.py           # 預覽框選座標換算與遮罩
    ├── sampling.py            # 滑鼠點擊偵測與動態取樣
    ├── share_state.py         # 跨行程分享狀態管理
    ├── frame_buffer.py        # 背景環形影格緩衝、變化偵測與時間軸連環圖合成
    ├── event_memory.py        # 雙軌背景文字記憶（UI Automation＋ROI WinRT OCR）、模糊去重與批次搜尋
    ├── uia_reader.py          # Windows UI Automation 文件／網頁精準讀字（僅可見範圍、有黑框遮罩時停用）
    ├── audio_buffer.py        # 純記憶體 Windows WASAPI Process Loopback 系統音訊環形緩衝
    ├── ocr_queue.py           # 點擊與短暫變化的 OCR 排程
    ├── demo_recap.py          # 操作摘要與重點區域裁切
    ├── review_screen.py       # 定格多時間點對照與高解析度區域裁切
    ├── share_ui.py            # Tkinter Teams 風格懸浮控制列
    └── mcp_server.py          # 免外部相依 Python MCP stdio 伺服器
```

## 隱私與用量提醒

- **遮罩只對本次分享有效**。它會固定遮住影像上的矩形，不會追蹤捲動的文字、移動的視窗或隱藏視窗標題。分享尺寸改變時會停止並要求重新設定。選擇「整個桌面」會分享所有顯示器。
- 指定視窗失效、無法單獨擷取或顯示器身分改變時會停止分享。視窗最小化時暫停擷取，還原後可繼續。切換來源會清空前一次的歷史影格。
- 歷史緩衝在本機 RAM。供「AGY 視角」檢視的最新單張與時間軸會暫存在 `state/latest.jpg` 和 `state/latest_timeline.jpg`。正常停止或切換分享時會刪除，檔案遭占用時會回報錯誤。程式異常終止可能留下暫存檔。已透過 MCP 傳給用戶端的圖片可能由模型服務處理，停止分享無法撤回已送出的內容。
- **額度**：單次檢視與多格時間軸圖片會消耗多模態 Token 額度；平時只需要看現在畫面時用一般查詢即可，真的要追蹤連續操作再請 AGY 看時間軸，或將採樣間隔調為 `1.0 秒`／`2.0 秒`。

## 測試

在 Windows 專案根目錄執行 `python -m unittest discover -s tests -v`。測試使用合成影像、暫存目錄與隱藏的 Tkinter 控制項，不擷取實際桌面。

想實測本機處理速度，可執行 `python tests/demo_replay.py --save-board recap.jpg`。它會用 10 秒模擬一次點擊和三次各 0.2 秒的錯誤提示，使用實際取樣排程及 Windows OCR，列出出現、拍到、事後能搜尋到的錯誤碼，並輸出回顧圖。結果會受電腦負載與已安裝的 OCR 語言包影響。

## License

[MIT](LICENSE)
