"""僅供隔離測試建立舊版資料庫。"""

from dcbot.knowledge_schema import TABLES


def as_v9(db):
  for trigger in ("record_tag_added", "record_tag_removed", "record_tag_changed"):
    db.execute(f"DROP TRIGGER {trigger}")
  for table in reversed(TABLES):
    db.execute(f"DROP TABLE {table}")
  db.execute("PRAGMA user_version=9")
