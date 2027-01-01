"""私人待辦，資料庫以 UTC Unix 秒保存時刻。"""

from calendar import monthrange
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import sqlite3
import re

from .routing import Purpose, Router
from .storage import StorageError, open_database


class InvalidTime(ValueError):
  pass


class Todos:
  def __init__(self, settings, clock=None):
    self.path = settings.data_dir / "dcbot.sqlite3"
    self.router = Router(settings.owner_id, settings.guild_id, settings.channels)
    self.zone = settings.timezone
    self.hour = settings.reminder_time
    self.clock = clock or (lambda: datetime.now(self.zone))

  @contextmanager
  def session(self, source, purpose):
    route = self.router.resolve(source)
    if not route or route.purpose != purpose:
      raise StorageError("待辦來源未授權。")
    with closing(open_database(self.path)) as db, db:
      db.row_factory = sqlite3.Row
      db.execute("BEGIN IMMEDIATE")
      if not db.execute("SELECT 1 FROM space WHERE id=1 AND owner_id=? AND guild_id=?",
                        (str(source.user_id), str(source.guild_id))).fetchone():
        raise StorageError("私人空間歸屬不符。")
      yield db

  def local(self, stamp):
    return datetime.fromtimestamp(stamp, self.zone)

  def display(self, stamp):
    return self.local(stamp).strftime("%Y-%m-%d %H:%M")

  def parse(self, spec, now, periodic=True):
    cadence = "單次"
    if periodic and spec.startswith(("每週 ", "每月 ")):
      cadence, spec = spec.split(maxsplit=1)
    try:
      if re.fullmatch(r"[0-9]{1,5}", spec):
        when = datetime.combine(now.date() + timedelta(days=int(spec)), self.hour, self.zone)
      else:
        when = datetime.strptime(spec, "%Y-%m-%d %H:%M").replace(tzinfo=self.zone)
      if when <= now:
        raise ValueError
      return cadence, int(when.timestamp())
    except (ValueError, OverflowError):
      raise InvalidTime("請指定未來的天數或 YYYY-MM-DD HH:MM。") from None

  def advance(self, stamp, cadence, anchor):
    current = self.local(stamp)
    if cadence == "每週":
      return int((current + timedelta(days=7)).timestamp())
    year = current.year + (current.month == 12)
    month = current.month % 12 + 1
    day = min(self.local(anchor).day, monthrange(year, month)[1])
    return int(current.replace(year=year, month=month, day=day).timestamp())

  def command(self, source, message_id, text, reference=None):
    """回傳回覆文字及需要綁定問句的待辦編號。"""
    with self.session(source, Purpose.TODO) as db:
      if not db.execute("INSERT OR IGNORE INTO todo_event VALUES (?)", (str(message_id),)).rowcount:
        return "", None
      raw, text = text, text.strip()
      if text in ("清單", "完成記錄"):
        return self.listing(db, text == "完成記錄"), None
      match = re.fullmatch(r"排程\s+([0-9]{1,18})\s+(.+)", text)
      if reference or match or re.match(r"^(?:[0-9]+(?:$|[-/天日 ])|每週 |每月 |排程 )", text):
        pending = db.execute("""
          SELECT t.id, t.prompt, r.message_id FROM todo t JOIN record r ON r.id=t.record_id
          WHERE t.anchor IS NULL AND r.space_id=1 AND r.author_id=?
        """, (str(source.user_id),)).fetchall()
        if reference:
          pending = [p for p in pending if str(reference) in (p["prompt"], p["message_id"])]
        if match:
          pending = [p for p in pending if p["id"] == int(match[1])]
          text = match[2]
        if len(pending) != 1:
          return "請確認清單並指定待辦，例如「排程 2 3」。", None
        task = pending[0]["id"]
        try:
          cadence, due = self.parse(text, self.clock())
        except InvalidTime as error:
          return str(error), None
        db.execute("UPDATE todo SET cadence=?, anchor=?, next_period=? WHERE id=?",
                   (cadence, due, due, task))
        return f"待辦 #{task} {cadence}，首次提醒 {self.display(due)}。", None
      if not text:
        return "請輸入待辦內容。", None
      record = db.execute("""
        INSERT INTO record(space_id, author_id, channel_id, message_id, created_utc, kind, content)
        VALUES(1, ?, ?, ?, ?, 'TODO', ?)
      """, (str(source.user_id), str(source.channel_id), str(message_id),
            self.clock().astimezone(UTC).isoformat(), raw)).lastrowid
      task = db.execute("INSERT INTO todo(record_id) VALUES(?)", (record,)).lastrowid
      return f"待辦 #{task} 已建立。幾天後提醒？請回覆此訊息，或輸入「排程 {task} 3」。", task

  def bind(self, source, task, prompt):
    with self.session(source, Purpose.TODO) as db:
      db.execute("UPDATE todo SET prompt=? WHERE id=?", (str(prompt), task))

  def listing(self, db, history):
    rows = db.execute("""
      SELECT t.*, r.content, o.finished, o.progress, o.notify FROM todo t
      JOIN record r ON r.id=t.record_id
      LEFT JOIN occurrence o ON t.id=o.task
      WHERE r.space_id=1 AND r.author_id=? ORDER BY t.id, o.due
    """, (str(self.router.owner_id),))
    lines = {}
    pending = {}
    for row in rows:
      task = row["id"]
      title = f"#{task} {row['content'][:80]}"
      if history:
        if row["finished"]:
          lines[(task, row["finished"], len(lines))] = (
            f"{title} 已完成 {self.display(row['finished'])} {row['progress'] or ''}")
      elif not row["anchor"]:
        lines[task] = title + " 未排程"
      elif not row["finished"] and row["notify"]:
        pending[task] = min(pending.get(task, row["notify"]), row["notify"])
        lines[task] = title + " 待處理 " + self.display(pending[task])
      elif row["next_period"] and task not in lines:
        lines[task] = title + " " + self.display(row["next_period"])
    if not lines:
      return "目前沒有記錄。"
    text = "\n".join(lines.values())
    if not history:
      text += "\n到 #待辦 輸入 /list 可完成、修改、改期或刪除。也可直接編輯自己的原訊息。若已刪除原訊息，請到 #管理 → 待確認。"
    return text

  def claim(self, source):
    """展開已到期的期次，將同項待發通知合併為一次派送。"""
    now = int(self.clock().timestamp())
    with self.session(source, Purpose.REMINDER) as db:
      for task in db.execute("SELECT * FROM todo WHERE next_period<=?", (now,)).fetchall():
        due = task["next_period"]
        while due and due <= now:
          db.execute("INSERT INTO occurrence(task,due,notify) VALUES(?,?,?) ON CONFLICT(task,due) DO NOTHING",
                     (task["id"], due, due))
          due = (None if task["cadence"] == "單次" else
                 self.advance(due, task["cadence"], task["anchor"]))
        db.execute("UPDATE todo SET next_period=? WHERE id=?", (due, task["id"]))
      job = db.execute("""
        SELECT t.id, r.content FROM todo t JOIN record r ON t.record_id=r.id
        JOIN occurrence o ON t.id=o.task WHERE o.finished IS NULL AND o.notify<=?
        AND r.space_id=1 AND r.author_id=? AND NOT EXISTS (
          SELECT 1 FROM delivery d WHERE d.task=t.id AND d.state IN ('sending','unknown')
        ) ORDER BY o.notify LIMIT 1
      """, (now, str(source.user_id))).fetchone()
      if not job:
        return None
      ticket = db.execute("INSERT INTO delivery(task,claimed,state) VALUES(?,?,'sending')",
                          (job["id"], now)).lastrowid
      db.execute("""INSERT INTO delivery_item SELECT ?, id FROM occurrence
                    WHERE task=? AND finished IS NULL AND notify<=?""", (ticket, job["id"], now))
      return ticket, f"待辦 #{job['id']} 提醒\n{job['content'][:850]}"

  def settle(self, source, ticket, message=None, error=None):
    with self.session(source, Purpose.REMINDER) as db:
      job = db.execute("SELECT * FROM delivery WHERE id=? AND state='sending'", (ticket,)).fetchone()
      if not job:
        return
      state = "sent" if message else ("failed" if error == "forbidden" else "unknown")
      db.execute("UPDATE delivery SET state=?, message=?, error=? WHERE id=?",
                 (state, str(message) if message else None, error, ticket))
      if state == "unknown":
        return
      stamp = job["claimed"]
      delay = self.parse("1", self.local(stamp))[1] if message else stamp + 300
      db.execute("UPDATE occurrence SET notify=? WHERE task=? AND finished IS NULL AND notify<=?",
                 (delay, job["task"], stamp))
      if message:
        db.execute("UPDATE delivery SET state='expired' WHERE task=? AND id<>? AND state='sent'",
                   (job["task"], ticket))

  def act(self, source, message, action, progress=None):
    with self.session(source, Purpose.REMINDER) as db:
      job = db.execute("""
        SELECT * FROM delivery WHERE message=? AND state='sent' AND task NOT IN
          (SELECT task FROM delivery WHERE state IN ('sending','unknown'))
      """, (str(message),)).fetchone()
      if not job:
        return "此提醒已失效或已處理。"
      now = self.clock()
      if action == "OK":
        db.execute("""UPDATE occurrence SET finished=?, progress=? WHERE finished IS NULL
                      AND id IN (SELECT item FROM delivery_item WHERE ticket=?)""",
                   (int(now.timestamp()), progress, job["id"]))
        result = "本次已完成。"
      else:
        try:
          _, due = self.parse(action, now, False)
        except InvalidTime as error:
          return str(error)
        db.execute("""UPDATE occurrence SET notify=? WHERE finished IS NULL
                      AND id IN (SELECT item FROM delivery_item WHERE ticket=?)""",
                   (due, job["id"]))
        result = f"已延後至 {self.display(due)}。"
      db.execute("UPDATE delivery SET state='handled' WHERE id=?", (job["id"],))
      return result
