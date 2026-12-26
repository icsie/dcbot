"""H01、D03：隔離驗證私人空間與離線初始化。"""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dcbot.storage import StorageError, initialize_database, open_database


class StorageTests(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.data = self.root / "data"
    self.path = self.data / "dcbot.sqlite3"

  def test_H01_restart_and_foreign_key(self):
    for _ in range(2):
      initialize_database(self.data, 2**64 - 1, 22)
    with closing(open_database(self.path)) as db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (6,))
      self.assertEqual(db.execute("SELECT * FROM owner").fetchall(), [(str(2**64 - 1),)])
      self.assertEqual(db.execute("SELECT * FROM space").fetchall(), [(1, str(2**64 - 1), "22")])
      with self.assertRaises(sqlite3.IntegrityError):
        db.execute("UPDATE space SET owner_id = ?", ("999",))

  def test_H01_reject_changed_identity(self):
    initialize_database(self.data, 11, 22)
    for owner, guild in [(99, 22), (11, 99)]:
      with self.assertRaisesRegex(StorageError, "歸屬不符"):
        initialize_database(self.data, owner, guild)
    initialize_database(self.data, 11, 22)

  def test_H01_failed_migration_rolls_back_and_retries(self):
    def fail(db, owner, guild):
      db.execute("CREATE TABLE partial (id INTEGER)")
      db.execute("PRAGMA user_version = 1")
      raise sqlite3.OperationalError("simulated failure")

    with patch("dcbot.storage._create_v1", side_effect=fail):
      with self.assertRaises(StorageError):
        initialize_database(self.data, 11, 22)
    with closing(open_database(self.path)) as db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
      self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [])
    initialize_database(self.data, 11, 22)

  def test_H01_preserve_unknown_database(self):
    self.data.mkdir()
    with closing(open_database(self.path)) as db:
      db.execute("CREATE TABLE unrelated (id INTEGER)")
      with self.assertRaisesRegex(StorageError, "未標記"):
        initialize_database(self.data, 11, 22)
      db.execute("PRAGMA user_version = 7")
      with self.assertRaisesRegex(StorageError, "不支援"):
        initialize_database(self.data, 11, 22)
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (7,))
      self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [("unrelated",)])

  def test_D03_cli_without_token(self):
    project = Path(__file__).resolve().parents[1]
    template = project / "config.example.toml"
    (self.root / "config.toml").write_bytes(template.read_bytes())
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    env["PYTHONPATH"] = str(project)
    result = subprocess.run(
      [sys.executable, "-X", "utf8", "-m", "dcbot", "--init-db"],
      cwd=self.root, env=env, capture_output=True, encoding="utf-8", timeout=10,
    )
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertTrue(self.path.is_file())
    self.assertIn("私人空間已就緒", result.stdout)
