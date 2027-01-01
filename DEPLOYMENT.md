# v1.5｜單機 Docker 部署

適用 x86-64 Linux、Docker Engine 及 Compose v2。保留原本的 [Windows 啟動方式](README.md)。正式環境只開一個 Bot。

## 架構與生命週期

```text
Windows 開發機  ── 原始碼壓縮檔 ──▶  NAS 上 docker build
                                      ↓
                               dcbot:1.5.0 映像檔
                                      ↓ docker compose up
Discord ◀── 主動連線 ── Bot 容器 ── 主動連線 ──▶ 地端 LLM
                          │
            private/ 唯讀    data/、backups/ 可寫
```

映像檔固定 Python、程式與字型。容器是映像檔的執行個體，可以替換。掛載目錄位於 NAS，重建容器後仍保留。Compose 描述如何執行，Container Station 可查看同一個 Docker 引擎上的容器。不要另建第二個 Application。

## 1．建置，先不登入 Discord

在 Windows 專案根目錄打包。以下範例假設 NAS 已建立專用目錄，請替換帳號、主機、路徑與 SSH 連接埠。

```powershell
.\.venv\Scripts\python.exe package_release.py
scp .\dcbot-1.5.0.tar.gz user@nas:/share/Container/dcbot/
```

若傳送出現 `subsystem request failed on channel 0`，先用 `Test-Path .\dcbot-1.5.0.tar.gz` 核對來源。新版 scp 預設使用 SFTP，遠端子系統不可用時可在 scp 後加大寫 `-O` 使用 SCP 傳輸。參考 [OpenSSH 手冊](https://man.openbsd.org/scp.1)。

登入 NAS 後執行。建置需要能連到映像檔、Debian 與 Python 套件來源。

```sh
cd /share/Container/dcbot
mkdir build
tar -xzf dcbot-1.5.0.tar.gz -C build
docker build -t dcbot:1.5.0 build
docker run --rm --network none dcbot:1.5.0 python -m dcbot.container --smoke
```

最後一行在斷網臨時容器內檢查 SDK、中文字型及暫存 SQLite。未通過時先修正建置，不要關閉舊服務。正式更新請用新標籤與新建置目錄，保留上一版映像檔。

## 2．配置權限與掛載

首次建立 private、data、backups 目錄。把 build/compose.yaml 複製到部署根目錄，之後保留本機版本。修改所有主機路徑和 user，採用有權限的非 root 數字 UID:GID。不要使用 777。SQLite 放 NAS 本機磁碟，避免掛載 SMB 資料庫。

| NAS 路徑 | 容器路徑 | 內容 |
| --- | --- | --- |
| private | /app/private，唯讀 | .env、config.toml、llmapi-ca.crt |
| data | /app/data，可寫 | dcbot.sqlite3、attachments、維運資料 |
| backups | /app/backups，可寫 | 含 manifest.json 的完整批次 |

只透過受保護的管道另行複製私人設定。config.toml 使用 `data_dir = "data"` 與 `backup_dir = "backups"`。映像檔內的符號連結將設定導向 private。不要將密鑰寫入 YAML。Compose 的 LLM_LOCAL_ADDRESS 預設空白，避免沿用開發機 IP。CA 檔名須符合掛載。Bot 不需要對外發布連接埠。

在部署根目錄執行。run 建立一次性容器，以下指令都不會連 Discord。

```sh
docker compose config -q
docker compose run --rm bot python -m dcbot --check-config
docker compose run --rm bot python -m dcbot --check-llm
docker compose run --rm bot python -m dcbot --test-llm
```

未使用 AI 可略過最後兩行。最後一行會送合成問題。若權限不足，核對部署帳號、NAS ACL 和目錄的讀寫權限。

## 3．切換資料與服務

1. 確認舊服務可正常備份。停用舊主機的自動啟動，按 Ctrl+C 等候退出。用舊主機的 `python -m dcbot --backup` 做最後一批備份。
2. 將整個批次目錄複製到 NAS 的 backups 下。務必保留批次名稱、manifest.json、資料庫與 attachments。常用偏好不在備份內，請於匯入後另行複製。勿複製運作中的 SQLite 檔。
3. 將下方 BATCH 換成批次目錄名稱。匯入只接受空 data，會驗證來源、附件與目的副本。全新安裝才可將第一行換成 `docker compose run --rm bot python -m dcbot --init-db`。

```sh
docker compose run --rm bot python -m dcbot.container --import-batch BATCH
docker compose run --rm bot python -m dcbot.container --preflight
docker compose up -d
docker compose ps
docker compose logs --tail 50 bot
```

preflight 檢查可寫目錄、SQLite v10 與歸屬。掛載錯誤或空庫時正式啟動會中止。啟動後核對 Discord 的 /status、舊記錄、附件與提醒。

## 4．維運與回退

- [restart: unless-stopped](https://docs.docker.com/engine/containers/start-containers-automatically/) 讓已運行的容器隨引擎復原。手動 stop 後須用 start 或 up 啟動。先確認 NAS 會啟動 Container Station。
- 健康檢查讀取 Discord 就緒且掃描迴圈執行中的心跳。逾 100 秒無更新會檢查失敗。unhealthy 不會自動重啟，先查 logs、權限與網路。日誌最多 3 檔，每檔 10 MB。
- 正常停止用 `docker compose stop`，預留 60 秒。重啟容器用 `docker compose restart bot`。改 YAML 或映像標籤後用 `docker compose up -d` 重建。
- 回退前先停止新服務並備份。相容的資料庫可切回舊映像。若已產生新記錄，先核對差異並隔離還原，避免直接啟動過期副本。不要用新舊程式同時寫入。
- 先驗證單一容器重啟與資料持久性。整台 NAS 重開機會中斷其他服務，另排維護時間核對自啟。參考 [Container Station 3](https://www.qnap.com/en/how-to/tutorial/article/how-to-use-container-station-3)。
