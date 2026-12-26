# dcbot｜Discord 個人記錄助理

dcbot 是一個規劃給本人使用的 Discord 機器人。第一版預計在本機保存訊息原文與附件，支援關鍵字搜尋、待辦提醒及每日完整備份。

例如，記下「今天換了輪胎」後，可以搜尋「輪胎」找回原文。若想每月追蹤里程，需要另外設定週期提醒。

## 開發狀態

T01-6 已完成 SQLite 私人空間初始化與離線測試。Discord 已實機連線，收訊與頻道權限仍待實測。下一步是 T02 保存原文與附件。第一版不呼叫外部 AI。

## Windows 開發環境

本機已驗證 Python 3.14.3（64 位元）與 pip 25.3。首次建置時，在專案根目錄開啟 PowerShell，依序執行以下指令。下載套件需要網路，無需 Discord Token。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`venv` 建立專案專用的 Python 環境。`pip` 依 [requirements.txt](requirements.txt) 安裝已固定版本的套件，包含用來接收 Discord 事件的 `discord.py` 和提供台北時區資料的 `tzdata`。直接指定環境內的 Python，無需另外啟用環境。

已建好環境時，可直接執行以下離線檢查。

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -c "import discord, sqlite3; from zoneinfo import ZoneInfo; print(discord.__version__, ZoneInfo('Asia/Taipei'), sqlite3.connect(':memory:').execute('SELECT 1').fetchone())"
```

預期看到 `No broken requirements found.` 和 `2.7.1 Asia/Taipei (1,)`。最後的 `(1,)` 是 SQLite 在記憶體中執行查詢的結果，不會建立資料庫檔案。

## 離線啟動與測試

在專案根目錄執行第一行啟動程式，第二行執行全部離線測試。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m dcbot
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

目前程式印出「dcbot 離線啟動成功，尚未連線 Discord。」後就會結束。此階段不需要 Token。

| 檔案 | 用途 |
| --- | --- |
| `dcbot/__init__.py` | 將目錄標記為 Python 套件，匯入時不啟動程式。 |
| `dcbot/__main__.py` | 執行 `python -m dcbot` 時，Python 會執行這個模組並呼叫 `main()`。 |
| `dcbot/app.py` | 定義 `main()`，集中管理啟動流程。 |
| `tests/test_startup.py` | 在獨立程序中驗證無金鑰啟動與匯入行為。 |

## 離線練習設定

[config.example.toml](config.example.toml) 使用假 ID，包含擁有者、伺服器和 11 個頻道。時間採台北時區，預設早上 8 點提醒、凌晨 3 點備份。相對路徑從設定檔所在目錄起算，資料與備份目錄不可重疊。

在 PowerShell 暫時設定假 Token，檢查範例後還原原本的環境變數。

```powershell
$previousToken = $env:DISCORD_TOKEN
try {
  $env:DISCORD_TOKEN = 'offline-demo'
  .\.venv\Scripts\python.exe -X utf8 -m dcbot --check-config config.example.toml
} finally {
  $env:DISCORD_TOKEN = $previousToken
  Remove-Variable previousToken
}
```

預期顯示「設定格式檢查通過，尚未連線 Discord。」這只檢查設定格式與 Token 是否有值，尚未驗證 Discord 登入、頻道權限或磁碟寫入。

**若要自動建立頻道，請跳過下方手動步驟，直接前往[自動建立 11 個私人文字頻道](#自動建立-11-個私人文字頻道)。** 初始化完成前不要複製範例，否則現有檔案會阻止自動建立。

### 手動設定（已備妥 11 個頻道時）

複製範例後，用編輯器打開 `config.toml`，將 `owner_id` 換成本人使用者 ID、`guild_id` 換成伺服器 ID，再將 `[channels]` 下的 11 個數字逐一換成對應頻道的 ID。保留欄位名稱，數字不用引號。儲存後再執行 `--check-config`。

```powershell
if (-not (Test-Path .\config.toml)) {
  Copy-Item .\config.example.toml .\config.toml
}
notepad .\config.toml
```

```powershell
.\.venv\Scripts\python.exe -X utf8 -m dcbot --check-config
```

[config.py](dcbot/config.py) 用 `tomllib` 讀取 TOML，並用 `os.getenv` 讀取環境變數 `DISCORD_TOKEN`。未設定時會提示缺少該變數。單獨建立 `.env` 檔案不會設定環境變數，本專案目前不自動載入該檔案。請勿將真實 Token 寫入 TOML 或提交至 Git。

## SQLite 私人空間

先確認本機 `config.toml` 的 `owner_id` 和 `guild_id` 已換成實際 ID。若要自動建立頻道，先完成下方的 Discord 初始化。接著在專案根目錄執行以下指令，無需 Token 或網路。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m dcbot --init-db
```

