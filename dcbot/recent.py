"""私人頻道清單及待辦操作。"""
from datetime import UTC

from .changes import Changes
from .discussion import title
from .routing import Purpose
from .todos import InvalidTime

PAGE_SIZE = 10


def active(db, source, offset=0, record=None, oldest=False):
  direction = 'ASC' if oldest else 'DESC'
  rows = db.execute(f"""
    SELECT t.id,t.record_id,t.cadence,t.anchor,t.next_period,r.content,r.edited_utc,
      r.source_state,min(o.due) AS due,min(o.notify) AS notify,count(o.id) AS pending
    FROM todo t JOIN record r ON r.id=t.record_id
    LEFT JOIN occurrence o ON o.task=t.id AND o.finished IS NULL
    WHERE r.space_id=1 AND r.author_id=? AND r.channel_id=? AND r.kind='TODO'
      AND r.source_state!='pending' AND (? IS NULL OR r.id=?)
      AND (t.anchor IS NULL OR t.next_period IS NOT NULL OR o.id IS NOT NULL)
    GROUP BY t.id ORDER BY julianday(r.created_utc) {direction},r.id {direction} LIMIT 11 OFFSET ?
  """, (str(source.user_id), str(source.channel_id), record, record, offset))
  return [dict(row) for row in rows]


def update(todos, source, item, action, value=""):
  """核對清單快照，避免重送按鈕完成下一期。"""
  with todos.session(source, Purpose.TODO) as db:
    number, task = item["record_id"], item["id"]
    current = active(db,source,record=number)
    if not current or any(item[k]!=v for k,v in current[0].items()):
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


def rule_item(row):
  from .rule_admin import describe, decode_rule
  status = "啟用" if row["enabled"] else "暫停"
  text = f"{row['subject']}／{row['name']}｜{status}｜{describe(decode_rule(row['definition']))}"
  return dict(row, target="規則", content=text)


def record_item(db, row, source, records):
  from dataclasses import replace
  if row["kind"] == "TODO":
    origin = replace(source,channel_id=int(row["channel_id"]))
    if records.router.resolve(origin) and records.router.resolve(origin).purpose == Purpose.TODO:
      tasks = active(db,origin,record=row["id"])
      if tasks:
        return dict(tasks[0],target="待辦",channel_id=row["channel_id"])
  tagged = bool(row["tags"]) if "tags" in row.keys() else bool(db.execute(
    "SELECT 1 FROM record_tag WHERE record_id=? LIMIT 1",(row["id"],)).fetchone())
  return dict(row,target="記錄",tagged=tagged)


def reminder_items(db, records, source, offset, direction):
  rows = db.execute(f"""
    SELECT * FROM (
      SELECT message, 'record' AS category, t.record_id AS ref FROM delivery d
        JOIN todo t ON t.id=d.task
      UNION ALL SELECT message,'rule',rule_id FROM life_notice
      UNION ALL SELECT message,'record',record_id FROM channel_item
      UNION ALL SELECT message_id,'card',card_id FROM study_review
    ) x WHERE message IS NOT NULL AND (category='rule' OR EXISTS (
      SELECT 1 FROM record r WHERE r.author_id=? AND r.source_state!='pending'
      AND r.id=CASE WHEN x.category='record' THEN x.ref ELSE
        (SELECT a.record_id FROM study_card c JOIN llm_response a ON a.id=c.response_id WHERE c.id=x.ref) END))
    ORDER BY CAST(message AS INTEGER) {direction} LIMIT 11 OFFSET ?
  """, (str(source.user_id),offset))
  result = []
  for message, category, ref in rows:
    if category=="rule":
      item = rule_item(db.execute("SELECT * FROM life_rule WHERE id=?", (ref,)).fetchone())
    elif category=="card":
      card = db.execute("SELECT * FROM study_card WHERE id=?", (ref,)).fetchone()
      item = dict(card,target="學習卡",content=card["question"])
    else:
      row = db.execute("SELECT * FROM record WHERE id=?", (ref,)).fetchone()
      item = record_item(db,row,source,records)
    result.append(dict(item,message=message))
  return result


