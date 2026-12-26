# dcbot｜Discord 個人記錄助理

dcbot 是供本人使用的 Discord 機器人，在本機保存訊息原文與附件，支援關鍵字搜尋、待辦提醒及每日完整備份。

例如，記下「今天換了輪胎」後，可以搜尋「輪胎」找回原文。若想每月追蹤里程，需要另外設定週期提醒。

## 開發狀態

v1.1 T09 已完成本機規則計算與 SQLite v6 儲存。執行 `.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -k L0 -v` 可用隔離資料檢驗 L02、L03。Discord 規則指令與提醒尚未接入。

T07 離線整合驗收已通過。已確認 Discord 連線成功，實際頻道權限、訊息收存與互動流程仍待核對。請參閱[驗收紀錄與私人伺服器清單](ACCEPTANCE.md)。第一版不呼叫外部 AI。

首次使用請依序建立 Windows 環境、確認離線啟動、設定私人測試伺服器與頻道、初始化 SQLite，最後才執行 `--connect`。已連線的 Bot 會發出訊息並補送到期提醒。請勿同時執行多個實例。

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

第一次執行會在 `data_dir` 下建立 `dcbot.sqlite3`，預設位置為 `data/dcbot.sqlite3`。再次執行會檢查歸屬，成功時顯示「SQLite v6 私人空間已就緒。」使用 `--connect` 也會在登入前執行相同檢查。`--check-config` 僅檢查設定，不建立資料庫。

[storage.py](dcbot/storage.py) 透過 Python 內建的 `sqlite3` 管理資料表。

| 資料表 | 用途 |
| --- | --- |
| `owner` | 主鍵 `user_id` 唯一識別本人。Discord ID 以文字儲存，避免超出 SQLite 有號整數範圍。 |
| `space` | 第一版只允許主鍵 `id = 1`。外鍵 `owner_id` 指向 `owner.user_id`，`guild_id` 指定伺服器。 |
| `record` | 原文、作者、頻道、來源訊息 ID、UTC 時間、類型與分類。空間與來源訊息 ID 的組合唯一。 |
| `attachment` | 以 record_id 連到原文，保存順序、原名、格式、大小、狀態與 SHA-256。 |
| `record_tag` | 每列將一個已採用的標籤連到一筆記錄。 |

**升級與復原**　先停止舊 Bot。空庫直接建立 v6，既有 v1 至 v5 先在資料目錄建立並檢核 `before-v6-*.sqlite3` 快照，再以交易升級。失敗會回滾，可排除問題後重試。若需復原，停機並保留現況，複製快照至新的隔離目錄，命名為 `dcbot.sqlite3`，以 SQLTools 檢查版本和歸屬。快照不含附件檔案或升級後的記錄，請另存附件並避免覆蓋現有資料庫。

### 驗證原文與附件

連線後在私人測試頻道 `#生活` 傳送「輪胎測試」與兩個小檔案，再到 `#查詢` 輸入相同文字。只有第一則會建檔。用 SQLTools 在 `data/dcbot.sqlite3` 執行下列查詢，預期新增一筆生活記錄，files 和 saved 都是 2。

```sql
SELECT r.id, r.category, COUNT(a.id) AS files,
       COUNT(CASE WHEN a.status = 'saved' THEN 1 END) AS saved
FROM record AS r LEFT JOIN attachment AS a ON a.record_id = r.id
GROUP BY r.id ORDER BY r.id DESC LIMIT 10;
```

[Records.get()](dcbot/records.py) 以本人查詢頻道來源和記錄編號取回原文及附件清單，`read_file()` 再依從 1 開始的序號取回並檢核檔案。Discord 可查閱原文與檔名，附件內容仍需從 Python 服務取回。檔案存於 `data_dir/attachments/<附件資料表主鍵>`。若下載失敗，終端機列出失敗序號。同一來源事件再次送達時只補存未完成的附件。重啟不會主動向 Discord 補抓，重新發一則訊息會產生新的來源 ID。

### 在 Discord 查詢與整理

請授予 Bot 在私人記錄與查詢頻道「傳送訊息」權限。回覆前檢查頻道覆寫規則，要求 @everyone 不可查看、本人明確可查看，且沒有額外角色或其他成員獲准查看。伺服器擁有者與管理員仍可查看，請使用自己的私人伺服器。

在生活頻道輸入「輪胎 C++」後，Bot 會提示編號、分類、建議標籤與相關筆數。略過建議仍能查詢。以下假設編號為 12，操作均在查詢頻道輸入。

