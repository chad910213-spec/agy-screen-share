# AGY Screen Share 2.3.1

## 影片與遊戲問答

先開始分享播放器視窗，播放至少 30 秒。到要提問的時刻，立即說 **「用 review_screen 定格現在和前 15、30 秒，後面各題沿用這次定格」**，再送出問題。需要精準對齊時可先暫停播放器並立即定格。若暫停後等很久才定格，回看的會是暫停畫面。時間以實際經過的秒數計算。

- `review_screen` 保留一張已套遮罩的原尺寸畫面和最近最多 32 秒、64 MiB 的歷史影格參照。會額外占用 RAM。重新定格、停止分享或切換來源後，舊編號失效。定格期間背景仍會持續取樣。AGY 視角只顯示該批最後一張。
- 用相同的 `review_id` 搭配 `box=[左,上,右,下]`（全圖千分比）先裁切再縮圖。用 `seconds_ago=[30,15,0]` 比較時間點，或用 `page_start=0` 開始每次讀六張連續影格，再依 `next_start` 逐頁讀取。缺少的時間點列在 `missing_sec`。
- `get_screen_timeline(before_seq=0)` 從最新九張開始，傳入 `next_before_seq` 往前翻。這是仍在滾動的緩衝，舊幀可能過期。逐頁查看會增加模型用量，建議只讀相關時段。
- 0.2 秒取樣、1,000 幀且每幀都保留時約涵蓋 200 秒。若需涵蓋 10 分鐘，可改為固定 0.8 秒、600 秒、1,000 幀，仍受 JPEG 容量及提問延遲影響。外掛不錄音，也無法補回已淘汰的內容。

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
- **內建「設定」頁面（即時套用，免重開外掛）**
  - 可自訂**取樣間隔（`0.2s`–`5.0s`）**、**緩衝時長（`10s`–`600s`）**、**最大保留影格數（`20`–`1000`）**、**JPEG 壓縮品質**與**變化偵測靈敏度**，並內建**「依時長與間隔自動計算」**與**即時記憶體用量預估**
- **背景事件記憶（本機離線 WinRT OCR，`search_screen_memory`）**
  - 分享期間背景獨立執行緒會自動對**已完成隱私遮罩**的緩衝影格進行本機 Windows WinRT OCR（純記憶體執行、零硬碟暫存檔、零 API 費用，預設每 2 秒或在點擊／大變動時優先索引），並內建**模糊去重**抑制靜態 UI 雜訊（同時完整保留數字、時間碼與比分變化）。
  - 支援**批次多關鍵字搜尋（`queries=[...]` 或 `|` 分隔 OR 查詢）**與自動計算可讀範圍 **`context_box`**；搭配 `get_screen_timeline(frames=[...])` **一次工具呼叫即可批次拉回最多 6 個歷史畫面／裁切圖**，將多題長片回顧從 4～5 輪工具往返壓縮到 **2 輪**，且背景索引新鮮時零阻塞秒回！
  - 可在設定頁面隨時開關「背景事件記憶」與調整索引間隔（1–15 秒）；停止分享或切換來源時立即清空所有記憶體事件。
- **高效能動態取樣與記憶體限制**
  - 預設基準間隔 0.8 秒（熱路徑背景 JPEG 跳過 2-pass Huffman 掃描，編碼耗時減半以上）。連續靜止時逐步放慢。偵測到分享範圍內的滑鼠左鍵或右鍵按下時，優先取樣並於約 0.2 秒後再查看。可在設定取消勾選「動態取樣」以固定間隔。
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
| `review_screen` | 定格、原尺寸裁切、指定秒數對照及逐頁查閱 |
| `get_cursor_region` | 原始尺寸的游標局部圖，`radius` 為 1–1280 像素，游標隱藏或超出分享範圍時回報錯誤 |
| `search_screen_memory` | 零圖片 Token 搜尋／批次多關鍵字查詢（`queries`／`|`）背景本機 OCR 事件記憶（最多 10 分鐘），回傳 `frame_seq`、`box` 與預先擴展的 `context_box` |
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
    ├── event_memory.py        # 本機離線 WinRT OCR 背景事件記憶、模糊去重與批次搜尋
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

## License

[MIT](LICENSE)
