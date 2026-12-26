"""T11 生活事件離線驗收。"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import discord

from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient
from dcbot.rules import Condition, Rule, add_rule, history, status
from dcbot.storage import initialize_database, open_database


class LifeTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    s = replace(load_settings(template, require_token=False), data_dir=root)
    initialize_database(root, s.owner_id, s.guild_id)
    self.client = await self.enterAsyncContext(RecordClient(s))
    self.client._connection.user = Mock(id=888)
    self.db = self.enterContext(closing(open_database(root / "dcbot.sqlite3")))
    self.now = datetime(2026, 5, 12, 0, 10, tzinfo=s.timezone)
    self.channel = channel = Mock(spec=discord.TextChannel)
    channel.id = s.channels["life"]
    channel.guild = SimpleNamespace(id=s.guild_id)
    channel.overwrites = {
      Mock(id=s.guild_id): discord.PermissionOverwrite(view_channel=False),
      Mock(id=s.owner_id): discord.PermissionOverwrite(view_channel=True),
    }
    channel.send = AsyncMock()
    self.message = SimpleNamespace(author=SimpleNamespace(id=s.owner_id, bot=False),
                                   guild=channel.guild, channel=channel, webhook_id=None,
                                   attachments=[], id=100)
    self.car("汽車")

  def car(self, subject):
    with self.db as db:
      start = self.now.date()
      add_rule(db, subject, "保養", start, Rule((Condition("delta", 5000, "里程"),)))
      add_rule(db, subject, "輪胎對調", start,
               Rule((Condition("delta", 10000, "里程"),), ("更換輪胎",)))
      add_rule(db, subject, "驗車", start, Rule((Condition("calendar", months=(5, 11)),)))

  async def send(self, text, repeat=False):
    self.message.content = text
    self.message.created_at = self.now
    if not repeat:
      self.message.id += 1
    self.channel.send.reset_mock()
    await self.client.on_message(self.message)
    return "\n".join(call.args[0] for call in self.channel.send.await_args_list)

  def events(self, subject="汽車"):
    return history(self.db, subject, self.now.date())

  async def test_L05_full_sequence(self):
    self.assertIn("145,000", await self.send("汽車保養 140000km"))
    self.assertIn("150,000", await self.send("輪胎對調 140000km"))
    reply = await self.send("今天驗車完成，145,000公里")
    self.assertIn("2026-11-01", reply)
    self.assertTrue(status(self.db, "汽車", self.now.date())["保養"].due)
    self.assertIn("156,000", await self.send("汽車更換輪胎 146000km"))
    self.assertTrue(status(self.db, "汽車", self.now.date())["保養"].due)
    self.assertIn("151,200", await self.send("汽車保養 146200km"))
    rules = status(self.db, "汽車", self.now.date())
    self.assertFalse(rules["保養"].due)
    self.assertEqual(rules["輪胎對調"].progress[0].target, 156000)
    self.assertEqual(len(self.events()), 5)
    self.assertFalse(self.db.execute("SELECT * FROM todo").fetchall())

  async def test_L05_A02_A03_A04(self):
    await self.send("輪胎對調 140000")
    await self.send("總里程146,000")
    await self.send("從上次對調後跑了6,000")
    for _ in range(2):
      self.now += timedelta(days=31)
      await self.send("從上次對調後累計6,000")
    await self.send("這個月又跑了800")
    await self.send("這個月又跑了800", repeat=True)
    self.assertEqual([e.readings["里程"] for e in self.events()],
                     [140000, 146000, 146000, 146000, 146000, 146800])
    await self.send("換四條輪胎 147000km")
    self.assertIn("148,000", await self.send("從上次對調後累計1000"))

  async def test_L06_ambiguous_and_backfill(self):
    self.car("乙車")
    await self.send("汽車保養 140000")
    await self.send("乙車保養 50000")
    for text in ("保養 150000", "汽車保養", "汽車里程 100000",
                 "汽車保養 5000km 里程145000km", "昨天汽車保養 150000",
                 "補登 2026-02-30 汽車保養 120000", "汽車從上次對調後跑了6000"):
      self.assertIn("進度未變", await self.send(text), text)
    self.assertEqual(len(self.events()), 1)
    self.assertEqual(len(self.events("乙車")), 1)
    self.assertEqual(self.db.execute("SELECT count(*) FROM record").fetchone(), (9,))
    await self.send("補登 2026-04-01 汽車輪胎對調 135000")
    self.assertEqual(self.events()[0].day.isoformat(), "2026-04-01")
    self.assertEqual(self.events()[-1].readings["里程"], 140000)
    self.assertIn("進度未變", await self.send("補登 2026-03-01 汽車里程 136000"))

  async def test_L05_non_vehicle_and_pause(self):
    with self.db as db:
      add_rule(db, "飲水機", "更換濾芯", self.now.date(), Rule((Condition("months", 6, anchor="更換濾芯"),)))
      add_rule(db, "衛生紙", "補貨", self.now.date(), Rule((Condition("below", 3, "剩餘"),)))
      db.execute("UPDATE life_rule SET enabled=0 WHERE subject='汽車'")
    self.assertIn("2026-11-12", await self.send("今天換飲水機濾芯"))
    await self.send("衛生紙剩2包")
    self.assertTrue(status(self.db, "衛生紙", self.now.date())["補貨"].due)
    await self.send("汽車保養 140000km")
    self.assertEqual(len(self.events()), 1)
    self.assertEqual(status(self.db, "汽車", self.now.date()), {})

  async def test_L06_no_false_completion_or_public_update(self):
    for text in ("汽車保養 140 500", "這個月跑了800", "輪胎 20000km 對調 里程 140000km"):
      self.assertIn("進度未變", await self.send(text))
    for text in ("明天要保養 145000", "今天沒有保養", "本週讀書", "保養 145000？"):
      await self.send(text)
    self.channel.overwrites = {}
    await self.send("保養 145000")
    self.assertFalse(self.events())
