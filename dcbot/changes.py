"""同步 Discord 原文，透過私人管理頻道確認地端刪除。"""

from datetime import UTC, date
import re

from .routing import Purpose
from .channel_tracking import CHANNELS, matches
from . import life
from .storage import StorageError


class Changes:
  def __init__(self, records, timezone):
    self.records = records
    self.timezone = timezone

  def edit(self, source, message_id, content, edited, private=False):
    stamp = edited.astimezone(UTC).isoformat(timespec="microseconds")
    with self.records._session(source, write=True) as (db, route):
      if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION, Purpose.TODO):
        return False
      updated = db.execute("""
        UPDATE record SET content=?, edited_utc=?
        WHERE space_id=1 AND author_id=? AND channel_id=? AND message_id=?
          AND source_state='active' AND (edited_utc IS NULL OR edited_utc < ?)
        RETURNING id,created_utc
      """, (content, stamp, str(source.user_id), str(source.channel_id),
            str(message_id), stamp)).fetchone()
      return self._after_edit(db,route,updated,content,private)

  def _after_edit(self, db, route, updated, content, private):
    if updated:
      db.execute("UPDATE llm_response SET state='stale' WHERE record_id=? AND state='ready'",
                 (updated["id"],))
      if route.name in ("學習","想法") and content.lstrip().lower().startswith("!noai"):
        from .ai_admin import mark_skip
        mark_skip(db,updated["id"])
      db.execute("""UPDATE discussion SET closed_utc=CURRENT_TIMESTAMP WHERE id IN
        (SELECT discussion_id FROM discussion_message WHERE message_id LIKE ?)""",
        (f"ref:%:{updated['id']}",))
    if updated and route.purpose == Purpose.RECORD and route.name in CHANNELS and not matches(route.name, content):
      db.execute("DELETE FROM channel_item WHERE record_id=?", (updated["id"],))
    if updated and route.name == "生活" and (private or db.execute(
        "SELECT 1 FROM life_event WHERE record_id=?", (updated["id"],)).fetchone()):
      warning = life.revise(db, updated["id"], content, updated["created_utc"], self.timezone)
      if warning:
        return f"原文 #{updated['id']} 已更新。{warning}"
    return bool(updated)

  def from_list(self, source, item, action, value, now):
    """清單操作直接核對原記錄，不模擬 Discord 刪除事件。"""
    with self.records._session(source, write=True) as (db, route):
      row = db.execute("""SELECT * FROM record WHERE id=? AND space_id=1 AND author_id=?
        AND source_state!='pending'""", (item["id"],str(source.user_id))).fetchone()
      if not row or any(row[k]!=item[k] for k in
                        ("channel_id","message_id","edited_utc","source_state","content")):
        return "記錄已變更或不存在，請用 /list 或 /search 重開。"
      if route.purpose != Purpose.SEARCH and str(source.channel_id)!=row["channel_id"]:
        return "無法操作此記錄。"
      origin = self.records.router.by_id.get(int(row["channel_id"]))
      if not origin or origin.purpose not in (Purpose.RECORD,Purpose.DISCUSSION,Purpose.TODO):
        return "無法操作此來源。"
      number = row["id"]
      if action == "delete":
        return self._delete(db,number,row["message_id"])
      if action != "edit" or not value.strip() or len(value)>4000:
        return "請輸入 1 至 4000 字。"
      stamp = now.astimezone(UTC).isoformat(timespec="microseconds")
      db.execute("UPDATE record SET content=?, edited_utc=? WHERE id=?", (value,stamp,number))
      result = self._after_edit(db,origin,row,value,True)
      return result if isinstance(result,str) else f"已修改本機記錄 #{number}。"

  def missing(self, source, message_ids):
    # 刪除事件沒有作者，僅接受資料庫中已驗證過歸屬的原訊息。
    pending = []
    with self.records._session(source, write=True) as (db, route):
      if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION, Purpose.TODO):
        return pending
      for message_id in message_ids:
        row = db.execute("""
          UPDATE record SET source_state='pending'
          WHERE space_id=1 AND author_id=? AND channel_id=? AND message_id=?
            AND source_state='active' RETURNING id
        """, (str(source.user_id), str(source.channel_id), str(message_id))).fetchone()
        if row:
          pending.append(row["id"])
    return pending

  def cleanup(self, source):
    remaining = 0
    with self.records._session(source, write=True) as (db, route):
      if route.purpose != Purpose.ADMIN:
        raise StorageError("請從管理頻道操作。")
      for item in db.execute("SELECT attachment_id FROM file_cleanup").fetchall():
        key = item["attachment_id"]
        try:
          folder = self.records.root / "attachments"
          if folder.resolve() != self.records.root.resolve() / "attachments":
            raise OSError
          (folder / str(key)).unlink(missing_ok=True)
        except OSError:
          remaining += 1
          continue
        db.execute("DELETE FROM file_cleanup WHERE attachment_id=?", (key,))
    return remaining

  def manage(self, source, text):
    with self.records._session(source, write=True) as (db, route):
      if route.purpose != Purpose.ADMIN:
        raise StorageError("請從管理頻道操作。")
      owner = str(source.user_id)
      if text == "待確認":
        rows = db.execute("""
          SELECT id, channel_id, created_utc, kind FROM record
          WHERE space_id=1 AND author_id=? AND source_state='pending' ORDER BY id
        """, (owner,))
        return "\n".join(f"#{r['id']} <#{r['channel_id']}> {r['created_utc']} {r['kind']}"
                         for r in rows) or "沒有待確認記錄。"
      match = re.fullmatch(r"(保留|確認刪除) +([1-9][0-9]{0,17})", text)
      if not match:
        return "可用指令：待確認、保留 編號、確認刪除 編號、重試清理。"
      action, number = match.groups()
      row = db.execute("""
        SELECT message_id FROM record WHERE id=? AND space_id=1 AND author_id=?
          AND source_state='pending'
      """, (number, owner)).fetchone()
      if not row:
        return "此編號沒有待確認的刪除要求。"
      if action == "保留":
        db.execute("UPDATE record SET source_state='kept' WHERE id=?", (number,))
        return f"已保留記錄 #{number}。"
      return self._delete(db,number,row["message_id"])

  def _delete(self, db, number, message_id):
    event = db.execute("SELECT subject,day FROM life_event WHERE record_id=?", (number,)).fetchone()
    self._remove(db, number, message_id)
    answer = f"已刪除地端記錄 #{number} 與關聯排程。"
    if event:
      subject = event["subject"]
      skipped = life.recalculate(db, subject, life.definitions(db).get(subject, {}), self.timezone,
                                 (date.fromisoformat(event["day"]), int(number)))
      if skipped:
        answer += "以下記錄已保留原文，請補報總里程：" + "、".join(map(str, skipped))
    return answer

  @staticmethod
  def _remove(db, number, message_id):
    db.execute("DELETE FROM todo_event WHERE message LIKE ?", (f"tag:{number}:%",))
    db.execute("""DELETE FROM discussion WHERE id IN
      (SELECT discussion_id FROM discussion_message WHERE message_id LIKE ?)""",(f"ref:%:{number}",))
    task = db.execute("SELECT id FROM todo WHERE record_id=?", (number,)).fetchone()
    if task:
      args = (task["id"],)
      db.execute("DELETE FROM delivery_item WHERE ticket IN (SELECT id FROM delivery WHERE task=?)", args)
      db.execute("DELETE FROM delivery WHERE task=?", args)
      db.execute("DELETE FROM occurrence WHERE task=?", args)
      db.execute("DELETE FROM todo WHERE id=?", args)
    db.execute("INSERT INTO file_cleanup SELECT id FROM attachment WHERE record_id=?", (number,))
    db.execute("DELETE FROM attachment WHERE record_id=?", (number,))
    db.execute("INSERT INTO deleted_source VALUES (?)", (message_id,))
    db.execute("DELETE FROM record WHERE id=?", (number,))
