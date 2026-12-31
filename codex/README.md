# Codex Screen Share 2.6.1

在 Windows 的 Codex 對話裡查看指定視窗、螢幕、滑鼠旁的小字，或回看剛才的操作。這個版本使用本機 Python MCP 服務 `screen_share` 和 Codex 技能 `codex-screen-share`，不需額外的模型 API 金鑰。可以和 AGY 版本並存，兩邊不共用截圖或分享狀態。

## 安裝

1. 確認本機有 Windows 10 或 11、64 位元 Python 3.10 以上（含 Tcl/Tk）及 Windows 版 Codex。安裝程式會尋找 Codex CLI 或桌面版內附的 CLI。缺少 Pillow 時會呼叫 pip 安裝。
2. 完整解壓縮 ZIP，雙擊 **安裝 Codex 螢幕分享.cmd**。安裝程式會呼叫 `codex mcp add`，保留其他 MCP 設定。若有其他同名服務或目錄，會停止安裝並顯示原因。
3. 完整退出並重新開啟 Codex，開一個新對話，輸入 **「使用 $codex-screen-share 打開螢幕分享控制列」**。
4. 在控制列選取一個視窗或螢幕。確認沒有敏感資訊後按 **開始分享**。需要遮住部分內容時，先按 **預覽與遮罩**，在預覽圖上拖曳畫出黑框，再按 **套用遮罩並分享**。
5. 回到同一個對話提問。結束時按 **停止分享** 或關閉控制列。

## 即時示範

在控制列選「設定 → 即時演示 → 套用並儲存」，分享後操作 10–30 秒。試著問「剛才 15 秒我點了哪裡？請放大核對閃過的訊息」。回顧會挑選首尾畫面和關鍵局部圖。需要逐步確認時可以讓 Codex 依時間軸接續翻頁。時間很短的提示仍可能落在兩次取樣之間。

| 想做的事 | 對應工具 |
| --- | --- |
| 查看目前畫面或滑鼠附近 | get_shared_screen、get_cursor_region |
| 回顧、核對歷史畫面、定格比對 | get_demo_recap、get_screen_timeline、review_screen |
| 搜尋畫面文字 | search_screen_memory |
| 匯出最近 2–60 秒播放聲音 | get_shared_audio |
| 開啟控制列、列出或指定目標 | open_share_bar、list_share_targets、set_share_target |
| 查詢狀態、核對送出畫面、結束 | get_share_status、show_what_i_saw、stop_sharing |

## 隱私與限制

每個 MCP 程序有獨立的控制列和暫存目錄。重新連線須重新開始分享。未遮罩的單一視窗可使用 UI Automation 讀字。遮罩、較舊影格、點擊與已標記的短暫畫面使用 Windows OCR。辨識結果可能有錯，重要數字應核對圖片。

聲音預設關閉。需要時在設定中勾選「播放聲音緩衝」。視窗模式依程序樹擷取，可能包含同一程式其他分頁的聲音。無法隔離時停止擷取聲音。螢幕或桌面模式可能收進所有應用程式播放的聲音。不開啟麥克風。畫面遮罩無法遮蔽音訊。

音訊工具會回傳音量活動和本機 WAV 路徑，聆聽或轉錄取決於目前對話可用的工具。圖片預覽和匯出的 WAV 會暫存在安裝位置的 state 子目錄，正常停止或切換分享時刪除。異常退出可能留下檔案。已傳到對話的內容無法撤回。

## 更新、移除與測試

升級前先停止分享並關閉控制列。可直接執行安裝程式更新本套件管理的 2.x 安裝。移除時雙擊「移除 Codex 螢幕分享.cmd」。預設位置是使用者目錄的 .codex，若有設定 CODEX_HOME 則使用該位置。

Windows 上可執行 python -B -m unittest discover -s tests 及 python -B tests/demo_replay.py。預設跳過真實播放音訊測試，演示使用合成畫面。基於 AGY Screen Share 2.6.1（6d14e69），授權見 LICENSE。
