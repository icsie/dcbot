# dcbot｜Discord 個人記錄助理

在 11 個私人頻道收存文字與附件、管理待辦、追蹤生活規則。資料存於本機 SQLite，#想法 和 #學習 可選用地端 LLM。

[日常操作](tips.md) · [排錯手冊](TROUBLESHOOTING.md) · [驗收清單](ACCEPTANCE.md)

[v1.5 Docker 部署指南](DEPLOYMENT.md) · 下方為 Windows 開發與啟動方式。正式與開發環境不可同時使用同一個 Bot。

## 日常啟動

在專案根目錄執行 PowerShell。只啟動一份，停止時按 Ctrl+C。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m dcbot --connect
```

顯示「Discord 已連線」後試用 `/list`、`/search`、`/help`。到 #管理 輸入 `操作面板` 建立或更新置頂入口。

## 首次設定

使用 Python 3.14。在 Discord 建立 Bot，啟用 Message Content Intent，透過 Guild Install 加入私人伺服器。允許查看頻道、讀取歷史、發訊息、附檔及使用應用程式指令。深入討論另需建立私人討論串及串內發言權限。

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

1. 根目錄 `.env` 填 `DISCORD_TOKEN`。密鑰不要放入版本庫。
2. 新建頻道時暫時授予管理頻道權限，執行 `& $py -m dcbot.setup_channels` 產生 `config.toml`。已有設定不會覆寫。
3. 若已有頻道，略過上一步，依 `config.example.toml` 填本人、伺服器及 11 個頻道 ID。頻道直接拒絕 @everyone 查看，只允許本人及 Bot。
4. 核對時區、提醒、備份時間及路徑。執行 `& $py -m dcbot --check-config` 檢查格式，再依上方指令連線。

## 地端 AI（選用）

在 `.env` 填 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_CA_FILE`。固定來源網卡才填 `LLM_LOCAL_ADDRESS`。修改後重啟。

```powershell
& $py -m dcbot --check-llm
& $py -m dcbot --test-llm
```

前者離線檢查，後者傳送合成問題。在 #管理 分別輸入 `啟用AI 想法`、`啟用AI 學習`，各自在五分鐘內確認，再查 `AI狀態`。

一般分析送出該筆文字，單筆可用 `!noai ` 前綴略過。探索會帶入標籤與舊建議。私人討論包含原文、回答、標籤、確認合併的內容及最近 7 則對話，每則最多 1,200 字。續答另帶入本次已生成內容。

## 備份與復原

預設資料在 `data/`，備份在 `backups/`。升級前先在 #管理 輸入 `備份`，或停機後執行以下指令。最後一行請換成實際批次目錄。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m dcbot --backup
& $py -m dcbot --restore-test .\backups\批次名稱
```

隔離還原只寫入 `restore-tests/`。舊備份可能含已刪記錄。升級前的 SQLite 快照不含附件。設定、憑證和常用偏好需另存。

## 開發

離線測試與實機核對見 [ACCEPTANCE.md](ACCEPTANCE.md)。本機文件入口是 `docs/Requirements.md`。依現有 Git 設定，`docs/` 不隨程式提交。
