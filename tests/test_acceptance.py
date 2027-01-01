"""使用合成事件、模擬時間與隔離資料夾，禁止網路連線。"""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import os
import re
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
from dcbot.discord_adapter import RecordClient, ReminderView, LifeView, TrackingView
from dcbot import life_notices
from dcbot import analysis, llm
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
    return "".join(call.args[0] if call.args else "".join(
      part.content for part in call.kwargs["view"].children if isinstance(part,discord.ui.TextDisplay)
    ) for call in self.channel.send.await_args_list)

  def ai_sql(self, query):
    with self.client.records._session(self.client.admin_source, write=True) as (db, _):
      return [tuple(row) for row in db.execute(query)]

  def enable_analysis(self):
    self.ai_sql("UPDATE llm_setting SET enabled=1")
    self.enterContext(patch.object(self.client, "get_channel", return_value=self.channel))
    self.progress = SimpleNamespace(id=987, edit=AsyncMock())
    self.channel.send.return_value = self.progress
    return self.enterContext(patch.object(analysis, "analyze"))

  async def test_K05_capacity(self):
    model = self.enable_analysis()
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow(*args):
      started.set()
      await gate.wait()
      return analysis.Analysis("完成", ("Python",))

    model.side_effect = slow
    self.client.ai.capacity = 2
    async with asyncio.timeout(10):
      await self.post("ideas", 1, "合成想法")
      await started.wait()
      self.channel.send.return_value = SimpleNamespace(id=988, edit=AsyncMock())
      await self.post("ideas", 2, "第二筆")
      self.assertIn("佇列已滿", await self.post("ideas", 3, "第三筆"))
      self.assertIn("第三筆", await self.post("search", 4, "原文 3"))
      self.assertIn("備份成功", await self.client.backup())
      await self.post("todos", 5, "詢問里程")
      await self.post("todos", 6, "3")
      self.now += timedelta(days=3)
      self.channel.id = self.s.channels["reminders"]
      await self.client.dispatch_due()
      self.assertIn("詢問里程", self.channel.send.await_args.args[0])
      self.assertEqual(model.await_count, 1)
      self.channel.id = self.s.channels["ideas"]
      gate.set()
      await asyncio.gather(*self.client.ai.tasks)
    self.assertEqual(self.ai_sql("SELECT state FROM llm_response ORDER BY id"),
                     [("ready",), ("ready",), ("failed",)])
    self.assertEqual(self.ai_sql("SELECT suggestion_count,click_count FROM tag"), [(2, 0)])

  async def test_K05_retry(self):
    model = self.enable_analysis()
    model.side_effect = [llm.LLMError("服務逾時"), analysis.Analysis("成功")]
    await self.post("study", 1, "學習")
    await asyncio.gather(*self.client.ai.tasks)
    self.assertEqual(self.progress.edit.await_args.kwargs["view"].children[0].label,"重試")
    self.assertIn("AI 1", self.progress.edit.await_args.kwargs["content"])
    self.channel.send.return_value = SimpleNamespace(id=989, edit=AsyncMock())
    await self.post("ideas", 2, "AI 1")
    await self.post("study", 3, "AI重試 1")
    await asyncio.gather(*self.client.ai.tasks)
    await self.post("study", 4, "AI重試 1")
    self.assertEqual(model.await_count, 2)
    self.assertEqual(self.ai_sql("SELECT state,version FROM llm_response ORDER BY id"),
                     [("failed", 1), ("ready", 2)])

  async def test_K05_stale(self):
    model = self.enable_analysis()
    for n, (change, expected) in enumerate([
      ("UPDATE record SET edited_utc='new'", "stale"),
      ("UPDATE record SET source_state='pending'", "cancelled"),
      ("UPDATE llm_setting SET enabled=0", "cancelled"),
    ], 1):
      async def during(*args):
        self.ai_sql(change)
        return analysis.Analysis("舊回答", ("舊詞",))
      model.side_effect = during
      self.progress.id += 1
      await self.post("ideas", n, "舊內容")
      await asyncio.gather(*self.client.ai.tasks)
      self.assertEqual(self.ai_sql("SELECT state,answer FROM llm_response ORDER BY id DESC LIMIT 1"),
                       [(expected, None)])
    self.assertFalse(self.ai_sql("SELECT * FROM tag"))

  async def test_K05_delivery(self):
    model = self.enable_analysis()
    model.return_value = analysis.Analysis("合成回答")
    self.progress.edit.side_effect = OSError("合成傳送失敗")
    await self.post("study", 1, "合成")
    await asyncio.gather(*self.client.ai.tasks)
    self.assertEqual(self.ai_sql("SELECT state,error_code,answer FROM llm_response"),
                     [("failed", "delivery", "合成回答")])
    self.progress.id += 1
    self.progress.edit.side_effect = None
    await self.post("study", 2, "AI重試 1")
    await asyncio.gather(*self.client.ai.tasks)
    self.assertEqual(self.ai_sql("SELECT state,error_code FROM llm_response WHERE version=2"),
                     [("ready", None)])

  async def test_K05_restart(self):
    model = self.enable_analysis()
    started = asyncio.Event()
    async def block(*args):
      started.set()
      await asyncio.Event().wait()
    model.side_effect = block
    await self.post("study", 1, "合成")
    await asyncio.wait_for(started.wait(), 3)
    await self.client.ai.close()
    self.assertEqual(self.client.ai.recover(), 0)
    self.assertEqual(self.ai_sql("SELECT state,error_code FROM llm_response"),
                     [("failed", "interrupted")])
    self.progress.edit.assert_not_awaited()

  async def press(self, label, message_id, user):
    interaction = SimpleNamespace(client=self.client, user=user, guild_id=self.guild.id,
                                  channel=self.channel, channel_id=self.channel.id,
                                  message=SimpleNamespace(id=message_id), response=AsyncMock())
    button = next(b for b in ReminderView().children if b.label == label)
    await button.callback(interaction)
    return interaction.response.send_message.await_args.args[0]

  async def new_rule(self, spec, subject="汽車"):
    result = await self.post("admin", 900, f"新增規則 {subject} {spec}")
    confirm = re.search(r"確認規則 [a-f0-9]+", result)[0]
    self.assertIn("已新增", await self.post("admin", 901, confirm))

  async def edit_life(self, message, content, author=None):
    self.now += timedelta(seconds=1)
    self.channel.id = self.s.channels["life"]
    event = SimpleNamespace(guild_id=self.guild.id, channel_id=self.channel.id, message_id=message,
                            data={"content": content, "edited_timestamp": self.now.isoformat(),
                                  "author": {"id": str(author or self.owner.id)}})
    with patch.object(self.client, "get_channel", return_value=self.channel):
      await self.client.on_raw_message_edit(event)

  async def remove_life(self, message):
    event = SimpleNamespace(guild_id=self.guild.id, channel_id=self.s.channels["life"], message_id=message)
    await self.client.on_raw_message_delete(event)

  async def test_L12_fitness_edit_keep_delete(self):
    await self.new_rule("舉啞鈴 每天", "健身")
    await self.post("life", 11, "健身 舉啞鈴完成")
    await self.edit_life(11, "今天休息", author=998)
    self.assertIn("今天已完成", await self.post("search", 12, "健身狀態"))
    await self.edit_life(11, "今天休息")
    self.assertIn("今天尚未完成", await self.post("search", 13, "健身狀態"))
    self.assertIn("未記錄完成", await self.post("admin", 14, "預覽 週報"))
    await self.edit_life(11, "健身 舉啞鈴完成")
    await self.remove_life(11)
    self.assertIn("今天已完成", await self.post("search", 15, "健身狀態"))
    self.assertIn("已保留", await self.post("admin", 16, "保留 1"))
    self.assertFalse(await self.scan_life(17))
    self.now += timedelta(days=1)
    await self.post("life", 18, "健身 舉啞鈴完成")
    await self.remove_life(18)
    self.assertIn("已刪除", await self.post("admin", 19, "確認刪除 2"))
    self.assertIn("今天尚未完成", await self.post("search", 20, "健身狀態"))
    self.assertIn("今天尚未完成", await self.scan_life(21))
    self.assertIn("找不到", await self.post("search", 22, "原文 2"))

  async def test_L12_recompute_mileage_and_cancel_snooze(self):
    await self.new_rule("保養 每5000公里")
    await self.post("life", 11, "保養 140000")
    await self.post("life", 12, "汽車里程 144000")
    await self.post("life", 13, "這個月又跑了1000")
    self.assertIn("已到期", await self.scan_life(14))
    self.action(14, "延後")
    await self.edit_life(12, "汽車里程 142000")
    self.assertIn("143,000 公里", await self.post("search", 15, "汽車狀態"))
    self.assertIn("失效", self.action(14, "完成", "145000"))
    self.now += timedelta(days=1)
    self.assertFalse(await self.scan_life(16))
    await self.remove_life(12)
    await self.post("admin", 17, "確認刪除 2")
    self.assertIn("141,000 公里", await self.post("search", 18, "汽車狀態"))
    await self.edit_life(11, "保養 139000")
    answer = await self.post("search", 19, "汽車狀態")
    self.assertIn("140,000 公里", answer)
    self.assertIn("144,000 公里", answer)
    await self.remove_life(11)
    self.assertIn("補報", await self.post("admin", 20, "確認刪除 1"))
    self.assertIn("尚無回報", await self.post("search", 21, "汽車狀態"))
    self.assertIn("又跑了1000", await self.post("search", 22, "原文 3"))

  async def test_L12_preserve_later_absolute_reading(self):
    await self.new_rule("保養 每5000公里")
    await self.post("life", 11, "保養 140000")
    await self.post("life", 12, "又跑了1000")
    await self.post("life", 13, "里程 142000")
    await self.edit_life(11, "保養 141500")
    self.assertIn("補報", self.channel.send.await_args.args[0])
    self.assertIn("又跑了1000", await self.post("search", 14, "原文 2"))
    await self.edit_life(11, "保養 143000")
    answer = await self.post("search", 15, "汽車狀態")
    self.assertIn("142,000 公里", answer)
    self.assertIn("待補資料", answer)
    self.assertNotIn("143,000", answer)

  async def test_L12_channel_delete_cancels_pending(self):
    await self.post("admin", 1, "啟用追蹤 工作 1天")
    await self.post("work", 2, "等待回覆 合成案例")
    await self.client.on_raw_message_delete(SimpleNamespace(guild_id=self.guild.id,
      channel_id=self.s.channels["work"], message_id=2))
    await self.post("admin", 3, "確認刪除 1")
    self.now += timedelta(days=2)
    self.assertFalse(await self.scan_life(4))
    self.assertNotIn("合成案例", await self.post("admin", 5, "查看追蹤"))

  async def test_L12_v10_restore_without_redelivery(self):
    await self.new_rule("舉啞鈴 每天", "健身")
    await self.post("admin", 1, "啟用追蹤 學習 0天")
    await self.post("admin", 2, "設定報表 每日總覽 07:30")
    self.assertIn("舉啞鈴", await self.scan_life(10))
    self.assertIn("舉啞鈴", await self.report_scan())
    await self.post("study", 3, "複習 深蹲")
    self.assertIn("深蹲", await self.scan_life(11))
    self.assertIn("成功", await self.post("admin", 4, "備份"))
    batch = next(self.s.backup_dir.iterdir())
    folder, counts = restore(self.s, batch, self.root / "isolated")
    for table in ("life_notice", "life_rule", "report_delivery", "channel_rule", "channel_item"):
      self.assertEqual(counts[table], 1, table)
    self.client = await self.start(replace(self.s, data_dir=folder))
    self.assertFalse(await self.report_scan())
    self.assertFalse(await self.scan_life(12))
    self.assertIn("已完成", await self.tracking_button(11))
    self.assertIn("今天已完成", self.action(10, "完成"))
    self.assertIn("07:30", await self.post("admin", 5, "查看報表"))
    self.assertIn("今天已完成", await self.post("search", 6, "健身狀態"))
    self.client = await self.start(self.s)
    self.assertIn("今天尚未完成", await self.post("search", 7, "健身狀態"))
    self.network.assert_not_called()

  async def test_L12_permission_rejection(self):
    await self.new_rule("舉啞鈴 每天", "健身")
    self.channel.overwrites = {}
    self.assertFalse(await self.scan_life(11))
    self.assertFalse(await self.report_scan())
    self.assertFalse(await self.post("admin", 12, "暫停規則 1"))
    self.assertFalse(await self.post("search", 13, "健身狀態"))
    for source in (replace(self.client.admin_source, user_id=998),
                   replace(self.client.admin_source, guild_id=999),
                   self.client.reminder_source):
      self.assertIn("無法", await self.client.manage_records(source, "啟用追蹤 工作 0天"))
    self.assertIn("啟用", await self.client.manage_records(self.client.admin_source, "查看規則"))

  async def report_scan(self):
    self.channel.id = self.s.channels["reminders"]
    self.channel.send.reset_mock()
    with patch.object(self.client, "get_channel", return_value=self.channel):
      await self.client.dispatch_reports()
    return "\n".join(c.args[0] for c in self.channel.send.await_args_list)

  async def tracking_button(self, number, later=False, stranger=False):
    user = SimpleNamespace(id=998, bot=False) if stranger else self.owner
    interaction = SimpleNamespace(client=self.client, user=user, guild_id=self.guild.id,
                                  channel=self.channel, channel_id=self.channel.id,
                                  message=SimpleNamespace(id=number), response=AsyncMock())
    await TrackingView().children[int(later)].callback(interaction)
    return interaction.response.send_message.await_args.args[0]

  async def test_L11_four_sources_opt_in(self):
    cases = [("work", "工作", "等待回覆"), ("study", "學習", "複習"),
             ("ideas", "想法", "回顧"), ("favorites", "收藏", "未讀")]
    for index, (key, name, prefix) in enumerate(cases, 1):
      with self.subTest(channel=name):
        base = index * 100
        text = f"{prefix} 健身筆記{index}"
        self.assertNotIn("已追蹤", await self.post(key, base, text))
        self.assertIn("已啟用", await self.post("admin", 90, f"啟用追蹤 #{name} 0天"))
        self.assertNotIn("已追蹤", await self.post(key, base, text))
        self.assertNotIn("已追蹤", await self.post(key, base+1, "一般筆記 " + text))
        self.assertNotIn("已追蹤", await self.post(key, base+2, cases[index % 4][2] + " 其他"))
        self.assertIn("已追蹤", await self.post(key, base+3, text))
        self.assertNotIn("已追蹤", await self.post(key, base+3, text))
        self.assertIn(text, await self.scan_life(base+4))
        self.assertIn("無法", await self.tracking_button(base+4, stranger=True))
        self.assertIn("已完成", await self.tracking_button(base+4))
        self.assertIn("失效", await self.tracking_button(base+4))
        self.assertIn("已停用", await self.post("admin", 91, f"停用追蹤 {name}"))
        self.assertNotIn("已追蹤", await self.post(key, base+5, text))
        self.assertIn("共 4 筆", await self.post("search", 92, f"健身筆記{index}"))
        self.assertFalse(await self.scan_life(base+6))

  async def test_L11_restart_delay_and_resume(self):
    await self.post("admin", 1, "啟用追蹤 學習 1天")
    await self.post("study", 2, "複習：深蹲姿勢")
    self.assertFalse(await self.scan_life(10))
    self.client = await self.start(self.s)
    await self.post("admin", 3, "停用追蹤 學習")
    self.now += timedelta(days=1)
    self.assertFalse(await self.scan_life(11))
    await self.post("admin", 4, "啟用追蹤 學習 1天")
    self.assertIn("深蹲姿勢", await self.scan_life(12))
    self.assertIn("延後", await self.tracking_button(12, later=True))
    self.assertFalse(await self.scan_life(13))
    self.now += timedelta(days=1)
    self.assertIn("深蹲姿勢", await self.scan_life(14))
    self.assertIn("已完成", await self.post("admin", 5, "完成追蹤 1"))
    self.assertIn("深蹲姿勢", await self.post("search", 6, "原文 1"))

  async def test_L11_overdue_read_only(self):
    await self.post("todos", 1, "整理健身清單")
    await self.post("todos", 2, "1")
    self.now += timedelta(days=2)
    self.assertNotIn("整理健身清單", await self.post("admin", 3, "預覽 每日總覽"))
    await self.post("admin", 4, "啟用追蹤 待辦")
    self.assertIn("整理健身清單", await self.post("admin", 5, "預覽 每日總覽"))
    self.assertIn("整理健身清單", await self.scan_life(30))
    self.assertIn("整理健身清單", await self.report_scan())
    self.assertIn("完成", await self.press("OK", 30, self.owner))
    self.assertNotIn("整理健身清單", await self.post("admin", 6, "預覽 每日總覽"))
    self.assertIn("停用", await self.post("admin", 7, "停用追蹤 待辦"))

  async def test_L11_unknown_and_retry(self):
    await self.post("admin", 1, "啟用追蹤 工作 0天")
    await self.post("work", 2, "等待回覆 A 專案")
    self.channel.send.side_effect = TimeoutError
    await self.scan_life(31)
    self.channel.send.side_effect = None
    self.assertFalse(await self.scan_life(32))
    self.assertIn("待核對", await self.post("admin", 3, "查看追蹤"))
    self.assertIn("已安排", await self.post("admin", 4, "重試追蹤 1"))
    self.assertIn("A 專案", await self.scan_life(33))

  async def test_L11_edit_remove_prefix(self):
    await self.post("admin", 1, "啟用追蹤 工作 0天")
    await self.post("work", 2, "等待回覆 A 專案")
    event = SimpleNamespace(guild_id=self.guild.id, channel_id=self.channel.id, message_id=2,
                            data={"content": "A 專案已結案", "edited_timestamp": self.now.isoformat()})
    await self.client.on_raw_message_edit(event)
    self.assertFalse(await self.scan_life(34))
    self.assertNotIn("A 專案", await self.post("admin", 3, "查看追蹤"))
    self.assertIn("已結案", await self.post("search", 4, "原文 1"))

  async def test_L10_daily_preview_fitness_and_empty(self):
    self.now = self.now.replace(hour=7, minute=59)
    await self.new_rule("舉啞鈴 每天", "健身")
    self.assertFalse(await self.report_scan())
    path = self.s.data_dir / "dcbot.sqlite3"
    before = path.read_bytes()
    preview = await self.post("admin", 1, "預覽 每日總覽")
    self.assertIn("健身／舉啞鈴｜今天尚未完成", preview)
    self.assertEqual(before, path.read_bytes())
    self.now += timedelta(minutes=1)
    self.assertIn("健身／舉啞鈴", await self.report_scan())
    self.client = await self.start(self.s)
    self.assertFalse(await self.report_scan())
    self.now += timedelta(days=1)
    await self.post("life", 2, "健身 舉啞鈴完成")
    self.assertIn("略過", await self.post("admin", 3, "預覽 每日總覽"))
    self.assertFalse(await self.report_scan())

  async def test_L10_sunday_fitness_and_schedule(self):
    await self.new_rule("舉啞鈴 每1天", "健身")
    await self.post("life", 1, "健身 舉啞鈴完成")
    await self.post("life", 2, "健身 舉啞鈴完成")
    self.assertIn("24 小時", await self.post("admin", 3, "設定報表 週報 24:01"))
    self.assertIn("已設定", await self.post("admin", 4, "設定報表 週報 19:30"))
    self.client = await self.start(self.s)
    self.assertIn("每週日 19:30", await self.post("admin", 5, "查看報表"))
    self.now = self.now.replace(day=27, hour=19, minute=29)
    self.assertNotIn("週報", await self.report_scan())
    self.now += timedelta(minutes=1)
    answer = await self.report_scan()
    for part in ("2026-12-21 至 2026-12-27 19:30", "完成 1/3 天",
                 "2 天未記錄完成", "2026-12-28 至 2027-01-03"):
      self.assertIn(part, answer)
    self.assertFalse(await self.report_scan())

  async def test_L10_january_and_permissions(self):
    await self.new_rule("舉啞鈴 每天", "健身")
    await self.new_rule("驗車 每年1月")
    await self.post("life", 1, "健身 舉啞鈴完成")
    self.now = self.now.replace(year=2027, month=1, day=1, hour=8)
    await self.post("life", 2, "健身 舉啞鈴完成")
    permissions = self.channel.overwrites
    self.channel.overwrites = {}
    self.assertFalse(await self.report_scan())
    self.assertFalse(await self.post("admin", 3, "預覽 月報"))
    self.channel.overwrites = permissions
    answer = await self.report_scan()
    for part in ("月報｜2026-12-01 至 2026-12-31", "完成合計 1 次",
                 "完成 1/7 天", "汽車／驗車｜2027-01-01"):
      self.assertIn(part, answer)
    self.assertFalse(await self.report_scan())

  async def test_L10_stock_early_and_timeout(self):
    await self.new_rule("保養 每5000公里")
    await self.new_rule("補貨 剩餘低於3包", "衛生紙")
    await self.post("life", 1, "汽車保養 140000")
    await self.post("life", 2, "汽車里程 144500")
    await self.post("life", 3, "衛生紙剩2包")
    preview = await self.post("admin", 4, "預覽 每日總覽")
    for part in ("即將到期", "剩餘 500 公里", "需補貨", "衛生紙／補貨"):
      self.assertIn(part, preview)
    self.channel.send.side_effect = TimeoutError
    await self.report_scan()
    self.channel.send.side_effect = None
    self.client = await self.start(self.s)
    self.assertFalse(await self.report_scan())

  async def test_L09_daily_fitness_read_only(self):
    await self.new_rule("舉啞鈴 每天", "健身")
    path = self.s.data_dir / "dcbot.sqlite3"
    before = path.read_bytes()
    answer = await self.post("search", 100, "健身狀態")
    self.assertIn("今天尚未完成", answer)
    self.assertIn("健身 舉啞鈴完成", answer)
    self.assertEqual(before, path.read_bytes())
    await self.post("life", 101, "健身 舉啞鈴完成")
    answer = await self.post("search", 102, "健身 狀態")
    self.assertIn("今天已完成", answer)
    self.assertIn("下次 2026-12-26", answer)
    self.assertIn("原文 1", answer)
    self.assertIn("健身 舉啞鈴完成", await self.post("search", 103, "原文 1"))
    self.assertFalse(await self.scan_life(104))
    self.now += timedelta(days=1)
    self.assertIn("今天尚未完成", await self.post("search", 105, "健身狀態"))
    await self.scan_life(106)
    self.action(106, "延後")
    self.assertIn("延後至", await self.post("search", 107, "健身狀態"))
    await self.post("admin", 108, "暫停規則 1")
    self.assertIn("已暫停", await self.post("search", 109, "健身狀態"))

  async def test_L09_A06_mileage_and_reset(self):
    await self.new_rule("輪胎對調 每10000公里")
    await self.new_rule("保養 每5000公里")
    await self.new_rule("保養 每5000公里", "乙車")
    await self.post("life", 1, "乙車保養 30000")
    await self.post("life", 2, "汽車輪胎對調 140000")
    await self.post("life", 3, "汽車里程 146000")
    answer = await self.post("search", 4, "汽車狀態")
    self.assertNotIn("30,000", answer)
    for part in ("輪胎對調 140,000 公里 #2", "146,000 公里 #3", "下次 150,000 公里",
                 "剩餘 4,000 公里", "請補登上次保養"):
      self.assertIn(part, answer)
    self.assertIn("汽車輪胎對調 140000", await self.post("search", 5, "原文 2"))
    await self.post("life", 6, "汽車里程 149500")
    self.assertIn("即將到期", await self.post("search", 7, "汽車狀態"))
    await self.post("life", 8, "汽車里程 150100")
    self.assertIn("已超過 100 公里", await self.post("search", 9, "汽車狀態"))
    proposal = await self.post("admin", 10, "新增規則 汽車 更換輪胎 重設輪胎對調")
    await self.post("admin", 11, re.search(r"確認規則 [a-f0-9]+", proposal)[0])
    await self.post("life", 12, "汽車換胎 151000")
    answer = await self.post("search", 13, "汽車狀態")
    for part in ("上次完成", "140,000 公里 #2", "重設起點", "151,000 公里", "161,000 公里"):
      self.assertIn(part, answer)

  async def test_L09_literal_search_and_calendar(self):
    await self.new_rule("驗車 每年5,11月")
    await self.post("life", 1, "汽車狀態與設備狀態")
    self.assertIn("共 1 筆", await self.post("search", 2, "設備狀態"))
    self.assertIn("共 1 筆", await self.post("search", 3, "搜尋 汽車狀態"))
    self.assertIn("下次 2027-05-01", await self.post("search", 4, "汽車狀態"))
    self.now = self.now.replace(year=2027, month=5, day=3)
    self.assertIn("已超過 2 天", await self.post("search", 5, "汽車狀態"))
    self.channel.overwrites = {}
    self.assertEqual(await self.post("search", 6, "汽車狀態"), "")

  async def test_daily_fitness_existing_rule(self):
    from contextlib import closing
    from dcbot.storage import open_database
    # 模擬舊版 #005 的原始設定，不重建規則。
    with closing(open_database(self.s.data_dir / "dcbot.sqlite3")) as db, db:
      db.execute("""INSERT INTO life_rule(id,subject,name,starts,definition)
                    VALUES(5,'健身','舉啞鈴','2026-12-20',?)""",
                 ('{"conditions":[{"kind":"days","amount":1,"anchor":"舉啞鈴","months":[]}],'
                  '"mode":"any","resets":[],"early_days":7,"repeat_days":3}',))
    answer = await self.post("admin", 1, "測試規則 005")
    self.assertIn("今天尚未完成", answer)
    self.assertIn("健身 舉啞鈴完成", answer)
    for unwanted in ("缺少起算", "提前7天", "每3天催辦"):
      self.assertNotIn(unwanted, answer)
    self.assertIn("今天尚未完成", await self.scan_life(101))
    self.assertIn("今天已送出提醒", await self.post("admin", 11, "測試規則 005"))
    self.client = await self.start(self.s)
    self.assertFalse(await self.scan_life(102))
    self.assertIn("今天已完成", await self.post("life", 2, "健身 舉啞鈴完成"))
    self.assertIn("下次 2026-12-26", await self.post("admin", 3, "測試規則 005"))
    self.assertFalse(await self.scan_life(103))
    self.now += timedelta(days=1)
    self.assertIn("今天尚未完成", await self.scan_life(104))
    self.assertIn("失效", self.action(101, "完成"))
    self.assertIn("明天再提醒", self.action(104, "完成"))
    self.assertFalse(await self.scan_life(105))
    self.now += timedelta(days=1)
    self.assertIn("舉啞鈴", await self.scan_life(106))
    self.now += timedelta(days=1)
    self.assertIn("舉啞鈴", await self.scan_life(107))

  async def test_daily_fitness_create_delay(self):
    for index, spec in enumerate(("每1天", "每天", "每日"), 1):
      proposal = await self.post("admin", 1, f"新增規則 健身 舉啞鈴{index} {spec}")
      token = re.search(r"確認規則 [a-f0-9]+", proposal)[0]
      self.assertIn("今天開始", await self.post("admin", 2, token))
      self.assertIn("今天尚未完成", await self.scan_life(200+index))
      self.assertIn("延後", self.action(200+index, "延後"))
      self.assertIn("已延後至", await self.post("admin", 12, f"測試規則 {index}"))
      self.now += timedelta(hours=12)
      self.assertFalse(await self.scan_life(210+index))
      self.now += timedelta(hours=12)
      self.assertIn("今天尚未完成", await self.scan_life(220+index))
      await self.post("admin", 3, f"暫停規則 {index}")

  async def scan_life(self, number):
    self.channel.id = self.s.channels["reminders"]
    self.channel.send.reset_mock()
    self.channel.send.return_value = SimpleNamespace(id=number)
    with patch.object(self.client, "get_channel", return_value=self.channel):
      await self.client.dispatch_due()
    self.assertLessEqual(self.channel.send.await_count, 1)
    return "".join(c.args[0] for c in self.channel.send.await_args_list)

  def action(self, number, action, value=None):
    return life_notices.act(self.client.records, self.client.reminder_source,
                            number, action, self.now, value)

  async def test_L07_A05_distance_restart_and_modal(self):
    await self.new_rule("保養 每5000公里")
    await self.post("life", 1, "汽車保養 140000")
    await self.post("life", 2, "汽車里程 144499")
    self.assertFalse(await self.scan_life(10))
    await self.post("life", 3, "汽車里程 144500")
    self.assertIn("剩餘 500", await self.scan_life(11))
    self.client = await self.start(self.s)
    await self.post("life", 4, "汽車里程 144800")
    self.assertFalse(await self.scan_life(12))
    await self.post("life", 5, "汽車里程 145000")
    self.assertIn("已到期", await self.scan_life(13))
    await self.post("life", 5, "汽車里程 145000")
    self.assertFalse(await self.scan_life(14))
    self.assertIn("失效", self.action(11, "完成", "145000"))
    self.assertIn("145,000", self.action(13, "查看"))
    button = LifeView().children[0]
    interaction = SimpleNamespace(client=self.client, user=self.owner, guild_id=self.guild.id,
                                  channel=self.channel, channel_id=self.channel.id,
                                  message=SimpleNamespace(id=13), response=AsyncMock())
    await button.callback(interaction)
    modal = interaction.response.send_modal.await_args.args[0]
    self.assertIn("不符", self.action(13, "完成", "140000"))
    modal.reading._value = "145,200"
    await modal.on_submit(interaction)
    self.assertIn("已記錄", interaction.response.send_message.await_args.args[0])
    self.assertIn("失效", self.action(13, "完成", "145200"))
    self.assertIn("150200", await self.post("admin", 9, "測試規則 1"))
    self.assertFalse(await self.scan_life(15))

  async def test_L07_combined_snooze_repeat_and_pause(self):
    await self.new_rule("保養 每5000公里或每6個月")
    await self.post("life", 1, "保養 140000")
    self.now = self.now.replace(year=2027, month=6)
    await self.post("life", 2, "里程 145100")
    self.assertIn("已超過 100", await self.scan_life(20))
    self.assertIn("延後", self.action(20, "延後"))
    self.now += timedelta(hours=23)
    self.assertFalse(await self.scan_life(21))
    self.now += timedelta(hours=1)
    self.assertIn("已到期", await self.scan_life(22))
    self.now += timedelta(days=2)
    self.assertFalse(await self.scan_life(23))
    self.now += timedelta(days=1)
    self.assertIn("已到期", await self.scan_life(24))
    await self.post("admin", 5, "暫停規則 1")
    self.now += timedelta(days=4)
    self.assertFalse(await self.scan_life(25))
    self.assertIn("失效", self.action(24, "完成", "145100"))
    await self.post("life", 6, "汽車保養 145100")
    await self.post("admin", 7, "啟用規則 1")
    self.assertFalse(await self.scan_life(26))

  async def test_L08_calendar_no_input(self):
    self.now = self.now.replace(month=4, day=23)
    await self.new_rule("驗車 每年5月,11月")
    self.assertFalse(await self.scan_life(30))
    self.now += timedelta(days=1)
    self.assertIn("即將到期", await self.scan_life(31))
    self.now += timedelta(days=7)
    self.assertIn("已到期", await self.scan_life(32))
    await self.post("life", 1, "汽車驗車完成 142000")
    self.assertFalse(await self.scan_life(33))
    self.now = self.now.replace(month=11)
    self.assertIn("已到期", await self.scan_life(34))
    self.assertIn("已記錄", self.action(34, "完成", "150000"))
    self.assertIn("2027-05-01", await self.post("admin", 10, "測試規則 1"))

  async def test_L08_early_completion_crosses_month(self):
    self.now = self.now.replace(month=4, day=28)
    await self.new_rule("驗車 每年5月,11月")
    self.assertIn("即將到期", await self.scan_life(35))
    self.assertIn("已記錄", self.action(35, "完成", "140000"))
    self.now += timedelta(days=3)
    self.assertFalse(await self.scan_life(36))
    self.assertIn("2026-11-01", await self.post("admin", 11, "測試規則 1"))

  async def test_L07_uncertain_send_and_authorization(self):
    await self.new_rule("里程 30天未更新提醒")
    self.now += timedelta(days=30)
    self.channel.send.side_effect = TimeoutError
    await self.scan_life(40)
    self.channel.send.side_effect = None
    self.client = await self.start(self.s)
    self.assertFalse(await self.scan_life(41))
    self.assertIn("#1", await self.post("admin", 4, "核對生活提醒"))
    self.assertIn("已核對", await self.post("admin", 5, "核對生活提醒 1 未送達"))
    self.assertIn("請更新里程", await self.scan_life(42))
    stranger = SimpleNamespace(id=998, bot=False)
    interaction = SimpleNamespace(client=self.client, user=stranger, guild_id=self.guild.id,
                                  channel=self.channel, channel_id=self.channel.id,
                                  message=SimpleNamespace(id=42), response=AsyncMock())
    await LifeView().children[0].callback(interaction)
    self.assertIn("無法", interaction.response.send_message.await_args.args[0])
    self.assertIn("已記錄", self.action(42, "完成", "140000"))
    self.assertFalse(await self.scan_life(43))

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
