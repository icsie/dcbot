from contextlib import closing
from tests.schema_fixture import as_v9
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import discord

from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient
from dcbot.storage import initialize_database, open_database, StorageError


class ChangeTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.settings = replace(load_settings(template, require_token=False), data_dir=root)
    s = self.settings
    initialize_database(root, s.owner_id, s.guild_id)
    self.client = await self.enterAsyncContext(RecordClient(s))
    self.changes = self.client.changes
    self.admin = self.client.admin_source
    self.source = replace(self.admin, channel_id=s.channels["life"])
    self.search = replace(self.admin, channel_id=s.channels["search"])
    self.now = datetime.now(UTC)
    file = SimpleNamespace(id=88, filename="sample", size=3, content_type="image/png",
                           read=AsyncMock(return_value=b"abc"))
    self.args = (self.source, 77, self.now, "輪胎140000", [file])
    await self.client.records.save(*self.args)
    self.event = SimpleNamespace(guild_id=s.guild_id, channel_id=self.source.channel_id,
                                 message_id=77)

  async def test_H03_edit_and_stale_event(self):
    self.client.search.query(self.search, "標籤 1 保養")
    self.event.data = {"content": "輪胎141000", "edited_timestamp": self.now.isoformat()}
    await self.client.on_raw_message_edit(self.event)
    self.event.data = {"content": "舊資料", "edited_timestamp": (self.now-timedelta(days=1)).isoformat()}
    await self.client.on_raw_message_edit(self.event)
    self.event.data = {"embeds": []}
    await self.client.on_raw_message_edit(self.event)
    self.assertIn("#1 ", self.client.search.query(self.search, "141000"))
    self.assertIn("0 筆", self.client.search.query(self.search, "140000"))
    self.assertIn("保養", self.client.search.query(self.search, "原文 1"))
    self.assertEqual(self.client.records.read_file(self.search, 1, 1), b"abc")

  async def test_H04_ignore_restart_keep(self):
    self.event.message_ids = [77, 99]
    await self.client.on_raw_bulk_message_delete(self.event)
    other = await self.enterAsyncContext(RecordClient(self.settings))
    self.assertIn("#1 ", other.changes.manage(self.admin, "待確認"))
    self.assertEqual(other.records.read_file(self.search, 1, 1), b"abc")
    await other.manage_records(self.admin, "保留 1")
    self.assertEqual(other.changes.missing(self.source, [77]), [])
    self.assertIn("沒有", await other.manage_records(self.admin, "確認刪除 1"))
    self.assertIsNotNone(other.records.get(self.search, 1))

  async def test_H04_confirm_retry_and_replay(self):
    self.client.search.query(self.search, "標籤 1 保養")
    await self.client.on_raw_message_delete(self.event)
    with patch.object(Path, "unlink", side_effect=PermissionError):
      self.assertIn("未清理", await self.client.manage_records(self.admin, "確認刪除 1"))
    self.assertIn("沒有", self.changes.manage(self.admin, "確認刪除 1"))
    self.assertEqual(self.changes.cleanup(self.admin), 0)
    self.assertFalse(list((self.settings.data_dir / "attachments").iterdir()))
    self.assertEqual(await self.client.records.save(*self.args), (None, []))
    self.assertIn("0 筆", self.client.search.query(self.search, "保養"))
    self.assertIsNone(self.client.records.get(self.search, 1))

  async def test_H04_wrong_owner_and_channel(self):
    self.assertEqual(self.changes.missing(self.search, [77]), [])
    self.assertIn("沒有", self.changes.manage(self.admin, "確認刪除 1"))
    self.changes.missing(self.source, [77])
    for source in (self.search, replace(self.admin, user_id=999), replace(self.admin, guild_id=999)):
      with self.assertRaises(StorageError):
        self.changes.manage(source, "確認刪除 1")
    self.assertIsNotNone(self.client.records.get(self.search, 1))

  async def test_H04_private_prompt_and_confirm(self):
    channel = Mock(spec=discord.TextChannel)
    channel.id = self.admin.channel_id
    channel.guild = SimpleNamespace(id=self.admin.guild_id)
    channel.overwrites = {
      Mock(id=self.admin.guild_id): discord.PermissionOverwrite(view_channel=False),
      Mock(id=self.admin.user_id): discord.PermissionOverwrite(view_channel=True),
    }
    channel.send = AsyncMock()
    self.client._connection.user = Mock(id=888)
    with patch.object(self.client, "get_channel", return_value=channel):
      await self.client.on_raw_message_delete(self.event)
      await self.client.on_raw_message_delete(self.event)
    channel.send.assert_awaited_once()
    self.assertNotIn("輪胎", channel.send.await_args.args[0])
    message = SimpleNamespace(author=SimpleNamespace(id=self.admin.user_id, bot=False),
                              guild=channel.guild, channel=channel, webhook_id=None,
                              content="確認刪除 1")
    await self.client.on_message(message)
    self.assertIsNone(self.client.records.get(self.search, 1))

  async def test_H03_upgrade_v4(self):
    s = self.settings
    path = s.data_dir / "dcbot.sqlite3"
    # 僅在此測試的暫存資料庫還原 v4 結構。
    with closing(open_database(path)) as db, db:
      as_v9(db)
      db.execute("DROP TABLE channel_item")
      db.execute("DROP TABLE channel_rule")
      db.execute("DROP TABLE report_schedule")
      db.execute("DROP TABLE report_delivery")
      db.execute("DROP TABLE life_notice")
      db.execute("DROP TABLE life_event")
      db.execute("DROP TABLE life_rule")
      db.execute("DROP TABLE deleted_source")
      db.execute("DROP TABLE file_cleanup")
      db.execute("ALTER TABLE record DROP COLUMN edited_utc")
      db.execute("ALTER TABLE record DROP COLUMN source_state")
      db.execute("PRAGMA user_version = 4")
    initialize_database(s.data_dir, s.owner_id, s.guild_id)
    snapshot = next(s.data_dir.glob("before-v10-*"))
    with closing(open_database(snapshot)) as db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (4,))
    self.assertEqual(self.client.records.get(self.search, 1)[0]["source_state"], "active")
    self.assertEqual(self.client.records.read_file(self.search, 1, 1), b"abc")

  async def test_H04_cancel_recurring_task(self):
    source = replace(self.admin, channel_id=self.settings.channels["todos"])
    todos = self.client.todos
    todos.command(source, 101, "讀書")
    todos.command(source, 102, "每週 1")
    later = todos.clock() + timedelta(days=2)
    todos.clock = lambda: later
    reminder = self.client.reminder_source
    ticket, _ = todos.claim(reminder)
    todos.settle(reminder, ticket, 888)
    self.assertEqual(self.changes.missing(source, [101]), [2])
    await self.client.manage_records(self.admin, "確認刪除 2")
    self.assertIn("失效", todos.act(reminder, 888, "OK"))
    todos.clock = lambda: later + timedelta(days=10)
    self.assertIsNone(todos.claim(reminder))
    with closing(open_database(todos.path)) as db:
      self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
