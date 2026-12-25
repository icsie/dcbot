# dcbot｜Discord 個人記錄助理

dcbot 是一個規劃給本人使用的 Discord 機器人。第一版預計在本機保存訊息原文與附件，支援關鍵字搜尋、待辦提醒及每日完整備份。

例如，記下「今天換了輪胎」後，可以搜尋「輪胎」找回原文。若想每月追蹤里程，需要另外設定週期提醒。

## 開發狀態

目前已完成需求規劃與 Git 初始化，尚無可執行的 Bot。預計先在 Windows 使用 Python、discord.py 與 SQLite 開發。離線測試使用模擬事件，實際連接 Discord 時才需要網路與 Bot Token。第一版不呼叫外部 AI。

## 本機資料

Token 由環境變數提供。專案根目錄的 `.env`、`config.toml`、`data/`、`attachments/`、`logs/` 與 `backups/` 已列入 Git 排除清單。設定範例只能使用假資料。

## 開發文件

從[需求與驗收案例](docs/Requirements.md)了解功能範圍，再依[開發任務](docs/Tasks.md)逐階段實作。技術選擇參考[架構提案](docs/Architecture.md)，開發與測試遵循[協作規範](docs/AGENTS.md)。
