from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from dcbot.records import Records
from dcbot.routing import Router, Source
from dcbot.storage import StorageError, _create_v1, initialize_database, open_database


class RecordTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.path = self.root / "dcbot.sqlite3"
    self.router = Router(11, 22, {"life": 33, "search": 44, "ai": 55, "inbox": 66})
    self.source = Source(11, 22, 33, False, False)
    self.search = replace(self.source, channel_id=44)
    self.created = datetime.fromisoformat("2001-01-01T08:00:00+08:00")
    self.records = Records(self.root, self.router)

  async def test_B01_F01_reopen_and_replay(self):
    initialize_database(self.root, 11, 22)
    text = "  輪胎 ' C++\n測試  "
    for channel in (33, 55, 66):
      source = replace(self.source, channel_id=channel)
      args = (source, channel, self.created, text, [])
      number, _ = await self.records.save(*args)
      self.assertEqual(await self.records.save(*args), (number, []))
      record, files = Records(self.root, self.router).get(self.search, number)
      self.assertEqual(record["content"], text)
      self.assertEqual(record["created_utc"], "2001-01-01T00:00:00+00:00")
      self.assertEqual(record["category"], "生活" if channel == 33 else None)
      self.assertEqual(record["kind"], "DISCUSSION" if channel == 55 else "RECORD")
      self.assertEqual(files, [])
    self.assertIsNone(self.records.get(self.search, 999))

  async def test_H01_denied(self):
    initialize_database(self.root, 11, 22)
    with self.assertRaises(StorageError):
      await self.records.save(self.search, 1, self.created, "查詢", [])
    for source in [self.source, replace(self.search, user_id=99), replace(self.search, guild_id=99)]:
      with self.assertRaises(StorageError):
        self.records.get(source, 1)

  async def test_C01_C02_C03_retry(self):
    initialize_database(self.root, 11, 22)
    files = [
      SimpleNamespace(id=i, filename="../same", content_type=mime, size=1,
                      read=AsyncMock(return_value=bytes([i])))
      for i, mime in enumerate(["image/png", "audio/mpeg", "video/mp4"], 1)
    ]
    files[1].read.side_effect = OSError()
    args = (self.source, 77, self.created, "", files)
    number, failed = await self.records.save(*args)
    self.assertEqual(failed, [2])
    initialize_database(self.root, 11, 22)
    reopened = Records(self.root, self.router)
    self.assertEqual(reopened.read_file(self.search, number, 3), bytes([3]))
    with self.assertRaises(StorageError):
      reopened.read_file(self.search, number, 2)
    files[1].read.side_effect = None
    self.assertEqual(await reopened.save(*args), (number, []))
    self.assertEqual([f.read.await_count for f in files], [1, 2, 1])
    self.assertEqual(reopened.read_file(self.search, number, 2), bytes([2]))
    items = reopened.get(self.search, number)[1]
    self.assertEqual([item["filename"] for item in items], ["../same"] * 3)
    (self.root / "attachments" / str(items[0]["id"])).write_bytes(b"x")
    with self.assertRaisesRegex(StorageError, "檢核"):
      reopened.read_file(self.search, number, 1)

  async def test_F01_upgrade_rollback_and_snapshot(self):
    with closing(open_database(self.path)) as db, db:
      _create_v1(db, "11", "22")
    with patch("dcbot.storage._create_v2", side_effect=sqlite3.OperationalError()):
      with self.assertRaises(StorageError):
        initialize_database(self.root, 11, 22)
    for path in [self.path, next(self.root.glob("before-v10-*"))]:
      with closing(open_database(path)) as db:
        self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
        self.assertEqual(db.execute("SELECT * FROM space").fetchone(), (1, "11", "22"))
    initialize_database(self.root, 11, 22)
