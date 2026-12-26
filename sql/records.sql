-- 在 SQLTools 連線到 dcbot.sqlite3 後，確認版本為 4。
PRAGMA user_version;

-- 顯示最近 10 筆的編號與附件狀態，不輸出私人原文。
SELECT r.id, r.created_utc, r.kind, r.category,
       COUNT(a.id) AS files,
       COUNT(CASE WHEN a.status = 'saved' THEN 1 END) AS saved
FROM record AS r
LEFT JOIN attachment AS a ON a.record_id = r.id
GROUP BY r.id
ORDER BY r.id DESC
LIMIT 10;
