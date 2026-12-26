"""SQLite 初版結構與私人空間歸屬檢查。"""

from contextlib import closing
from pathlib import Path
import sqlite3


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
      elif version != 1:
        raise StorageError("不支援此資料庫版本，請使用相容程式，勿重建原檔。")
      match = db.execute("""
        SELECT space.id FROM space JOIN owner ON owner.user_id = space.owner_id
        WHERE space.id = 1 AND space.owner_id = ? AND space.guild_id = ?
      """, (owner, guild)).fetchone()
      if match is None:
        raise StorageError("私人空間歸屬不符，請核對 owner_id、guild_id 與 data_dir。")
  except (OSError, sqlite3.Error):
    raise StorageError("無法初始化 SQLite，請檢查資料目錄權限、檔案完整性與鎖定狀態。") from None