第一次執行會在 `data_dir` 下建立 `dcbot.sqlite3`，預設位置為 `data/dcbot.sqlite3`。再次執行會檢查歸屬，成功時顯示「SQLite v1 私人空間已就緒。」使用 `--connect` 也會在登入前執行相同檢查。`--check-config` 僅檢查設定，不建立資料庫。

[storage.py](dcbot/storage.py) 透過 Python 內建的 `sqlite3` 管理兩張表，目前尚未儲存訊息或附件。

| 資料表 | 用途 |
| --- | --- |
| `owner` | 主鍵 `user_id` 唯一識別本人。Discord ID 以文字儲存，避免超出 SQLite 有號整數範圍。 |
| `space` | 第一版只允許主鍵 `id = 1`。外鍵 `owner_id` 指向 `owner.user_id`，`guild_id` 指定伺服器。 |

**初始化與復原**　只有空白資料庫會從版本 0 建立為版本 1。建表、寫入歸屬及設定 `PRAGMA user_version` 在同一筆交易中完成。若失敗，變更會回滾，排除權限或鎖定問題後可重跑。若版本未知或歸屬不符，請保留原檔並核對程式版本、ID 與資料路徑。要建立另一個私人空間時，改用新的空目錄。

## Discord 接入（選用）

不帶參數執行仍會離線結束。只有加上 `--connect` 才會登入 Discord，持續等待事件，按 Ctrl+C 結束。

[discord_adapter.py](dcbot/discord_adapter.py) 使用 `discord.Client` 接收事件。Intents 決定要訂閱的事件和資料。程式訂閱伺服器、伺服器訊息與訊息內容，未訂閱私訊或成員清單。

- `async def` 定義非同步函式。`await client.start(...)` 等待連線工作結束，期間事件迴圈可執行其他工作。
- `on_ready()` 在連線就緒時印出本機提示，重新連線後可能再次觸發。
- `on_message()` 忽略 Bot、Webhook、私訊和設定範圍外的訊息。本人在指定伺服器與頻道發言時，本機只顯示收訊提示，不印原文、不儲存、不回覆。

### 私人測試伺服器操作