def fetch(records, source, page, record=None, oldest=False, status=''):
  direction = 'ASC' if oldest else 'DESC'
  with records._session(source) as (db, route):
    offset = (page-1)*PAGE_SIZE
    if route.purpose == Purpose.ADMIN:
      return [rule_item(r) for r in db.execute(
        f"SELECT * FROM life_rule WHERE (?='' OR enabled=?) ORDER BY id {direction} LIMIT 11 OFFSET ?",
        (status,status=="啟用",offset))]
    if route.purpose == Purpose.TODO:
      if status=="已完成":
        return [dict(r,target="已完成") for r in db.execute(f"""
          SELECT r.id,r.content,max(o.finished) AS finished FROM todo t JOIN record r ON t.record_id=r.id
          JOIN occurrence o ON o.task=t.id WHERE o.finished IS NOT NULL AND r.space_id=1
          AND r.author_id=? AND r.channel_id=? AND r.source_state!='pending'
          GROUP BY r.id ORDER BY finished {direction},r.id {direction} LIMIT 11 OFFSET ?
        """,(str(source.user_id),str(source.channel_id),offset))]
      return [dict(r,target="待辦") for r in active(db,source,offset,oldest=oldest)]
    if route.purpose == Purpose.REMINDER:
      return reminder_items(db,records,source,offset,direction)
    rows = db.execute(f"""
      SELECT * FROM (
        SELECT r.id,r.channel_id,r.message_id,r.created_utc,r.source_state,r.kind,
          r.edited_utc,r.content,(SELECT filename FROM attachment WHERE record_id=r.id
          ORDER BY position LIMIT 1) AS filename,NULL AS thread,NULL AS discussion_id,NULL AS summary,NULL AS ordinal,NULL AS answer
        FROM record r WHERE r.space_id=1 AND r.author_id=? AND r.source_state!='pending'
          AND (? OR r.channel_id=?) AND (? IS NULL OR r.id=?)
        UNION ALL
        SELECT r.id,r.channel_id,r.message_id,d.created_utc,r.source_state,r.kind,
          r.edited_utc,r.content,NULL,d.thread_id,d.id,d.summary,row_number() OVER (PARTITION BY r.id ORDER BY d.id),a.answer FROM discussion d
          JOIN llm_response a ON a.id=d.response_id JOIN record r ON r.id=a.record_id
          WHERE ? AND r.space_id=1 AND r.author_id=? AND r.source_state!='pending'
      ) ORDER BY julianday(created_utc) {direction},id {direction},discussion_id {direction} LIMIT 11 OFFSET ?
    """, (str(source.user_id),route.purpose==Purpose.SEARCH,str(source.channel_id),record,record,
          route.purpose==Purpose.DISCUSSION,str(source.user_id),offset))
    return [dict(r,target="討論",title=title(r["id"],r["content"],r["ordinal"],r["answer"]))
            if r["thread"] else record_item(db,r,source,records) for r in rows]


def auxiliary(client, source, item, action, value):
  """處理規則、討論摘要與學習卡，永不將其編號當作原文編號。"""
  target = item["target"]
  stale = "資料已變更或不存在，請用 /list 或 /search 重開。"
  with client.records._session(source,write=True) as (db, route):
    if target=="規則" and route.purpose in (Purpose.ADMIN,Purpose.REMINDER):
      current = db.execute("SELECT * FROM life_rule WHERE id=?", (item["id"],)).fetchone()
      if not current or any(current[k]!=item[k] for k in current.keys()):
        return stale
      from .rule_admin import RuleAdmin
      admin = RuleAdmin(client.rule_admin.path,client.admin_source)
      commands = {"delete":"刪除規則","edit":"修改規則","test":"測試規則",
                  "toggle":"暫停規則" if current["enabled"] else "啟用規則"}
      words = [commands[action],str(item["id"])]
      if action=="edit":
        words.append(value.strip())
      now = client.health.clock()
      try:
        result = admin.run(db,words,now)
        if admin.pending:
          return admin.confirm(db,admin.pending[0],now)
        return result
      except ValueError as error:
        return str(error)
    if target=="討論" and route.purpose==Purpose.DISCUSSION:
      key = item["discussion_id"]
      current = db.execute("""SELECT d.summary FROM discussion d JOIN llm_response a ON d.response_id=a.id
        JOIN record r ON r.id=a.record_id WHERE d.id=? AND r.author_id=? AND r.source_state!='pending'
        AND d.thread_id=?""",(key,str(source.user_id),item["thread"])).fetchone()
      if not current or current[0]!=item["summary"]:
        return stale
      if action=="delete":
        db.execute("DELETE FROM discussion WHERE id=?", (key,))
        return "已刪除本機討論及對話，保留來源記錄與 Discord 討論串。"
      if action=="edit" and value.strip():
        db.execute("UPDATE discussion SET summary=? WHERE id=?", (value.strip(),key))
        return "已修改討論摘要。"
    if target=="學習卡" and route.purpose==Purpose.REMINDER:
      key = item["id"]
      card = db.execute("""SELECT c.* FROM study_card c JOIN llm_response a ON a.id=c.response_id
        JOIN record r ON r.id=a.record_id WHERE c.id=? AND r.author_id=? AND r.source_state!='pending'""",
        (key,str(source.user_id))).fetchone()
      if not card or any(card[k]!=item[k] for k in card.keys()):
        return stale
      if action=="delete":
        db.execute("DELETE FROM study_card WHERE id=?", (key,))
        return "已刪除學習卡及複習歷史，原文保留。"
      if action=="edit" and all(x.strip() for x in value):
        db.execute("UPDATE study_card SET question=?,answer=? WHERE id=?", (*value,key))
        return "已修改學習卡。"
    return "無法套用操作，請核對內容及頻道。"
