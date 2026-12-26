"""H01、H05 的 Discord 接入部分，禁止實際登入。"""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from dataclasses import replace
from dcbot.storage import initialize_database
from unittest.mock import AsyncMock, Mock, patch

import discord

from dcbot.app import main
from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient, connect


def example_settings():
  path = Path(__file__).resolve().parents[1] / "config.example.toml"
  with patch.dict("os.environ", DISCORD_TOKEN="offline-demo"):
    return load_settings(path)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    root = Path(self.enterContext(TemporaryDirectory()))
    self.settings = replace(example_settings(), data_dir=root)
    initialize_database(root, self.settings.owner_id, self.settings.guild_id)
    self.client = await self.enterAsyncContext(RecordClient(self.settings))
    self.output = self.enterContext(redirect_stdout(StringIO()))
    self.message = SimpleNamespace(
      guild=SimpleNamespace(id=self.settings.guild_id),
      channel=SimpleNamespace(id=self.settings.channels["inbox"], send=AsyncMock()),
      author=SimpleNamespace(id=self.settings.owner_id, bot=False),
      webhook_id=None,
      id=555, created_at=datetime.now(UTC), attachments=[],
      content="私人測試內容",
    )

  async def test_H01_ready_and_receive(self):
    self.assertTrue(self.client.intents.message_content)
    self.assertTrue(self.client.intents.guild_messages)
    self.assertFalse(self.client.intents.dm_messages)
    await self.client.on_ready()
    await self.client.on_message(self.message)
    self.assertIn("已連線", self.output.getvalue())
    self.assertIn("已收到本人訊息：#inbox → 一般記錄", self.output.getvalue())
    self.assertNotIn(self.message.content, self.output.getvalue())
    self.message.channel.send.assert_not_called()

  async def test_H01_D03_renamed_discussion_channel(self):
    self.message.channel.id = self.settings.channels["ai"]
    self.message.channel.name = "工作"
    await self.client.on_message(self.message)
    self.assertIn("#ai討論 → 討論記錄（AI 未啟用）", self.output.getvalue())
    self.assertNotIn(self.message.content, self.output.getvalue())
    self.message.channel.send.assert_not_called()

  async def test_H01_ignore_unapproved_sources(self):
    for change in [
      {"author": SimpleNamespace(id=self.settings.owner_id, bot=True)},
      {"author": SimpleNamespace(id=999, bot=False)},
      {"guild": None},
      {"guild": SimpleNamespace(id=999)},
      {"channel": SimpleNamespace(id=999)},
      {"webhook_id": 999},
    ]:
      with self.subTest(change=change):
        await self.client.on_message(SimpleNamespace(**(vars(self.message) | change)))
        self.assertEqual(self.output.getvalue(), "")

  async def test_H05_login_errors_and_retry(self):
    errors = [
      (discord.LoginFailure("offline-demo"), "登入失敗"),
      (discord.PrivilegedIntentsRequired(None), "Message Content"),
      (OSError("offline-demo"), "連線失敗"),
    ]
    with patch.object(RecordClient, "start") as start:
      for error, hint in errors:
        start.side_effect = error
        with self.assertRaisesRegex(SystemExit, hint) as caught:
          await connect(self.settings)
        self.assertNotIn(self.settings.token, str(caught.exception))
      start.side_effect = None
      await connect(self.settings)
      start.assert_awaited_with(self.settings.token)

  async def test_E01_E08_fake_reminder_channel(self):
    s = self.settings
    self.client._connection.user = Mock(id=998)
    channel = Mock(spec=discord.TextChannel)
    channel.guild = self.message.guild
    channel.send = AsyncMock(return_value=Mock(id=999))
    channel.overwrites = {Mock(id=i): discord.PermissionOverwrite(view_channel=i != s.guild_id)
                          for i in (s.guild_id, s.owner_id, 998)}
    channel.id = s.channels["todos"]
    self.message.channel = channel
    self.message.reference = None
    await self.client.on_message(self.message)
    self.message.id += 1
    self.message.content = "1"
    await self.client.on_message(self.message)
    channel.id = s.channels["reminders"]
    channel.send.reset_mock()
    now = self.client.todos.clock()
    from datetime import timedelta
    self.client.todos.clock = lambda: now + timedelta(days=2)
    with patch.object(self.client, "get_channel", return_value=channel):
      await self.client.dispatch_due()
      await self.client.dispatch_due()
    channel.send.assert_awaited_once()
    view = channel.send.await_args.kwargs["view"]
    self.assertTrue(view.is_persistent())
    self.assertEqual([item.label for item in view.children], ["OK", "明天", "下週", "自訂"])


class CommandTests(unittest.TestCase):
  def test_H01_explicit_connect(self):
    settings = example_settings()
    with (
      patch("sys.argv", ["dcbot", "--connect"]),
      patch("dcbot.app.load_settings", return_value=settings) as load,
      patch("dcbot.app.initialize_database") as initialize,
      patch.object(RecordClient, "start") as start,
    ):
      main()
      load.assert_called_once_with(Path("config.toml"), require_token=True)
      initialize.assert_called_once_with(settings.data_dir, settings.owner_id, settings.guild_id)
      start.assert_awaited_once_with(settings.token)
