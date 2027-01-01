# dcbot 驗收紀錄

## v1.2 T17–T24 指令探索與操作引導

2026-12-27，SQLite v9，未新增相依。11 項專項及 116 項完整離線測試皆通過，完整數已包含專項測試。`pip check` 無衝突。測試使用合成記錄、隔離目錄及模擬互動，未註冊正式指令、置頂或發布訊息。

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p test_navigation.py -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

| 案例 | [離線驗證](tests/test_navigation.py) |
| --- | --- |
| U01、U02 | 指令別名、主題、未知詞、11 個頻道、返回主選單、附件及不誤建待辦。 |
| U03 | 取消後拒絕舊確認、保留、多筆翻頁、重啟後回到待確認。 |
| U04 | 面板常駐識別碼、重啟掛載、重用置頂、權限不足時的替代入口。 |
| U05、U08 | 健身規則建立、事件快捷鍵、來源原文、刪除前核對、永久刪除後的狀態、不同身分及頻道拒絕。編輯重算另由 T16 L12 回歸涵蓋。 |
| U06 | 六個伺服器指令、私密回覆、查詢無寫入、註冊失敗仍能使用文字 help。 |
| U07 | 明確操作問句及一般筆記的分流。 |

### 私人測試伺服器清單（尚未實測）

- [ ] 在 #管理 輸入 `操作面板` 兩次，核對只置頂一份。重啟後直接用原面板開啟週報。
- [ ] 在 #生活 輸入 `help 刪除`，檢查管理與查詢連結。確認 #待辦 的 `help` 不新增待辦。
- [ ] 以一筆可丟棄的健身測試記錄核對快捷鍵。編輯原訊息後檢查進度。刪除該測試訊息後用 #管理 的待確認選單，先取消一次再核對編號並確認。另用一筆測試記錄驗證保留。
- [ ] 檢查 /help、/search、/rules、/report、/status、/list 的選項、頻道限制和私密回覆。不要對真實記錄測試刪除。

## v1.1 T16 離線整合驗收

2026-12-26，SQLite v9。L12 專項 6 項通過，完整離線測試 105 項通過（包含這 6 項及原有回歸案例）。`pip check` 無相依衝突。測試使用隔離目錄、合成資料及模擬 Discord。未操作正式資料庫或連線正式 Discord。

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -k L12 -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

| [T16 測試](tests/test_acceptance.py) | 核對結果 |
| --- | --- |
| L12_fitness_edit_keep_delete | 編輯後健身狀態和週報同步更新。刪除要求保留進度，確認刪除才移除事件。 |
| L12_recompute_mileage_and_cancel_snooze | 修正里程後重算增量。已不符合條件的延後通知不送，舊按鈕失效。失去基準的讀數保留原文供補報。 |
| L12_preserve_later_absolute_reading | 修正後超過後續儀表讀數的事件不計入進度，保留已確認的後續讀數。 |
| L12_channel_delete_cancels_pending | 確認刪除工作記錄後不再發出關聯提醒。 |
| L12_v9_restore_without_redelivery | 備份還原到新目錄後，保留生活規則、通知、報表排程及跨頻道追蹤。已送通知不重送，操作還原副本不影響來源。 |
| L12_permission_rejection | 非私人頻道、非本人、錯誤伺服器或錯誤管理入口不得操作。 |

### v1.1 私人測試伺服器清單（尚未實測）

使用獨立測試目錄與測試記錄。以下各項在離線驗收以外另行核對。

- [ ] 在 #管理 建立「驗收健身／舉啞鈴 每天」，確認預覽後等候 #提醒。重啟後核對同日未重送。
- [ ] 在 #生活 傳「驗收健身 舉啞鈴完成」，到 #查詢 輸入「驗收健身狀態」，並在 #管理 預覽週報。將同一訊息改成「今天休息」，核對兩處進度同步撤回，再改回完成。
- [ ] 刪除上述測試訊息，確認 #管理 待確認清單、來源編號與原文相符後，只對該測試記錄執行「確認刪除 編號」。核對進度與搜尋結果。
- [ ] 試用 #提醒 的完成、延後、查看紀錄、里程表單及跨頻道追蹤按鈕。確認 #管理 預覽不占用正式報表排程。
- [ ] 依 README 執行隔離還原演練並檢查通知狀態。不要讓正式 Bot 與還原副本同時連線。

## v1.0 第一版驗收紀錄

2026-12-26，Windows、Python 3.14.3、SQLite 結構 v5。新建虛擬環境後由 requirements.txt 安裝，pip check 無相依衝突。完整離線測試 58 項通過，涵蓋 SRS 第 6 節的 26 個案例。以下結果限於合成資料與模擬事件。

## 重跑驗收

