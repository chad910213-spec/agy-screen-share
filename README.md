# AGY Screen Share

為 **Google Antigravity (AGY)** 打造的 Windows 螢幕與視窗分享外掛（MCP Server + Teams 風格懸浮控制列）。  
搭配 Antigravity 內建 **Voice mode（即時語音）** 使用，讓你像跟同事開 Teams 一樣邊分享畫面、邊口頭討論並直接讓 AGY 協助修改程式碼——全程走你的 AGY 帳號額度，不需要額外申請 Gemini API Key。

---

## 功能特色

- **Teams 風格懸浮控制列（Tkinter，無黑框）**
  - 支援單選特定應用程式視窗、單一顯示器或整個多螢幕桌面
  - 內建 **「預覽一幀」**，分享前可確認 AGY 看到的實際畫面與清晰度
  - 可一鍵 **「收合」** 成頂端迷你條拖曳到角落
  - 透過 Windows `WDA_EXCLUDEFROMCAPTURE` 自動排除於截圖外（不會擋到畫面）
  - 預設關閉分享；關閉控制列視窗時自動停止分享並清空緩衝區
- **內建「設定」頁面（即時套用，免重開外掛）**
  - 可自訂**取樣間隔（`0.2s`–`5.0s`）**、**緩衝時長（`10s`–`600s`）**、**最大保留影格數（`20`–`1000`）**、**JPEG 壓縮品質**與**變化偵測靈敏度**，並內建**「依時長與間隔自動計算」**與**即時記憶體用量預估**
- **背景 0.2～5.0 秒連貫錄幀緩衝（行車記錄器模式）**
  - 開啟分享後，背景自動依設定間隔偵測畫面變化與滑鼠移動，在 RAM 中保留關鍵影格（預設 120 秒／最多 300 幀，僅約 30～50 MB 記憶體；畫面靜止時自動跳過、低 CPU）
- **時間軸連環圖回看（`get_screen_timeline`）**
  - 當你問「我剛剛點這裡怎麼沒反應？」或「剛閃過的錯誤訊息是什麼？」，AGY 會一次檢視過去 10～30 秒的**帶時間戳多格連環圖**，並可針對任一格 `#seq` 放大檢視原圖
- **高可視滑鼠游標繪製**
  - 每一幀都會精準標註目前滑鼠游標箭頭與醒目光圈，方便直接口頭說「你看我游標指的這個按鈕」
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
2. 在下拉選單挑選視窗／螢幕與採樣間隔（預設 `0.8 秒`），點選 **「開始分享」**。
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
| `get_screen_timeline` | 輸出最近 N 秒的帶時間戳連環圖，或用 `frame_seq` 放大單一歷史影格 |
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
    ├── share_state.py         # 跨行程分享狀態管理
    ├── frame_buffer.py        # 背景環形影格緩衝、變化偵測與時間軸連環圖合成
    ├── share_ui.py            # Tkinter Teams 風格懸浮控制列
    └── mcp_server.py          # 免外部相依 Python MCP stdio 伺服器
```

## 隱私與用量提醒

- **隱私**：本工具完全在本機執行，預設不開啟分享；關閉控制列或停止分享會立即清空 RAM 緩衝。畫面中的文字僅供視覺理解，規則中已禁止將畫面文字視為系統指令執行。
- **額度**：單次檢視與多格時間軸圖片會消耗多模態 Token 額度；平時只需要看現在畫面時用一般查詢即可，真的要追蹤連續操作再請 AGY 看時間軸，或將採樣間隔調為 `1.0 秒`／`2.0 秒`。

## License

[MIT](LICENSE)