| 輸入 | 功能 |
| --- | --- |
| `C++` 或 `輪胎` | 字面搜尋原文、檔名、標籤與分類，英文忽略大小寫。每頁 5 筆。 |
| `第2頁 輪胎` | 查看下一頁。若關鍵字與指令相同，用 `搜尋 原文 12` 搜尋字面內容。 |
| `原文 12` | 查看來源、原文、分類、標籤和檔名。 |
| `標籤 12 保養 汽車` | 用空格分隔，整組取代已採用標籤，原文保持不變。 |
| `分類 12 生活` | 改用工作、生活、學習、想法、收藏之一。 |
| `相關 12` 或 `相關 12 2` | 依共同標籤、中文相鄰字對與英文詞比對，排除自身，每筆只計一次。 |

查詢與整理指令不新增記錄。中文斷詞採簡易規則，可能出現不相關的建議。

## 待辦與提醒

請先確認 Bot 可在私人 `#待辦` 和 `#提醒` 查看及傳送訊息。啟動 `--connect` 後每 30 秒檢查一次到期事項，會實際發送通知。請只執行一個 Bot。離線測試不發送通知。

在 `#待辦` 傳送「整理課綱」，Bot 會先建檔再詢問提醒時間。以下假設待辦編號為 2。時間依設定時區計算，預設為台北時間。請選一種排程方式。

| 輸入 | 效果 |
| --- | --- |
| `3` | 三天後上午 8 點提醒。有多筆未排程時，請用 Discord 回覆對應的問句。 |
| `排程 2 3` | 明確指定待辦編號與天數。 |
| `排程 2 2027-05-01 10:30` | 指定未來日期與時間，請依實際日期調整。 |
| `排程 2 每週 7` | 七天後首次提醒，之後每週一次。 |
| `排程 2 每月 2027-01-31 09:00` | 每月同日提醒，短月取月底，之後回到原基準日。 |
| `清單`、`完成記錄` | 分別查看待處理項目與已結束期次。 |

在 `#提醒` 按 OK 結束本次，或用 Discord 回覆通知並輸入進度，保存進度並結束本次。明天、下週從操作日加 1、7 天，自訂接受天數或未來日期時間。未處理會在次日預設時間重送，舊按鈕失效。多期同時到期會合併通知，OK 一次結束該通知涵蓋的期次。延後不改變原週期。

[todos.py](dcbot/todos.py) 使用 `todo` 保存排程、`occurrence` 保存各期及進度、`delivery` 和 `delivery_item` 保存通知與涵蓋期次、`todo_event` 排除重送輸入。時間存為 UTC Unix 秒。重新啟動會補送已到期項目。權限拒絕後五分鐘再試，若派送結果不明或派送中斷，該項暫停，請用 SQLTools 核對以下紀錄與 Discord 實際通知。尚無自動解除或管理介面。

```sql
SELECT id, task, state, error, datetime(claimed, 'unixepoch') AS utc
FROM delivery WHERE state IN ('failed', 'unknown', 'sending')
ORDER BY id DESC;
```

## 編輯與確認刪除

請授予 Bot 在私人 `#管理` 頻道查看與傳送訊息的權限。Bot 在線時，編輯 Discord 原訊息會更新同一筆記錄的文字與 `edited_utc`，保留原始建立時間、分類、標籤、附件及排程。附件增刪不會隨文字編輯同步。離線期間錯過的事件不會自動補抓。

刪除 Discord 原訊息後，地端記錄由 `active` 變為 `pending`。未回覆或重新啟動時仍可查閱，既有提醒也會繼續。若沒有收到提示，請在 `#管理` 輸入 `待確認`。先在 `#查詢` 用 `原文 12` 核對內容，以下的 12 是記錄編號，與待辦編號分開。

| 管理頻道指令 | 效果 |
| --- | --- |
| `待確認` | 列出待確認記錄的編號、來源頻道、時間及類型。 |
| `保留 12` | 取消刪除，狀態改為 `kept`。重複事件不再詢問。 |
| `確認刪除 12` | 永久刪除待確認記錄、標籤關聯、附件與關聯待辦的排程、進度及通知紀錄。 |
| `重試清理` | 重試移除已確認刪除但先前未能清理的附件。 |

[changes.py](dcbot/changes.py) 先以交易移除資料列，再清理檔案。失敗的檔案編號保留於 `file_cleanup`，下次連線也會重試。為防止事件重送造成資料重建，`deleted_source` 會保留來源訊息 ID。歷史快照和 Discord 已發送的通知可能仍含舊內容。

**練習方式**　在生活頻道傳送「輪胎140000」，改成「輪胎141000」，以新舊數字分別查詢，核對記錄編號不變。刪除該 Discord 訊息，先用管理指令保留。另建一筆合成資料測試確認刪除，確認搜尋結果已移除。

## 備份、隔離還原與管理

