"""SQLite 初版結構與私人空間歸屬檢查。"""

from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from .knowledge_schema import create_v10


class StorageError(Exception):
  """可顯示給使用者的資料庫錯誤。"""


def open_database(path: Path) -> sqlite3.Connection:
  db = sqlite3.connect(path)
  db.execute("PRAGMA foreign_keys = ON")
  return db


def _create_v1(db: sqlite3.Connection, owner: str, guild: str) -> None:
  if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
    raise StorageError("資料庫已有未標記版本的結構，請核對資料目錄，原檔未變更。")
  db.execute("""
    CREATE TABLE owner (
      user_id TEXT PRIMARY KEY NOT NULL
    )
  """)
  db.execute("""
    CREATE TABLE space (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      owner_id TEXT NOT NULL REFERENCES owner(user_id),
      guild_id TEXT NOT NULL
    )
  """)
  db.execute("INSERT INTO owner (user_id) VALUES (?)", (owner,))
  db.execute("INSERT INTO space (id, owner_id, guild_id) VALUES (1, ?, ?)", (owner, guild))
  db.execute("PRAGMA user_version = 1")


def _backup(path: Path) -> None:
  snapshot = path.with_name(f"before-v10-{uuid4().hex}.sqlite3")
  with closing(open_database(path)) as source, closing(open_database(snapshot)) as copy:
    source.backup(copy)
    if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
      raise StorageError("升級前快照檢核失敗，已停止升級。")


def _create_v2(db: sqlite3.Connection) -> None:
  db.execute("""
    CREATE TABLE record (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      space_id INTEGER NOT NULL REFERENCES space(id),
      author_id TEXT NOT NULL REFERENCES owner(user_id),
      channel_id TEXT NOT NULL,
      message_id TEXT NOT NULL,
      created_utc TEXT NOT NULL,
      kind TEXT NOT NULL,
      category TEXT,
      content TEXT NOT NULL,
      UNIQUE(space_id, message_id)
    )
  """)
  db.execute("""
    CREATE TABLE attachment (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      record_id INTEGER NOT NULL REFERENCES record(id),
      source_id TEXT NOT NULL,
      position INTEGER NOT NULL,
      filename TEXT NOT NULL,
      media_type TEXT,
      size INTEGER NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      sha256 TEXT,
      UNIQUE(record_id, source_id),
      UNIQUE(record_id, position)
    )
  """)
  db.execute("PRAGMA user_version = 2")


