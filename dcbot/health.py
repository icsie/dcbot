"""獨立保存維運事件，避免還原個人記錄時回退備份歷史。"""

from contextlib import closing
from datetime import date, datetime, timedelta
import logging
from logging.handlers import RotatingFileHandler
import sqlite3

from .backup import BackupError, create_backup, readonly


class Health:
  def __init__(self, settings, clock=None):
    self.settings = settings
    self.clock = clock or (lambda: datetime.now(settings.timezone))
    self.last_scan = None

  def database(self):
    db = sqlite3.connect(self.settings.data_dir / "operations.sqlite3")
    db.row_factory = sqlite3.Row
    db.execute("""
      CREATE TABLE IF NOT EXISTS event (
        id INTEGER PRIMARY KEY, started TEXT, ended TEXT, module TEXT, result TEXT,
        detail TEXT, scheduled TEXT UNIQUE, batch TEXT, files INTEGER
      )
    """)
    return db

  def log(self, number, module, detail):
    line = f"{self.clock().isoformat()} #{number} {module} {detail}"
    print(line)
    try:
      handler = RotatingFileHandler(self.settings.data_dir / "errors.log",
                                    maxBytes=1024*1024, backupCount=3, encoding="utf-8")
      with closing(handler):
        handler.emit(logging.LogRecord("dcbot", logging.ERROR, "", 0, line, (), None))
    except OSError:
      print("無法寫入輪替日誌，請檢查資料目錄與磁碟空間。")

  def error(self, module, detail):
    now = self.clock().isoformat(timespec="seconds")
    try:
      with closing(self.database()) as db, db:
        number = db.execute("""
          INSERT INTO event(started,ended,module,result,detail) VALUES(?,?,?,'失敗',?)
        """, (now, now, module, detail)).lastrowid
    except sqlite3.Error:
      number = "未入庫"
    self.log(number, module, detail)
    return number

  def backup(self, automatic=False):
    now = self.clock()
    day = None
    with closing(self.database()) as db, db:
      db.execute("BEGIN IMMEDIATE")
      if automatic:
        day = now.date().isoformat()
        last = db.execute("SELECT max(scheduled) FROM event").fetchone()[0]
        if now.time() < self.settings.backup_time:
          if not last:
            return None
          day = (now.date() - timedelta(days=1)).isoformat()
        if last and last >= day:
          return None
        if last:
          missed = (date.fromisoformat(day) - date.fromisoformat(last)).days - 1
          if missed:
            db.execute("""
              INSERT INTO event(started,module,result,detail) VALUES(?,'備份','缺口',?)
            """, (day, f"{last} 之後漏執行 {missed} 天"))
      number = db.execute("""
        INSERT INTO event(started,module,result,scheduled) VALUES(?,'備份','執行中',?)
      """, (now.isoformat(timespec="seconds"), day)).lastrowid
    batch = count = None
    try:
      target, count = create_backup(self.settings, now)
      batch = target.name
      result, detail = "成功", f"{count} 個附件，批次 {batch}"
    except (BackupError, OSError, sqlite3.Error) as error:
      result = "失敗"
      detail = str(error) if isinstance(error, BackupError) else type(error).__name__
      self.log(number, "備份", detail)
    with closing(self.database()) as db, db:
      db.execute("""
        UPDATE event SET ended=?,result=?,detail=?,batch=?,files=? WHERE id=?
      """, (self.clock().isoformat(timespec="seconds"), result, detail, batch, count, number))
    return f"事件 #{number} 備份{result}，{detail}"

  def report(self, command):
    with closing(self.database()) as db:
      if command.startswith("事件 "):
        row = db.execute("SELECT * FROM event WHERE id=?", (command[3:].strip(),)).fetchone()
        return self.describe(row) if row else "找不到事件。"
      rows = db.execute("SELECT * FROM event ORDER BY id DESC LIMIT 10").fetchall()
      if command == "事件":
        return "\n".join(map(self.describe, rows)) or "目前沒有事件。"
      last = db.execute("SELECT * FROM event WHERE module='備份' ORDER BY id DESC LIMIT 1").fetchone()
      success = db.execute("""
        SELECT * FROM event WHERE module='備份' AND result='成功' ORDER BY id DESC LIMIT 1
      """).fetchone()
    with closing(readonly(self.settings.data_dir / "dcbot.sqlite3")) as db:
      failed = db.execute("SELECT count(*) FROM attachment WHERE status!='saved'").fetchone()[0]
      unknown = db.execute("SELECT count(*) FROM delivery WHERE state IN ('sending','unknown')").fetchone()[0]
      unknown += db.execute("SELECT count(*) FROM life_notice WHERE state IN ('sending','unknown')").fetchone()[0]
    return (f"Bot 執行中｜最近排程檢查 {self.last_scan or '尚未執行'}\n"
            f"未存妥附件 {failed}，待核對通知 {unknown}\n"
            f"最近備份 {self.describe(last)}\n最近成功 {self.describe(success)}")

  @staticmethod
  def describe(row):
    if not row:
      return "尚無紀錄"
    return f"#{row['id']} {row['started']} {row['module']} {row['result']} {row['detail'] or ''}"
