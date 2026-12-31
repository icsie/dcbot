"""V13-03 / K03：v9 升級、回滾、版本相容與資料生命週期。"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from dcbot.backup import create_backup, restore
from dcbot.config import load_settings
from dcbot.knowledge_schema import TABLES
from dcbot.storage import StorageError, initialize_database, open_database
from tests.schema_fixture import as_v9


class KnowledgeTests(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.s = replace(load_settings(template, require_token=False), owner_id=11, guild_id=22,
                     data_dir=self.root / "data", backup_dir=self.root / "backups")
    self.path = self.s.data_dir / "dcbot.sqlite3"
    self.init()
    with closing(open_database(self.path)) as db, db:
      as_v9(db)
      for n in (1, 2):
        db.execute("""INSERT INTO record(space_id,author_id,channel_id,message_id,
          created_utc,kind,content) VALUES(1,'11','33',?,'2026','RECORD','合成')""", (n,))
      db.executemany("INSERT INTO record_tag VALUES(?,?)",
                     [(1, "Python"), (2, "python"), (1, "C++"), (2, "C#")])
      db.execute("INSERT INTO todo(record_id,prompt) VALUES(2,'測試')")

  def init(self):
    initialize_database(self.s.data_dir, 11, 22)

  def test_K03_upgrade_restart(self):
    self.init()
    self.init()
    snapshots = list(self.path.parent.glob("before-v10-*"))
    self.assertEqual(len(snapshots), 1)
    with closing(open_database(snapshots[0])) as old, closing(open_database(self.path)) as db:
      self.assertEqual(old.execute("PRAGMA user_version").fetchone(), (9,))
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (10,))
      for table in ("record", "record_tag", "todo"):
        sql = f"SELECT * FROM {table} ORDER BY rowid"
        self.assertEqual(old.execute(sql).fetchall(), db.execute(sql).fetchall())
      self.assertEqual(dict(db.execute("SELECT channel,enabled FROM llm_setting")),
                       {"ideas": 0, "study": 0})
      self.assertEqual(db.execute("""SELECT usage_count,click_count,suggestion_count,first_used_at,
        last_used_at FROM tag WHERE name='PYTHON'""").fetchall(), [(2, 0, 0, None, None)])
      self.assertEqual(db.execute("SELECT count(*) FROM tag").fetchone(), (3,))
      self.assertFalse(db.execute("SELECT * FROM tag_event").fetchall())

  def test_K03_conflict_rollback_and_retry(self):
    with closing(open_database(self.path)) as db, db:
      db.execute("CREATE TABLE study_review(legacy TEXT)")
    with self.assertRaises(StorageError):
      self.init()
    with closing(open_database(self.path)) as db, db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (9,))
      self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name IN ('tag','record_tag_added')").fetchone())
      self.assertEqual(db.execute("SELECT count(*) FROM record_tag").fetchone(), (4,))
      db.execute("DROP TABLE study_review")
    self.init()
    with closing(open_database(self.path)) as db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (10,))
      self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

  def test_K03_backup_and_delete(self):
    for version in (9, 10):
      if version == 10:
        self.init()
        with closing(open_database(self.path)) as db, db:
          tag = db.execute("SELECT id FROM tag WHERE name='python'").fetchone()[0]
          db.execute("INSERT INTO llm_response(record_id,version,model) VALUES(1,1,'test')")
          db.execute("INSERT INTO llm_keyword VALUES(1,?,1)", (tag,))
          db.execute("INSERT INTO record_relation(record_id,related_id,state) VALUES(1,2,'linked')")
          db.execute("INSERT INTO discussion(response_id,thread_id) VALUES(1,'100')")
          db.execute("INSERT INTO discussion_message(discussion_id,role,content) VALUES(1,'user','test')")
          db.execute("INSERT INTO study_card(response_id,question,answer,next_due) VALUES(1,'q','a',1)")
          db.execute("INSERT INTO study_review(card_id,due) VALUES(1,1)")
          for _ in range(2):
            db.execute("INSERT OR IGNORE INTO tag_event(event_id,tag_id,record_id,action) VALUES('click',?,1,'add')", (tag,))
      batch, _ = create_backup(self.s, datetime.now(self.s.timezone))
      folder, counts = restore(self.s, batch, self.root / "drills")
      if version == 9:
        self.assertNotIn("tag", counts)
        initialize_database(folder, 11, 22)
        continue
      self.assertTrue(all(counts[t] for t in TABLES))
      with closing(open_database(folder / "dcbot.sqlite3")) as db, db:
        db.execute("DELETE FROM record WHERE id=1")
        for table in set(TABLES) - {"tag", "llm_setting"}:
          self.assertFalse(db.execute(f"SELECT * FROM {table}").fetchall(), table)
        self.assertEqual(db.execute("""SELECT usage_count,click_count,suggestion_count
          FROM tag WHERE name='python'""").fetchone(), (1, 1, 1))
        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

  def test_K03_live_usage_and_constraints(self):
    self.init()
    with closing(open_database(self.path)) as db, db:
      db.execute("INSERT OR IGNORE INTO record_tag VALUES(2,'C++')")
      db.execute("INSERT OR IGNORE INTO record_tag VALUES(2,'c++')")
      self.assertEqual(db.execute("SELECT usage_count FROM tag WHERE name='C++'").fetchone(), (2,))
      db.execute("UPDATE record_tag SET tag='新詞' WHERE tag='C++' AND record_id=2")
      self.assertEqual(db.execute("SELECT usage_count FROM tag WHERE name='C++'").fetchone(), (1,))
      db.execute("INSERT INTO llm_response(record_id,version,model) VALUES(1,1,'test')")
      with self.assertRaises(sqlite3.IntegrityError):
        db.execute("INSERT INTO llm_keyword VALUES(1,1,11)")
      with self.assertRaises(sqlite3.IntegrityError):
        db.execute("INSERT INTO llm_response(record_id,version,model) VALUES(1,1,'test')")
