from contextlib import closing
from tests.schema_fixture import as_v9
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import discord
from dcbot.discord_adapter import RecordClient

from dcbot.backup import BackupError, readonly, restore
from dcbot.config import load_settings
from dcbot.health import Health
from dcbot.records import Records
from dcbot.routing import Router, Source
from dcbot.search import Search
from dcbot.storage import initialize_database, open_database
from dcbot.rules import Condition, Event, Rule, add_rule, save_event, status
from dcbot.todos import Todos


class BackupTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    config = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.s = s = replace(load_settings(config, require_token=False),
                         data_dir=self.root / "data", backup_dir=self.root / "backups",
                         token="synthetic-token")
    initialize_database(s.data_dir, s.owner_id, s.guild_id)
    self.now = datetime(2026, 12, 25, 10, tzinfo=s.timezone)
    self.health = Health(s, lambda: self.now)
    self.router = Router(s.owner_id, s.guild_id, s.channels)
    self.source = Source(s.owner_id, s.guild_id, s.channels["life"], False, False)
    self.search = replace(self.source, channel_id=s.channels["search"])
    records = Records(s.data_dir, self.router)
    file = SimpleNamespace(id=11, filename="fake.jpg", content_type="image/jpeg",
                           size=3, read=AsyncMock(return_value=b"abc"))
    await records.save(self.source, 1, self.now, "合成私人內容", [file])
    Search(records).query(self.search, "標籤 1 汽車")
    for n in (2, 3):
      await records.save(replace(self.source, channel_id=s.channels["ai"]), n,
                         self.now + timedelta(seconds=n), f"討論{n}", [])
    self.parent = self.root / "drills"

  def backup(self):
    self.assertIn("成功", self.health.backup(True))
    return next(self.s.backup_dir.iterdir())

  async def test_L02_v5_backup_can_still_restore(self):
    with closing(open_database(self.s.data_dir / "dcbot.sqlite3")) as db, db:
      as_v9(db)
      db.execute("DROP TABLE channel_item")
      db.execute("DROP TABLE channel_rule")
      db.execute("DROP TABLE report_schedule")
      db.execute("DROP TABLE report_delivery")
      db.execute("DROP TABLE life_notice")
      db.execute("DROP TABLE life_event")
      db.execute("DROP TABLE life_rule")
      db.execute("PRAGMA user_version=5")
    folder, counts = restore(self.s, self.backup(), self.parent)
    self.assertNotIn("life_rule", counts)
    initialize_database(folder, self.s.owner_id, self.s.guild_id)
    with closing(readonly(folder / "dcbot.sqlite3")) as db:
      self.assertEqual(status(db, "汽車", self.now.date()), {})

  async def test_L02_restore_rules(self):
    day = self.now.date()
    with closing(open_database(self.s.data_dir / "dcbot.sqlite3")) as db, db:
      add_rule(db, "汽車", "保養", day, Rule((Condition("delta", 5000, "里程"),)))
      save_event(db, "汽車", Event(1, day, "保養", {"里程": 140000}))
    folder, counts = restore(self.s, self.backup(), self.parent)
    self.assertEqual((counts["life_rule"], counts["life_event"]), (1, 1))
    with closing(readonly(folder / "dcbot.sqlite3")) as db:
      self.assertEqual(status(db, "汽車", day)["保養"].progress[0].target, 145000)

  async def test_F02_restore(self):
    batch = self.backup()
    folder, counts = restore(self.s, batch, self.parent)
    self.assertEqual(counts["record"], 3)
    records = Records(folder, self.router)
    self.assertEqual(records.read_file(self.search, 1, 1), b"abc")
    self.assertEqual(records.get(self.search, 1)[0]["category"], "生活")
    self.assertIn("合成私人內容", Search(records).query(self.search, "汽車"))
    with closing(readonly(folder / "dcbot.sqlite3")) as db:
      rows = db.execute("SELECT content FROM record WHERE kind='DISCUSSION' ORDER BY created_utc")
      self.assertEqual(list(rows), [("討論2",), ("討論3",)])
    with self.assertRaises(BackupError):
      restore(self.s, batch, self.s.data_dir)

  async def test_F03_missing_and_corrupt(self):
    batch = self.backup()
    file = batch / "attachments" / "1"
    for corrupt in (True, False):
      if corrupt:
        file.write_bytes(b"xyz")
      else:
        file.unlink()
      with self.assertRaisesRegex(BackupError, "記錄 #1 附件 #1"):
        restore(self.s, batch, self.parent)
    (self.s.data_dir / "attachments" / "1").unlink()
    self.assertIn("記錄 #1 附件 #1", self.health.backup())
    self.assertEqual(list(self.s.backup_dir.iterdir()), [batch])

  async def test_F04_restored_schedule(self):
    todos = Todos(self.s, lambda: self.now)
    source = replace(self.source, channel_id=self.s.channels["todos"])
    reminder = replace(source, channel_id=self.s.channels["reminders"])
    for n in (10, 20):
      todos.command(source, n, f"待辦{n}")
      todos.command(source, n+1, "1")
    self.now += timedelta(days=1)
    for index, action in enumerate(("OK", "7"), 1):
      ticket, _ = todos.claim(reminder)
      todos.settle(reminder, ticket, index)
      todos.act(reminder, index, action)
    folder, _ = restore(self.s, self.backup(), self.parent)
    with closing(readonly(folder / "dcbot.sqlite3")) as db:
      rows = db.execute("SELECT finished,notify FROM occurrence ORDER BY finished").fetchall()
      self.assertEqual(rows[0], (None, todos.parse("7", self.now)[1]))
      self.assertEqual(rows[1][0], int(self.now.timestamp()))

  async def test_F05_H05_failure_and_retry(self):
    batch = self.backup()
    self.assertIsNone(self.health.backup(True))
    self.now += timedelta(days=1)
    with patch("dcbot.backup.shutil.copyfile", side_effect=OSError("synthetic-token")):
      self.assertIn("失敗", self.health.backup(True))
    status = self.health.report("狀態")
    self.assertIn("失敗", status)
    self.assertIn(batch.name, status)
    self.assertIn("OSError", self.health.report("事件 2"))
    self.assertEqual(list(self.s.backup_dir.iterdir()), [batch])
    restore(self.s, batch, self.parent)
    self.assertIn("成功", self.health.backup())
    number = self.health.error("提醒", "通知 #8 TimeoutError")
    self.assertIn("TimeoutError", self.health.report(f"事件 {number}"))
    output = self.health.report("事件") + (self.s.data_dir / "errors.log").read_text(encoding="utf8")
    for private in ("synthetic-token", "合成私人內容"):
      self.assertNotIn(private, output)

  async def test_F05_restart_before_next_scheduled_time(self):
    self.now = self.now.replace(hour=2)
    self.assertIsNone(self.health.backup(True))
    self.now = self.now.replace(hour=3)
    self.backup()
    self.now = self.now.replace(hour=1) + timedelta(days=3)
    restarted = Health(self.s, lambda: self.now)
    self.assertIn("成功", restarted.backup(True))
    self.assertIn("缺口", restarted.report("事件"))
    self.assertIsNone(restarted.backup(True))

  async def test_H05_private_notification(self):
    client = await self.enterAsyncContext(RecordClient(self.s))
    client.health = self.health
    client._connection.user = Mock(id=998)
    channel = Mock(spec=discord.TextChannel)
    channel.guild.id = self.s.guild_id
    channel.send = AsyncMock()
    channel.overwrites = {
      Mock(id=self.s.guild_id): discord.PermissionOverwrite(view_channel=False),
      Mock(id=self.s.owner_id): discord.PermissionOverwrite(view_channel=True),
    }
    with (patch.object(client, "is_ready", return_value=True),
          patch.object(client, "get_channel", return_value=channel),
          patch("dcbot.health.create_backup", side_effect=PermissionError)):
      await client.daily()
    channel.send.assert_awaited_once()
    self.assertIn("備份失敗", channel.send.await_args.args[0])
    self.assertIn("PermissionError", await client.manage_records(client.admin_source, "事件 1"))
    self.assertEqual(await client.manage_records(self.source, "備份"), "無法操作。")
