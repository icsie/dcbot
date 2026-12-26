"""T07 使用合成事件、模擬時間與隔離資料夾，禁止網路連線。"""

from dataclasses import replace
from datetime import datetime, timedelta
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

from dcbot.backup import restore
from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient, ReminderView
from dcbot.routing import Source
from dcbot.storage import initialize_database


PROJECT = Path(__file__).resolve().parents[1]


class AcceptanceTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
    template = load_settings(PROJECT / "config.example.toml", require_token=False)
    self.s = replace(template, data_dir=self.root / "data", backup_dir=self.root / "backups")
    self.now = datetime(2026, 12, 25, 15, tzinfo=self.s.timezone)
    self.guild = SimpleNamespace(id=self.s.guild_id)
    self.owner = SimpleNamespace(id=self.s.owner_id, bot=False)
    self.channel = Mock(spec=discord.TextChannel)
    self.channel.guild = self.guild
    self.channel.overwrites = {
      Mock(id=self.guild.id): discord.PermissionOverwrite(view_channel=False),
      Mock(id=self.owner.id): discord.PermissionOverwrite(view_channel=True),
    }
    self.channel.send = AsyncMock(return_value=SimpleNamespace(id=901))
    self.client = await self.start(self.s)

  async def start(self, settings):
    initialize_database(settings.data_dir, settings.owner_id, settings.guild_id)
    client = await self.enterAsyncContext(RecordClient(settings))
    client._connection.user = Mock(id=999)
    client.todos.clock = client.health.clock = lambda: self.now
    return client

  async def post(self, key, number, content, files=()):
    self.channel.id = self.s.channels[key]
    self.channel.send.reset_mock()
    message = SimpleNamespace(guild=self.guild, author=self.owner, channel=self.channel,
                              content=content, id=number, webhook_id=None, attachments=files,
                              created_at=self.now, reference=None)
    await self.client.on_message(message)
    return "".join(call.args[0] for call in self.channel.send.await_args_list)

  async def press(self, label, message_id, user):
    interaction = SimpleNamespace(client=self.client, user=user, guild_id=self.guild.id,
                                  channel=self.channel, channel_id=self.channel.id,
                                  message=SimpleNamespace(id=message_id), response=AsyncMock())
    button = next(b for b in ReminderView().children if b.label == label)
    await button.callback(interaction)
    return interaction.response.send_message.await_args.args[0]

  async def test_A01_B01_D03_E05_F01_H01_roundtrip(self):
    file = SimpleNamespace(id=21, filename="test.txt", content_type="text/plain",
                           size=3, read=AsyncMock(return_value=b"abc"))
    await self.post("inbox", 1, "輪胎對調 140000", [file])
    await self.post("inbox", 1, "輪胎對調 140000", [file])
    file.read.assert_awaited_once()
    self.now += timedelta(days=1)
    await self.post("life", 2, "輪胎檢查")
    self.assertIn("共 2 筆", await self.post("search", 3, "輪胎"))
    await self.post("search", 4, "標籤 1 保養")
    self.assertIn("輪胎檢查", await self.post("search", 5, "相關 1"))
    self.assertIn("沒有", await self.post("todos", 6, "清單"))
    await self.post("todos", 7, "詢問里程")
    await self.post("todos", 8, "3")
    self.now += timedelta(days=3)
    self.channel.id = self.s.channels["reminders"]
    for number, label in [(902, "明天"), (903, "OK")]:
      self.channel.send.return_value = SimpleNamespace(id=number)
      self.channel.send.reset_mock()
      with patch.object(self.client, "get_channel", return_value=self.channel):
        await self.client.dispatch_due()
      self.channel.send.assert_awaited_once()
      self.assertIn("詢問里程", self.channel.send.await_args.args[0])
      self.client = await self.start(self.s)
      stranger = SimpleNamespace(id=998, bot=False)
      self.assertIn("無法", await self.press(label, number, stranger))
      result = await self.press(label, number, self.owner)
      self.assertIn("延後" if label == "明天" else "完成", result)
      self.now += timedelta(days=1)
    self.assertIn("成功", await self.post("admin", 9, "備份"))
    batch = next(self.s.backup_dir.iterdir())
    folder, counts = restore(self.s, batch, self.root / "drills")
    self.assertEqual(counts["record"], 3)
    self.now += timedelta(days=3650)
    self.client = await self.start(replace(self.s, data_dir=folder))
    self.assertIn("140000", await self.post("search", 10, "保養"))
    self.assertIn("詢問里程", await self.post("todos", 11, "完成記錄"))
    source = Source(self.owner.id, self.guild.id, self.s.channels["search"], False, False)
    self.assertEqual(self.client.records.read_file(source, 1, 1), b"abc")
    self.assertIsNone(self.client.todos.claim(self.client.reminder_source))
    self.network.assert_not_called()

  async def test_C01_C02_C03_media(self):
    image = b"P6\n1 1\n255\n\xff\x00\x00"
    photo = SimpleNamespace(id=31, filename="red.ppm", content_type="image/x-portable-pixmap",
                            size=len(image), read=AsyncMock(return_value=image))
    source = Source(self.owner.id, self.guild.id, self.s.channels["search"], False, False)
    await self.post("inbox", 1, "", [photo])
    records = self.client.records
    self.assertEqual(records.read_file(source, 1, 1), image)
    self.assertIn("2026-12-25", await self.post("search", 2, "原文 1"))
    other = SimpleNamespace(id=32, filename="sample.txt", content_type="text/plain",
                            size=3, read=AsyncMock(return_value=b"abc"))
    await self.post("life", 3, "多檔測試", [photo, other])
    record, files = records.get(source, 2)
    self.assertEqual(record["content"], "多檔測試")
    self.assertEqual([f["filename"] for f in files], ["red.ppm", "sample.txt"])
    self.assertEqual(records.read_file(source, 2, 2), b"abc")
    other.read.side_effect = OSError()
    result = await self.post("life", 4, "保留這段", [photo, other])
    self.assertIn("未存妥：[2]", result)
    self.assertIn("保留這段", await self.post("search", 5, "原文 3"))
    self.assertEqual(records.read_file(source, 3, 1), image)

  def test_D03_missing_config_cli(self):
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    env["PYTHONPATH"] = str(PROJECT)
    result = subprocess.run([sys.executable, "-X", "utf8", "-m", "dcbot", "--connect"],
                            cwd=self.root, env=env, capture_output=True, encoding="utf-8", timeout=10)
    self.assertNotEqual(result.returncode, 0)
    self.assertIn("找不到設定檔", result.stderr)
    self.assertNotIn("Traceback", result.stderr)
