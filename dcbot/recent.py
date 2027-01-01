"""私人頻道清單及待辦操作。"""
from datetime import UTC

from .changes import Changes
from .routing import Purpose
from .todos import InvalidTime


def active(db, source, offset=0, record=None):
  rows = db.execute("""
    SELECT t.id,t.record_id,t.cadence,t.anchor,t.next_period,r.content,r.edited_utc,
      r.source_state,min(o.due) AS due,min(o.notify) AS notify,count(o.id) AS pending
    FROM todo t JOIN record r ON r.id=t.record_id
    LEFT JOIN occurrence o ON o.task=t.id AND o.finished IS NULL
    WHERE r.space_id=1 AND r.author_id=? AND r.channel_id=? AND r.kind='TODO'
      AND r.source_state!='pending' AND (? IS NULL OR r.id=?)
      AND (t.anchor IS NULL OR t.next_period IS NOT NULL OR o.id IS NOT NULL)
    GROUP BY t.id ORDER BY julianday(r.created_utc) DESC,r.id DESC LIMIT 11 OFFSET ?
  """, (str(source.user_id), str(source.channel_id), record, record, offset))
  return [dict(row) for row in rows]


def update(todos, source, item, action, value=""):
  """核對清單快照，避免重送按鈕完成下一期。"""
  with todos.session(source, Purpose.TODO) as db:
    number, task = item["record_id"], item["id"]
    if active(db, source, record=number) != [item]:
      return "待辦已變更或已處理，請重新輸入「清單」。"
    if db.execute("SELECT 1 FROM delivery WHERE task=? AND state='sending'", (task,)).fetchone():
      return "提醒正在傳送，請稍後再試。"
    now = todos.clock()
    if action == "edit":
      if not value.strip() or len(value) > 4000:
        return "請輸入 1 至 4000 字。"
      db.execute("UPDATE record SET content=?,edited_utc=? WHERE id=?",
                 (value.strip(), now.astimezone(UTC).isoformat(timespec="microseconds"), number))
      return f"已修改本機待辦 #{task}，排程不變。"
    if action == "delete":
      message = db.execute("SELECT message_id FROM record WHERE id=?", (number,)).fetchone()[0]
      Changes._remove(db,number,message)
      return f"已刪除本機待辦 #{task}、排程與完成記錄。Discord 原訊息保留。"
    if action == "schedule":
      try:
        cadence, due = todos.parse(value.strip(), now)
      except InvalidTime as error:
        return str(error)
      if db.execute("SELECT 1 FROM occurrence WHERE task=? AND due=? AND finished IS NOT NULL",
                    (task,due)).fetchone():
        return "這個時段已有完成記錄，請改選其他時間。"
      db.execute("""DELETE FROM delivery_item WHERE item IN
        (SELECT id FROM occurrence WHERE task=? AND finished IS NULL)""", (task,))
      db.execute("DELETE FROM occurrence WHERE task=? AND finished IS NULL", (task,))
      db.execute("UPDATE todo SET cadence=?,anchor=?,next_period=? WHERE id=?",
                 (cadence,due,due,task))
      result = f"待辦 #{task} 已改為{cadence}，下次提醒 {todos.display(due)}。"
    elif action == "done":
      stamp = int(now.timestamp())
      if item["pending"]:
        db.execute("UPDATE occurrence SET finished=? WHERE task=? AND due=? AND finished IS NULL",
                   (stamp,task,item["due"]))
      else:
        due = item["next_period"] or stamp
        cadence = item["cadence"] or "單次"
        following = None if cadence=="單次" else todos.advance(due,cadence,item["anchor"])
        db.execute("INSERT INTO occurrence(task,due,notify,finished) VALUES(?,?,?,?)",
                   (task,due,due,stamp))
        db.execute("UPDATE todo SET cadence=?,anchor=coalesce(anchor,?),next_period=? WHERE id=?",
                   (cadence,due,following,task))
      result = f"待辦 #{task} 本次已完成。"
    else:
      return "無法操作此待辦。"
    db.execute("UPDATE delivery SET state='expired' WHERE task=? AND state IN ('sent','unknown')",
               (task,))
    return result


def fetch(records, source, page):
  with records._session(source) as (db, route):
    offset = (page-1)*10
    if route.purpose == Purpose.ADMIN:
      return []
    if route.purpose == Purpose.TODO:
      return active(db,source,offset)
    if route.purpose == Purpose.REMINDER:
      # Discord 訊息 ID 依建立時間遞增，僅列出可跳轉的通知。
      rows = db.execute("""
        SELECT * FROM (
          SELECT d.message AS message,'待辦｜'||r.content AS content FROM delivery d
            JOIN todo t ON t.id=d.task JOIN record r ON r.id=t.record_id
            WHERE r.author_id=? AND r.source_state!='pending'
          UNION ALL SELECT n.message,'生活｜'||l.subject||' '||l.name FROM life_notice n
            JOIN life_rule l ON l.id=n.rule_id
          UNION ALL SELECT c.message,'追蹤｜'||r.content FROM channel_item c
            JOIN record r ON r.id=c.record_id WHERE r.author_id=? AND r.source_state!='pending'
          UNION ALL SELECT v.message_id,'複習｜'||c.question FROM study_review v
            JOIN study_card c ON c.id=v.card_id JOIN llm_response a ON a.id=c.response_id
            JOIN record r ON r.id=a.record_id WHERE r.author_id=? AND r.source_state!='pending'
        ) WHERE message IS NOT NULL ORDER BY CAST(message AS INTEGER) DESC LIMIT 11 OFFSET ?
      """, (str(source.user_id),)*3 + (offset,))
    else:
      rows = db.execute("""
        SELECT * FROM (
          SELECT r.id,r.channel_id,r.message_id,r.created_utc,r.source_state,
            coalesce(nullif(trim(r.content),''),(SELECT filename FROM attachment
              WHERE record_id=r.id ORDER BY position LIMIT 1),'附件') AS content,NULL AS thread
          FROM record r WHERE r.space_id=1 AND r.author_id=? AND r.source_state!='pending'
            AND (? OR r.channel_id=?)
          UNION ALL
          SELECT r.id,r.channel_id,r.message_id,d.created_utc,r.source_state,
            '討論｜'||r.content,d.thread_id FROM discussion d
            JOIN llm_response a ON a.id=d.response_id JOIN record r ON r.id=a.record_id
            WHERE ? AND r.space_id=1 AND r.author_id=? AND r.source_state!='pending'
        ) ORDER BY julianday(created_utc) DESC,id DESC LIMIT 11 OFFSET ?
      """, (str(source.user_id),route.purpose==Purpose.SEARCH,str(source.channel_id),
            route.purpose==Purpose.DISCUSSION,str(source.user_id),offset))
    return [dict(row) for row in rows]