從專案根目錄執行，不需要真實設定或 Token。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p test_acceptance.py -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
```

整合測試使用隔離資料夾、假時鐘和模擬 Discord 頻道。收存後重送相同事件，查閱跨頻道結果，設定待辦，重建用戶端後按明天及 OK，再備份還原。模擬十年後檢查附件、完成紀錄及待發狀態。此流程封鎖並檢查 socket 連線。程式未接入付費 AI，僅允許設定的本人與單一伺服器。

## 需求追溯

測試檔皆位於 [tests](tests/)。相同方法可核對多個驗收條件。

| 案例 | 測試檔 | 測試方法 | 離線結果 |
| --- | --- | --- | --- |
| A01 | test_acceptance.py | test_A01_B01_D03_E05_F01_H01_roundtrip | 通過，里程原文不觸發排程 |
| B01 | test_acceptance.py | test_A01_B01_D03_E05_F01_H01_roundtrip | 通過，未分類與生活記錄均可查回 |
| C01 | test_acceptance.py | test_C01_C02_C03_media | 通過，無文字圖片可依編號從儲存服務取回並查日期 |
| C02 | test_acceptance.py | test_C01_C02_C03_media | 通過，保留文字、檔名及順序 |
| C03 | test_records.py | test_C01_C02_C03_retry | 通過，部分失敗後只補存缺檔 |
| D01 | test_search.py | test_D01_edit_and_skip | 通過，改標籤保留原文 |
| D02 | test_search.py | test_D02_distinct_and_cross_channel | 通過，排除自身及重複計數 |
| D03 | test_acceptance.py | test_A01_B01_D03_E05_F01_H01_roundtrip | 通過，無 AI 金鑰或外部連線 |
| E01 | test_todos.py | test_E01_E02_E03_daily | 通過，三天後上午八點 |
| E02 | test_todos.py | test_E01_E02_E03_daily | 通過，每天一次且待辦唯一 |
| E03 | test_todos.py | test_E01_E02_E03_daily | 通過，完成後停止重送 |
| E04 | test_todos.py | test_E04_custom | 通過，自訂日期時間及恢復催辦 |
| E05 | test_todos.py | test_E05_duplicate_and_week | 通過，舊操作失效 |
| E06 | test_todos.py | test_E06_monthly_mileage | 通過，每月 15 日追蹤，保留進度 |
| E07 | test_todos.py | test_E07_binding_and_invalid | 通過，歧義或無效輸入不改期 |
| E08 | test_todos.py | test_E08_catch_up | 通過，跨期合併及重啟不重送 |
| F01 | test_acceptance.py | test_A01_B01_D03_E05_F01_H01_roundtrip | 通過，模擬十年後仍可取回 |
| F02 | test_backup.py | test_F02_restore | 通過，隔離復原後核對內容與檔案 |
| F03 | test_backup.py | test_F03_missing_and_corrupt | 通過，缺漏及損壞可定位 |
| F04 | test_backup.py | test_F04_restored_schedule | 通過，完成及延後狀態保留 |
| F05 | test_backup.py | test_F05_H05_failure_and_retry | 通過，寫入失敗保留前批 |
| H01 | test_routing.py、test_acceptance.py | test_H01_reject_untrusted_sources_on_every_route、test_A01_B01_D03_E05_F01_H01_roundtrip | 通過，11 個入口、重送及拒絕他人操作 |
| H02 | test_search.py | test_H02_literal_and_pages | 通過，特殊字元、零筆與分頁 |
| H03 | test_changes.py | test_H03_edit_and_stale_event | 通過，同筆更新並忽略過時事件 |
| H04 | test_changes.py | test_H04_ignore_restart_keep、test_H04_confirm_retry_and_replay | 通過，忽略、保留及確認刪除 |
| H05 | test_backup.py | test_H05_private_notification、test_F05_H05_failure_and_retry | 通過，私人通知及事件查詢不含原文或 Token |

## 私人伺服器實機清單

先前已由使用者確認 Gateway 連線成功。本次未取得可用於發送與刪除測試訊息的指定測試環境，未對正式頻道操作。以下項目仍待實測。請在獨立測試目錄使用新的資料與備份路徑，避免載入正式排程。

- [ ] 依 [README](README.md) 確認 11 個頻道 ID、私人覆寫與 Bot 權限。逐一發送合成訊息，確認未授權帳號與私訊不會取得資料或筆數。
- [ ] 在 inbox 上傳圖片、同名多檔與短影音。比對原檔與本機檔案大小及檢查值。Discord 查詢目前顯示原文與檔名，取回檔案內容需使用本機儲存服務。
- [ ] 跨頻道查詢、修改標籤、檢查相關筆數。編輯後確認搜尋同步，再用兩筆測試資料分別驗證保留及刪除。
- [ ] 安排幾分鐘後的提醒。收到通知後停止再重啟，按舊通知的明天按鈕，驗證再次點擊不會重複延後。另測自訂、下週、OK 及進度回覆。
- [ ] 停機跨過到期時間，再啟動兩次。確認只補送一次，並核對管理頻道的狀態與事件。
- [ ] 手動及排程備份各一次。停止 Bot 後演練隔離還原，核對資料與附件，確認沒有發出通知。

只記錄測試結果和失敗原因。不要將 Token、真實 ID、私人原文或還原副本提交至 Git。正式通知與常駐部署另行安排。

## v1.4 私人測試伺服器驗收（尚未執行）

僅用合成記錄。離線測試在 tests/test_navigation.py 的 U11–U25 及 tests/test_acceptance.py 的 K05。

- [ ] U11–U15　11 頻道逐一核對斜線選項、跨頻道定位、操作來源、僅本人可見及非本人拒絕。原文、🔗、標籤、修改、刪除可用，無相關及重新整理按鈕。測 11 筆跨頁、兩則訊息更新、逾時和重啟後重開。
- [ ] U16–U20　新增每日規則並取消一次。待辦改期檢查週期，AI 失敗後按重試並核對無重複版本，標籤合併後檢查計數。刪原訊息時先保留，再以另一筆驗證二次確認。
- [ ] U21–U24　交集篩選及清除、舊到新排序、已完成和暫停、置頂面板更新與收藏重啟、權限變動後拒絕。
- [ ] U25　檢查新私人串名稱及清單顯示、同源多串、舊串改名確認、保留自訂名稱及失敗重試。
- [ ] U26–U27　在 #想法、#學習 用未分析過的合成記錄測試 AI 編號及灰色「標籤」。選取首個建議後觀察清單變綠，移除最後一個後回灰，重按不重複生成。
- [ ] U28–U29　用同頁兩筆不同內容驗證點選編號與實際來源一致。已分析記錄直接選詞、重複探索及手動編輯。以測試服務模擬 length，再確認三段輸出上限與重啟後討論紀錄。
