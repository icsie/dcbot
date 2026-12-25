"""H01：以模擬伺服器測試私人頻道初始化。"""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

from dcbot.config import ConfigError, load_settings
from dcbot.setup_channels import choose_guild, provision, resolve_members


class SetupTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.enterContext(redirect_stdout(StringIO()))
    self.path = Path(self.enterContext(TemporaryDirectory())) / "config.toml"
    self.owner = Mock(id=22, bot=False)
    self.bot = Mock(id=33)
    self.channels = []

    async def create(name, overwrites, category=None):
      item = SimpleNamespace(
        name=name, overwrites=overwrites.copy(), id=100 + len(self.channels),
        type=discord.ChannelType.text if category else discord.ChannelType.category,
        category_id=category.id if category else None,
      )
      self.channels.append(item)
      return item

    self.guild = SimpleNamespace(
      name="test", id=11, default_role=Mock(id=11),
      fetch_channels=AsyncMock(return_value=self.channels),
      create_category=AsyncMock(side_effect=create),
      create_text_channel=AsyncMock(side_effect=create),
    )

  async def run_setup(self, answer="11"):
    with patch("builtins.input", return_value=answer):
      await provision(self.guild, self.owner, self.bot, self.path)

  async def test_H01_choose_only_joined_guilds(self):
    joined = []

    async def fetch_guilds(**kwargs):
      for guild in joined:
        yield guild

    client = SimpleNamespace(user=self.bot, fetch_guilds=fetch_guilds)
    with self.assertRaisesRegex(ConfigError, "尚未加入"):
      await choose_guild(client)
    joined.append(self.guild)
    with patch("builtins.input", side_effect=["99", "11"]):
      with self.assertRaisesRegex(ConfigError, "不在清單"):
        await choose_guild(client)
      self.assertEqual(await choose_guild(client), self.guild.id)

  async def test_H01_cancel(self):
    await self.run_setup("")
    self.assertFalse(self.channels)
    self.assertFalse(self.path.exists())

  async def test_H01_lookup_errors_and_retry(self):
    client = SimpleNamespace(user=self.bot, fetch_guild=AsyncMock())
    response = SimpleNamespace(status=404, reason="Not Found")
    missing = discord.NotFound(response, {"code": 10004, "message": "Unknown Guild"})
    member = discord.NotFound(response, {"code": 10007, "message": "Unknown Member"})
    client.fetch_guild.side_effect = [missing, self.guild, self.guild, self.guild]
    self.guild.fetch_member = AsyncMock(side_effect=[
      member, self.owner, member, self.owner, self.bot,
    ])
    for hint in ["無法存取伺服器", "找不到指定使用者", "找不到已登入的 Bot"]:
      with self.assertRaisesRegex(ConfigError, hint):
        await resolve_members(client, 11, 22)
    result = await resolve_members(client, 11, 22)
    self.assertEqual(result, (self.guild, self.owner, self.bot))

  async def test_H01_private_setup_and_existing_file(self):
    await self.run_setup()
    with patch.dict("os.environ", DISCORD_TOKEN="offline-demo"):
      settings = load_settings(self.path)
    self.assertEqual(len(settings.channels), 11)
    self.assertEqual(len(self.channels), 12)
    for channel in self.channels:
      self.assertFalse(channel.overwrites[self.guild.default_role].view_channel)
      self.assertTrue(channel.overwrites[self.owner].view_channel)
      self.assertTrue(channel.overwrites[self.bot].view_channel)
    with self.assertRaises(ConfigError):
      await self.run_setup()

  async def test_H01_resume_and_reject_public_channel(self):
    create = self.guild.create_text_channel
    with patch.object(self.guild, "create_text_channel", side_effect=OSError):
      with self.assertRaises(OSError):
        await self.run_setup()
    await create("inbox", category=self.channels[0], overwrites={})
    with self.assertRaises(ConfigError):
      await self.run_setup()
    self.channels[1].overwrites = self.channels[0].overwrites.copy()
    await self.run_setup()
    self.assertEqual(len(self.channels), 12)