def initialize_database(data_dir: Path, owner_id: int, guild_id: int) -> None:
  # Discord ID 可超出 SQLite 有號整數範圍，全程以十進位字串保存。
  owner, guild = str(owner_id), str(guild_id)
  try:
    data_dir.mkdir(parents=True, exist_ok=True)
    with closing(open_database(data_dir / "dcbot.sqlite3")) as db, db:
      # 明確開啟交易，讓建表、寫入歸屬與版本更新一起提交或回滾。
      db.execute("BEGIN IMMEDIATE")
      version = db.execute("PRAGMA user_version").fetchone()[0]
      if version == 0:
        _create_v1(db, owner, guild)
      elif not 1 <= version <= 10:
        raise StorageError("不支援此資料庫版本，請使用相容程式，勿重建原檔。")
      match = db.execute("""
        SELECT space.id FROM space JOIN owner ON owner.user_id = space.owner_id
        WHERE space.id = 1 AND space.owner_id = ? AND space.guild_id = ?
      """, (owner, guild)).fetchone()
      if match is None:
        raise StorageError("私人空間歸屬不符，請核對 owner_id、guild_id 與 data_dir。")
      if 1 <= version < 10:
        _backup(data_dir / "dcbot.sqlite3")
      if version < 2:
        _create_v2(db)
      if version < 3:
        db.execute("""
          CREATE TABLE record_tag (
            record_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
            tag TEXT NOT NULL COLLATE NOCASE,
            PRIMARY KEY(record_id, tag)
          )
        """)
        db.execute("ALTER TABLE record ADD COLUMN notified INTEGER NOT NULL DEFAULT 0")
        db.execute("PRAGMA user_version = 3")
      if version < 4:
        db.execute("""
          CREATE TABLE todo (
            id INTEGER PRIMARY KEY, record_id INTEGER UNIQUE NOT NULL REFERENCES record(id),
            prompt TEXT, cadence TEXT, anchor INTEGER, next_period INTEGER
          )
        """)
        db.execute("""
          CREATE TABLE occurrence (
            id INTEGER PRIMARY KEY, task INTEGER NOT NULL REFERENCES todo(id),
            due INTEGER NOT NULL, notify INTEGER NOT NULL, finished INTEGER, progress TEXT,
            UNIQUE(task, due)
          )
        """)
        db.execute("""
          CREATE TABLE delivery (
            id INTEGER PRIMARY KEY, task INTEGER NOT NULL REFERENCES todo(id),
            claimed INTEGER NOT NULL, state TEXT NOT NULL, message TEXT UNIQUE, error TEXT
          )
        """)
        db.execute("CREATE TABLE todo_event (message TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE delivery_item (ticket INTEGER REFERENCES delivery(id), item INTEGER REFERENCES occurrence(id), PRIMARY KEY(ticket,item))")
        db.execute("PRAGMA user_version = 4")
      if version < 5:
        db.execute("ALTER TABLE record ADD COLUMN edited_utc TEXT")
        db.execute("""ALTER TABLE record ADD COLUMN source_state TEXT NOT NULL
                      DEFAULT 'active' CHECK(source_state IN ('active','pending','kept'))""")
        db.execute("CREATE TABLE deleted_source (message_id TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE file_cleanup (attachment_id INTEGER PRIMARY KEY)")
        db.execute("PRAGMA user_version = 5")
      if version < 6:
        db.execute("""
          CREATE TABLE life_rule (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL, name TEXT NOT NULL,
            starts TEXT NOT NULL, definition TEXT NOT NULL CHECK(json_valid(definition)),
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
            UNIQUE(subject, name)
          )
        """)
        db.execute("""
          CREATE TABLE life_event (
            record_id INTEGER PRIMARY KEY REFERENCES record(id) ON DELETE CASCADE,
            subject TEXT NOT NULL, day TEXT NOT NULL, action TEXT NOT NULL,
            readings TEXT NOT NULL CHECK(json_valid(readings))
          )
        """)
        db.execute("CREATE INDEX life_history ON life_event(subject, day, record_id)")
        db.execute("PRAGMA user_version = 6")
      if version < 7:
        db.execute("""
          CREATE TABLE life_notice (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_id INTEGER NOT NULL REFERENCES life_rule(id) ON DELETE CASCADE,
            cycle TEXT NOT NULL, phase TEXT NOT NULL,
            claimed INTEGER NOT NULL, state TEXT NOT NULL,
            message TEXT UNIQUE, snooze INTEGER
          )
        """)
        db.execute("CREATE INDEX notice_cycle ON life_notice(rule_id,cycle,id)")
        db.execute("PRAGMA user_version = 7")
      if version < 8:
        db.execute("CREATE TABLE report_schedule(kind TEXT PRIMARY KEY, at_time TEXT NOT NULL)")
        db.executemany("INSERT INTO report_schedule VALUES(?,?)",
                       [("每日總覽", "08:00"), ("週報", "20:00"), ("月報", "08:00")])
        db.execute("""CREATE TABLE report_delivery(
          id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
          day TEXT NOT NULL, state TEXT NOT NULL, UNIQUE(kind,day)
        )""")
        db.execute("PRAGMA user_version = 8")
      if version < 9:
        db.execute("""CREATE TABLE channel_rule(
          channel TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
          days INTEGER NOT NULL CHECK(days>=0), after_id INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE channel_item(
          record_id INTEGER PRIMARY KEY REFERENCES record(id) ON DELETE CASCADE,
          channel TEXT NOT NULL REFERENCES channel_rule(channel),
          due INTEGER NOT NULL, state TEXT NOT NULL, message TEXT UNIQUE
        )""")
        db.execute("CREATE INDEX channel_due ON channel_item(state,due)")
        db.execute("PRAGMA user_version = 9")
      if version < 10:
        create_v10(db)
  except (OSError, sqlite3.Error):
    raise StorageError("無法初始化 SQLite，請檢查資料目錄權限、檔案完整性與鎖定狀態。") from None