1. 在 [Discord Developer Portal](https://discord.com/developers/applications) 建立或選取測試用應用程式。在 Bot 頁面的 Privileged Gateway Intents 啟用 Message Content Intent。
2. 在 Installation 啟用 Guild Install。私人 Bot 的 Install Link 選 None，再到 OAuth2 URL Generator 勾選 `bot` 和 View Channels。若要自動建立頻道，一併勾選 Manage Channels。使用應用程式擁有者帳號開啟產生的連結，將 Bot 加入私人測試伺服器。
3. 在 Discord 使用者設定 → 進階啟用開發者模式。右鍵點伺服器圖示複製伺服器 ID，右鍵點自己的頭像複製使用者 ID。
4. 若要自動建立頻道，暫時授予 Bot「管理頻道」及「檢視頻道」，不需要管理員權限。若已手動建立頻道，請在本機 `config.toml` 填妥所有 ID 並略過初始化。

### 自動建立 11 個私人文字頻道

在專案根目錄開啟新的 PowerShell，使用隱藏提示輸入 Bot Token。環境變數會留在這個視窗及其子程序，請勿將 Token 寫進指令或貼到聊天。

```powershell
$secret = Read-Host "Bot Token" -AsSecureString
$env:DISCORD_TOKEN = [System.Net.NetworkCredential]::new("", $secret).Password
$secret.Dispose()
.\.venv\Scripts\python.exe -X utf8 -m dcbot.setup_channels
```

登入後會列出 Bot 已加入的伺服器。若目標不在清單中，請先用 Guild Install 將這個 Bot 加入目標伺服器。從清單複製伺服器 ID，再輸入本人使用者 ID，核對預覽。直接按 Enter 取消，再次輸入伺服器 ID 才會建立。程式會在 `dcbot` 分類下建立缺少的頻道，並將 ID 寫入新的 `config.toml`。一般成員無法查看，伺服器擁有者與管理員仍能查看。請使用自己的私人測試伺服器。

程式只比對 Bot 看得見的分類與頻道。請先確認沒有被隱藏的同名分類。分類外的同名頻道不會沿用。若中斷，請先檢查現況再重跑。程式不覆寫既有設定，不刪除頻道，也不修改既有權限。完成後可移除 Bot 的「管理頻道」權限。

在同一視窗執行以下指令，確認設定通過後再連線。按 Ctrl+C 停止後清除環境變數。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m dcbot --check-config
.\.venv\Scripts\python.exe -X utf8 -m dcbot --connect
Remove-Item Env:DISCORD_TOKEN
```

### 日後重新連線

已有設定檔時，在新的 PowerShell 視窗執行下列指令。指令會在結束時移除該視窗的暫用環境變數。

```powershell
$secret = Read-Host "測試 Bot Token" -AsSecureString
try {
  $env:DISCORD_TOKEN = [System.Net.NetworkCredential]::new("", $secret).Password
  .\.venv\Scripts\python.exe -X utf8 -m dcbot --connect
} finally {
  Remove-Item Env:DISCORD_TOKEN -ErrorAction SilentlyContinue
  $secret.Dispose()
}
```

### 驗證頻道分流

更新程式後請重啟 Bot。看到「Discord 已連線」後，用本人帳號在私人測試伺服器的 `#生活` 與 `#查詢` 分別輸入「輪胎」。終端機應依序顯示以下兩行。

```text
已收到本人訊息：#生活 → 一般記錄
已收到本人訊息：#查詢 → 歷史查詢
```

[Discord 接入層](dcbot/discord_adapter.py) 將訊息來源轉成 `Source`。[Router.resolve()](dcbot/routing.py) 排除 Bot 和 Webhook，核對本人及伺服器，再依設定的頻道 ID 找出用途。未通過時不輸出任何訊息。頻道改名後仍顯示下表的預設名稱。

| 頻道 | 分流結果 |
| --- | --- |
| inbox | 一般記錄，預設未分類 |
| 工作、生活、學習、想法、收藏 | 一般記錄，預設使用同名分類 |
| 待辦、提醒 | 分別進入待辦管理、提醒操作 |
| 查詢、管理 | 分別進入歷史查詢、系統管理 |
| ai討論 | 討論記錄，AI 未啟用 |

現階段只在終端機顯示用途，不儲存、搜尋或回覆。可在未設定的頻道傳送測試訊息，確認終端機保持安靜。

參考 [Discord 應用程式入門](https://docs.discord.com/developers/quick-start/getting-started) 與 [discord.py Intents 說明](https://discordpy.readthedocs.io/en/stable/intents.html)。

### 首次連線排錯紀錄

| 遇到的問題 | 解法 |
| --- | --- |
| 找不到本人使用者 ID | 啟用開發者模式，在伺服器成員列表右鍵點自己的名字，選「複製使用者 ID」。 |
| Bot 登入成功，查詢伺服器卻回傳 `10004` | 將伺服器與成員查詢錯誤分開顯示。初始化時先列出 Bot 已加入的伺服器，從清單核對 ID。若缺少目標伺服器，先完成 Guild Install。 |
| 私人 Bot 無法儲存預設安裝連結 | 保持 Public Bot 關閉，將 Install Link 設為 None，改用明確指定 `bot` scope 的 [OAuth2 邀請連結](https://docs.discord.com/developers/topics/oauth2)。 |
| `--check-config` 找不到設定檔 | 自動建立流程要先執行 `python -m dcbot.setup_channels`，等它產生 `config.toml` 後再檢查。提前複製範例會觸發防覆寫保護。 |

最後執行 `python -X utf8 -m dcbot --connect`，終端機顯示「Discord 已連線，等待指定頻道的訊息。」尚待逐一確認 11 個頻道的建立結果、權限與實際收訊。

## 完整學習與開發路線

T00 是專案準備階段。為了逐步練習，將[開發任務](docs/Tasks.md)中的 T01 拆成六個小階段。每階段完成後勾選進度，並用一句話記下成果與驗證方式。

| 完成 | 階段 | 實作內容 | 學習重點 |
| :---: | --- | --- | --- |
| ✓ | T00 | 專案初始化 | Git、README、.gitignore |
| ✓ | T01-1 | 建立 Python 開發環境 | 虛擬環境、pip、相依套件 |
| ✓ | T01-2 | 建立專案骨架 | 模組、目錄結構、程式進入點 |
| ✓ | T01-3 | 管理本機設定 | 環境變數、Token、設定驗證 |
| ✓ | T01-4 | 接入 Discord Bot | 事件、async、await |
| ✓ | T01-5 | 驗證本人身分與分流 11 個頻道 | 權限、訊息路由、離線測試 |
| ✓ | T01-6 | 初始化 SQLite | SQL、資料表、資料歸屬 |
| | T02 | 保存原文與附件 | 檔案操作、交易、避免重複建檔 |
| | T03 | 加入分類、標籤與搜尋 | 資料關聯、SQL 查詢 |
| | T04 | 建立待辦與週期提醒 | 排程、狀態管理、重啟補送 |
| | T05 | 同步編輯與確認刪除 | 事件同步、確認機制 |
| | T06 | 備份與還原 | 資料完整性、例外處理 |
| | T07 | 整合與驗收 | 整合測試、部署準備 |

### 階段紀錄

- **T00** 建立 Git 儲存庫與 README，並用 `git check-ignore` 確認本機設定和私人資料會被排除，設定範例可納入版本控制。

- **T01-1** 建立 `.venv` 並固定套件版本，離線確認相依關係、Discord 套件匯入、台北時區與 SQLite 查詢正常。
- **T01-2** 建立套件與程式進入點，透過兩項離線測試確認無金鑰也能啟動，單純匯入模組時不會輸出訊息（R13、D03 啟動部分）。

- **T01-3** 加入設定範例與離線檢查，測試缺少憑證、頻道 ID 重複、時間與路徑錯誤，以及修正設定後重新讀取。

- **T01-4** 新增 `--connect`，以模擬事件驗證收訊、來源過濾與連線錯誤處理（H01、H05 接入部分）。
- **T01-5** 集中管理頻道用途，離線驗證 11 個頻道分流、拒絕未授權來源及改名後依 ID 辨識（H01 訊息入口部分）。
- **T01-6** 建立 SQLite v1 擁有者與私人空間，離線驗證重啟、外鍵、歸屬不符與交易回滾（H01、D03 初始化部分）。

## 本機資料

Token 由環境變數提供。專案根目錄的 `.env`、`config.toml`、`data/`、`attachments/`、`logs/` 與 `backups/` 已列入 Git 排除清單。設定範例只能使用假資料。

## 開發文件

從[需求與驗收案例](docs/Requirements.md)了解功能範圍，再依[開發任務](docs/Tasks.md)逐階段實作。技術選擇參考[架構提案](docs/Architecture.md)，開發與測試遵循[協作規範](docs/AGENTS.md)。