已連線時每分鐘檢查一次，預設台北時間凌晨 3 點建立每日備份。若錯過排程，重新連線後補做最近一次並記錄中間缺口。第一次啟用在排定時間前會等到當天指定時刻。自動備份失敗後，排除原因再手動重試。舊批次不自動刪除，請定期核對可用空間，正式備份建議使用另一個儲存裝置。

每個成功批次位於 `backup_dir` 下，以時間與隨機識別碼命名。內含 SQLite v6 快照、該快照引用的附件及 `manifest.json`。備份前後會檢查資料庫、外鍵、附件大小和 SHA-256。尚未存妥的附件也會使整批失敗。資料夾以 `.building-` 開頭代表暫存，請勿用於還原。備份含私人原文，請限制目錄權限。設定、Token、日誌與維運歷史不隨批次複製。

### 私人管理頻道

| 指令 | 用途 |
| --- | --- |
| `狀態` | 最近提醒掃描時間、待核對通知、未存妥附件、最近備份與最近成功批次 |
| `備份` | 立即建立一批，不影響每日排程 |
| `事件` | 列出最近 10 筆維運事件 |
| `事件 2` | 查看指定事件的模組、結果與原因 |

自動備份失敗會嘗試通知私人管理頻道。若頻道無法使用，可查閱 `data_dir/errors.log`，每個檔案最多約 1 MiB，保留 3 份輪替檔。維運事件獨立存於 `data_dir/operations.sqlite3`。請先依記錄與附件編號核對原檔，或排除磁碟空間、路徑和權限問題，再重試。若強制關機留下「執行中」，請先核對批次並手動重做。

### 離線備份與還原演練

先用 Ctrl+C 停止 Bot，暫停其他常駐服務或自動重啟工作。以下兩個指令不登入 Discord、不派送通知。請先完成 `--init-db`，並在專案根目錄執行。

```powershell
python -X utf8 -m dcbot --backup
```

從成功訊息取得批次名稱。以下以預設備份根目錄為例，自訂 `backup_dir` 時請調整路徑。

```powershell
$batch = Read-Host "請輸入成功的批次名稱"
python -X utf8 -m dcbot --restore-test (Join-Path .\backups $batch)
```

還原只會建立全新的 `restore-tests/<隨機識別碼>/`。程式比對本人、伺服器、資料庫及所有附件，再列出各表筆數。使用 SQLTools 開啟輸出的副本，抽查原文、討論順序、分類、標籤、附件、完成時間與延後時間。演練期間勿對副本執行 `--connect`。若驗證失敗，保留原資料，依錯誤核對批次或嘗試較早的完整備份。

**正式復原前**，請保持 Bot 停止，先另存現況，保留原設定及資料目錄。舊批次可能帶回已刪資料或已處理的提醒。確認還原時間、刪除差異與待發通知後，才將已驗證副本的資料庫及附件一起複製到全新私人目錄，調整 `data_dir`，先執行 `--init-db`。確認可恢復發送時才使用 `--connect`。需要回復時，停機並將 `data_dir` 指回原目錄。

## Discord 接入（選用）

不帶參數執行仍會離線結束。只有加上 `--connect` 才會登入 Discord，持續等待事件，按 Ctrl+C 結束。

[discord_adapter.py](dcbot/discord_adapter.py) 使用 `discord.Client` 接收事件。Intents 決定要訂閱的事件和資料。程式訂閱伺服器、伺服器訊息與訊息內容，未訂閱私訊或成員清單。

- `async def` 定義非同步函式。`await client.start(...)` 等待連線工作結束，期間事件迴圈可執行其他工作。
- `on_ready()` 在連線就緒時印出本機提示，重新連線後可能再次觸發。
- `on_message()` 忽略 Bot、Webhook、私訊和設定範圍外的訊息。僅一般記錄與討論頻道保存本人原文與附件，終端機不印原文。

### 私人測試伺服器操作

