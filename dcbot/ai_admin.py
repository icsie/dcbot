"""本機 AI 設定及明確啟用。"""
from .environment import llm_ca, llm_key, setting
from .llm import DEFAULT_URL

from .ai_queue import CHANNELS
from .routing import Purpose


def manage(records, source, text):
  with records._session(source, write=True) as (db, route):
    if route.purpose != Purpose.ADMIN:
      return "請在私人 #管理 操作。"
    if text=="AI狀態":
      settings = dict(db.execute("SELECT channel,enabled FROM llm_setting"))
      states = dict(db.execute("SELECT state,count(*) FROM llm_response GROUP BY state"))
      last = db.execute("""SELECT error_code FROM llm_response WHERE state='failed'
        ORDER BY id DESC LIMIT 1""").fetchone()
      lines = [f"模型 {setting('LLM_MODEL','chat-default')}"]
      lines.append("金鑰來源｜" + llm_key(DEFAULT_URL)[1])
      ca, ca_source = llm_ca(DEFAULT_URL)
      lines.append(f"CA 來源｜{ca_source}｜{'檔案存在' if ca.is_file() else '找不到檔案'}")
      lines.extend(f"#{name} {'啟用' if settings[k] else '停用'}" for name,k in CHANNELS.items())
      lines.append(f"生成 {states.get('running',0)}｜等候 {states.get('queued',0)}｜最近錯誤 {last[0] if last else '無'}")
      lines.append("AI測試｜啟用AI 想法｜停用AI 學習｜help AI")
      return "\n".join(lines)
    cmd, _, name = text.partition(" ")
    name = name.strip().lstrip("#")
    key = CHANNELS.get(name)
    if not key or cmd not in ("啟用AI","確認啟用AI","停用AI"):
      return "請輸入「啟用AI 想法」或「停用AI 學習」。"
    if cmd=="啟用AI":
      return (f"**要啟用 #{name} 的 AI 分析嗎？**\n新訊息及編輯後的文字將送至地端模型。"
              "不讀取附件、連結內容或其他記錄。用 `!noai ` 可略過單筆。\n"
              f"請在 5 分鐘內按「確認啟用」或「取消」。也可輸入 `確認啟用AI {name}`。")
    enabled = cmd=="確認啟用AI"
    db.execute("UPDATE llm_setting SET enabled=? WHERE channel=?", (enabled,key))
    if not enabled:
      channel = next(i for i,r in records.router.by_id.items() if r.name==name.strip().lstrip("#"))
      db.execute("""UPDATE llm_response SET state='cancelled',finished_utc=CURRENT_TIMESTAMP
        WHERE state IN ('running','queued') AND record_id IN
        (SELECT id FROM record WHERE channel_id=?)""", (str(channel),))
    return f"#{name} AI 已{'啟用' if enabled else '停用'}。"


def edited(records, source, message):
  with records._session(source) as (db, route):
    if route.name in CHANNELS:
      row = db.execute("""SELECT id FROM record WHERE message_id=? AND author_id=?
        AND channel_id=? AND source_state='active'""",
        (str(message),str(source.user_id),str(source.channel_id))).fetchone()
      return row[0] if row else None


def mark_skip(db, number):
  db.execute("""INSERT INTO llm_response(record_id,version,model,state,error_code,finished_utc)
    SELECT ?,coalesce(max(version),0)+1,'','cancelled','optout',CURRENT_TIMESTAMP
    FROM llm_response WHERE record_id=? HAVING count(CASE WHEN error_code='optout' THEN 1 END)=0""",
    (number, number))
