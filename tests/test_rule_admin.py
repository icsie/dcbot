"""T10／L04 私人管理頻道離線驗收。"""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import discord

from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient
from dcbot.rules import Event, save_event, status
from dcbot.storage import initialize_database, open_database


class AdminTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.settings = s = replace(load_settings(template, require_token=False), data_dir=root)
    initialize_database(root, s.owner_id, s.guild_id)
    self.client = await self.enterAsyncContext(RecordClient(s))
    self.admin = self.client.admin_source
    self.now = datetime(2026, 5, 1, tzinfo=s.timezone)
    self.client.health.clock = lambda: self.now
    self.path = root / "dcbot.sqlite3"

  async def send(self, text):
    return await self.client.manage_records(self.admin, text)

  async def proposal(self, text):
    response = await self.send(text)
    match = re.search(r"確認規則 [a-f0-9]{6}", response)
    self.assertIsNotNone(match, response)
    return match[0]

  async def apply_change(self, text):
    response = await self.send(await self.proposal(text))
    self.assertTrue(response.startswith("已"), response)

  async def test_L04_confirm_modify_and_delete(self):
    token = await self.proposal("新增規則 汽車 保養 每5000公里")
    self.assertIn("尚無", await self.send("查看規則"))
    self.assertIn("無效", await self.send("確認規則 錯誤"))
    self.assertIn("#001", await self.send(token))
    self.assertIn("無效", await self.send(token))
    self.assertIn("已有", await self.send("新增規則 汽車 保養 每5000公里"))
    token = await self.proposal("修改規則 001 每6000公里")
    self.assertIn("每5000公里", await self.send("查看規則 汽車"))
    await self.send(token)
    self.assertIn("每6000公里", await self.send("查看規則 汽車"))
    self.assertIn("單位", await self.send("修改規則 1 提前3天提醒"))
    self.assertIn("尚無", await self.send("查看規則 機車"))
    await self.apply_change("修改規則 1 提前300公里提醒")
    await self.apply_change("修改規則 1 每5天催辦")
    self.assertIn("提前300公里｜每5天催辦", await self.send("查看規則"))
    await self.proposal("刪除規則 1")
    await self.send("取消規則")
    self.assertIn("保養", await self.send("查看規則"))
    await self.apply_change("刪除規則 1")
    self.assertIn("查無", await self.send("測試規則 1"))

  async def test_L04_preview_pause_recalculate(self):
    await self.apply_change("新增規則 汽車 保養 每5000公里或每6個月")
    self.assertIn("缺少起算", await self.send("測試規則 001"))
    await self.send("暫停規則 1")
    with closing(open_database(self.path)) as db, db:
      for key, action, km in [(1, "保養", 140000), (2, "驗車", 145000)]:
        db.execute("""INSERT INTO record(space_id,author_id,channel_id,message_id,
          created_utc,kind,content) VALUES(1,?,'33',?,'2026','RECORD','合成')""",
                   (str(self.admin.user_id), key))
        save_event(db, "汽車", Event(key, self.now.date(), action, {"里程": km}))
      self.assertEqual(status(db, "汽車", self.now.date()), {})
    before = self.path.read_bytes()
    self.assertIn("已達條件", await self.send("測試規則 1"))
    self.assertEqual(before, self.path.read_bytes())
    self.assertIn("暫停", await self.send("查看規則"))
    self.assertIn("目標 145000", await self.send("啟用規則 1"))
    with closing(open_database(self.path)) as db:
      self.assertTrue(status(db, "汽車", self.now.date())["保養"].due)
      self.assertEqual(db.execute("SELECT count(*) FROM todo").fetchone(), (0,))

  async def test_L04_examples(self):
    for spec in ("汽車 輪胎對調 每10000公里", "汽車 更換輪胎 重設輪胎對調",
                 "汽車 驗車 每年5月,11月",
                 "汽車 里程 30天未更新提醒", "衛生紙 剩餘低於3包",
                 "飲水機 更換濾芯 每6個月", "設備 保固 購買後提醒"):
      await self.apply_change("新增規則 " + spec)
    self.assertIn("重設事件 更換輪胎", await self.send("查看規則 汽車"))
    self.assertIn("2026-05-01", await self.send("測試規則 2"))
    self.assertEqual(len((await self.send("查看規則")).splitlines()), 6)

  async def test_L04_invalid_stale_and_restart(self):
    for spec in ("每0公里", "每年13月", "每年5月32日", "重設未知", "不明"):
      self.assertNotIn("預計套用", await self.send("新增規則 汽車 保養 " + spec))
    token = await self.proposal("新增規則 汽車 保養 每5000公里")
    self.now += timedelta(minutes=10)
    self.assertIn("過期", await self.send(token))
    await self.apply_change("新增規則 汽車 保養 每5000公里")
    token = await self.proposal("刪除規則 1")
    await self.send("暫停規則 1")
    self.assertIn("重新預覽", await self.send(token))
    token = await self.proposal("修改規則 1 每6000公里")
    client = await self.enterAsyncContext(RecordClient(self.settings))
    self.assertIn("無效", await client.manage_records(self.admin, token))
    self.assertIn("每5000公里", await client.manage_records(self.admin, "查看規則"))

  async def test_L04_private_discord(self):
    for change in (dict(user_id=0), dict(guild_id=0), dict(channel_id=0),
                   dict(is_bot=True), dict(is_webhook=True)):
      source = replace(self.admin, **change)
      self.assertEqual(await self.client.manage_records(source, "查看規則"), "無法操作。")
    channel = Mock(spec=discord.TextChannel)
    channel.id = self.admin.channel_id
    channel.guild = SimpleNamespace(id=self.admin.guild_id)
    channel.overwrites = {}
    channel.send = AsyncMock()
    self.client._connection.user = Mock(id=888)
    message = SimpleNamespace(author=SimpleNamespace(id=self.admin.user_id, bot=False),
                              guild=channel.guild, channel=channel, webhook_id=None,
                              content="新增規則 汽車 保養 每5000公里")
    await self.client.on_message(message)
    channel.send.assert_not_awaited()
    self.assertIsNone(self.client.rule_admin.pending)
    channel.overwrites = {
      Mock(id=self.admin.guild_id): discord.PermissionOverwrite(view_channel=False),
      Mock(id=self.admin.user_id): discord.PermissionOverwrite(view_channel=True),
    }
    await self.client.on_message(message)
    message.content = re.search(r"確認規則 \w+", channel.send.await_args.args[0])[0]
    await self.client.on_message(message)
    self.assertIn("已新增規則", channel.send.await_args.args[0])