1. 在 [Discord Developer Portal](https://discord.com/developers/applications) 建立或選取測試用應用程式。在 Bot 頁面的 Privileged Gateway Intents 啟用 Message Content Intent。
2. 在 Installation 啟用 Guild Install。私人 Bot 的 Install Link 選 None，再到 OAuth2 URL Generator 勾選 `bot`、View Channels、Send Messages 和 Read Message History。若要自動建立頻道，一併勾選 Manage Channels。使用應用程式擁有者帳號開啟產生的連結，將 Bot 加入私人測試伺服器。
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

更新程式後請重啟 Bot。看到「Discord 已連線」後，用本人帳號在私人測試伺服器的 `#生活` 與 `#查詢` 分別輸入「輪胎」。終端機應依序顯示以下訊息。

```text
已收到本人訊息：#生活 → 一般記錄
記錄 #1 已存妥。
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

記錄編號依實際資料而定。可在未設定的頻道傳送測試訊息，確認終端機保持安靜。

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

T00 是專案準備階段。為了逐步練習，將 T01 拆成六個小階段。勾選代表已完成程式與離線測試。

| 完成 | 階段 | 實作內容 | 學習重點 |
| :---: | --- | --- | --- |
| ✓ | T00 | 專案初始化 | Git、README、.gitignore |
| ✓ | T01-1 | 建立 Python 開發環境 | 虛擬環境、pip、相依套件 |
| ✓ | T01-2 | 建立專案骨架 | 模組、目錄結構、程式進入點 |
| ✓ | T01-3 | 管理本機設定 | 環境變數、Token、設定驗證 |
| ✓ | T01-4 | 接入 Discord Bot | 事件、async、await |
| ✓ | T01-5 | 驗證本人身分與分流 11 個頻道 | 權限、訊息路由、離線測試 |
| ✓ | T01-6 | 初始化 SQLite | SQL、資料表、資料歸屬 |
| ✓ | T02-1 | 保存原文與討論訊息 | SQLite v2 遷移 |
| ✓ | T02-2 | 去重與依編號查閱 | 唯一鍵、歸屬驗證 |
| ✓ | T02-3 | 保存附件 | 暫存檔、順序與同名檔案 |
| ✓ | T02-4 | 重送補存與重啟驗證 | 失敗狀態、檢查值 |
| ✓ | T03 | 加入分類、標籤與搜尋 | 資料關聯、SQL 查詢 |
| ✓ | T04 | 建立待辦與週期提醒 | 排程、狀態管理、重啟補送 |
| ✓ | T05 | 同步編輯與確認刪除 | 事件同步、確認機制 |
| ✓ | T06 | 備份、隔離還原與管理 | 資料完整性、例外處理 |
| ✓ | T07 | 整合與離線驗收 | 乾淨安裝、端到端測試、實機清單 |

### 階段紀錄

- **T00** 建立 Git 儲存庫與 README，並用 `git check-ignore` 確認本機設定和私人資料會被排除，設定範例可納入版本控制。

- **T01-1** 建立 `.venv` 並固定套件版本，離線確認相依關係、Discord 套件匯入、台北時區與 SQLite 查詢正常。
- **T01-2** 建立套件與程式進入點，透過兩項離線測試確認無金鑰也能啟動，單純匯入模組時不會輸出訊息（R13、D03 啟動部分）。

- **T01-3** 加入設定範例與離線檢查，測試缺少憑證、頻道 ID 重複、時間與路徑錯誤，以及修正設定後重新讀取。

- **T01-4** 新增 `--connect`，以模擬事件驗證收訊、來源過濾與連線錯誤處理（H01、H05 接入部分）。
- **T01-5** 集中管理頻道用途，離線驗證 11 個頻道分流、拒絕未授權來源及改名後依 ID 辨識（H01 訊息入口部分）。
- **T01-6** 建立 SQLite v1 擁有者與私人空間，離線驗證重啟、外鍵、歸屬不符與交易回滾（H01、D03 初始化部分）。

- **T02** 離線驗證原文跨頻道查閱、來源去重、附件部分失敗及重啟取回（B01、C01–C03、F01 儲存層）。

- **T03** 以離線測試驗證標籤修改、關聯去重、字面搜尋、分頁和 v2 升級（D01、D02、H02）。

- **T04** 以模擬時鐘與假傳送器驗證排程配對、週期、催辦、進度、延後、重啟補送及發送失敗（E01–E08）。

- **T05** 離線驗證同筆編輯、待確認與保留、本人確認刪除、附件清理重試及停止關聯排程（H03、H04）。

- **T06** 以隔離資料驗證完整還原、附件缺漏、待辦狀態、寫入失敗、補做及私人管理通知（F02–F05、H05）。

- **T07** 新環境安裝及 58 項離線測試通過，包含收存、搜尋、延後、重啟、完成、備份與隔離還原。

## Windows 關閉與重啟

在 Bot 所在的 PowerShell 按 Ctrl+C，等到命令提示字元返回。若正在備份，請先等待批次完成。重啟前確認沒有其他執行個體，依上方「日後重新連線」重新輸入 Token 並啟動。查看管理頻道的 `狀態` 和 `事件`，核對補送與未確定的通知。離線演練時保持 Bot 停止，只使用 `--backup`、`--restore-test` 或離線測試指令。

## 本機資料

Token 由環境變數提供。專案根目錄的 `.env`、`config.toml`、`data/`、`attachments/`、`logs/` 與 `backups/` 已列入 Git 排除清單。設定範例只能使用假資料。

## 開發文件

可從[驗收紀錄](ACCEPTANCE.md)查找各案例的測試方法與實機步驟。原始需求、開發任務、架構提案與協作規範位於本機 `docs/`，依目前 Git 排除設定不隨儲存庫發布。
