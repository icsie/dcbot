"""Discord 事件入口與本機收存狀態。"""

import asyncio
from datetime import datetime
import aiohttp
import discord
from discord.ext import tasks
from .todos import Todos
from .changes import Changes
from .health import Health

from .config import Settings
from .routing import Purpose, Router, Source
from .records import Records
from .search import Search


def private_channel(channel, source, bot_id):
  if not isinstance(channel, discord.TextChannel):
    return False
  rules = {target.id: rule.view_channel for target, rule in channel.overwrites.items()}
  return (rules.get(source.guild_id) is False and rules.get(source.user_id) is True
          and all(key in (source.user_id, bot_id) for key, allow in rules.items() if allow))


async def handle_action(interaction, message_id, action):
  client = interaction.client
  if not client.authorized_reminder(interaction):
    await interaction.response.send_message("無法操作此提醒。", ephemeral=True)
    return
  result = await asyncio.to_thread(client.todos.act, client.reminder_source, message_id, action)
  await interaction.response.send_message(result, ephemeral=True)


class DelayModal(discord.ui.Modal, title="自訂延後"):
  value = discord.ui.TextInput(label="天數或 YYYY-MM-DD HH:MM", max_length=16)

  def __init__(self, message_id):
    super().__init__()
    self.message_id = message_id

  async def on_submit(self, interaction):
    await handle_action(interaction, self.message_id, self.value.value.strip())


class ReminderView(discord.ui.View):
  def __init__(self):
    super().__init__(timeout=None)

  @discord.ui.button(label="OK", custom_id="todo:done", style=discord.ButtonStyle.success)
  async def done(self, interaction, button):
    await handle_action(interaction, interaction.message.id, "OK")

  @discord.ui.button(label="明天", custom_id="todo:tomorrow")
  async def tomorrow(self, interaction, button):
    await handle_action(interaction, interaction.message.id, "1")

  @discord.ui.button(label="下週", custom_id="todo:week")
  async def week(self, interaction, button):
    await handle_action(interaction, interaction.message.id, "7")

  @discord.ui.button(label="自訂", custom_id="todo:custom")
  async def custom(self, interaction, button):
    if interaction.client.authorized_reminder(interaction):
      await interaction.response.send_modal(DelayModal(interaction.message.id))
    else:
      await interaction.response.send_message("無法操作此提醒。", ephemeral=True)


class RecordClient(discord.Client):
  def __init__(self, settings: Settings):
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.message_content = True
    super().__init__(intents=intents, max_messages=None)
    self.router = Router(settings.owner_id, settings.guild_id, settings.channels)
    self.records = Records(settings.data_dir, self.router)
    self.search = Search(self.records)
    self.changes = Changes(self.records)
    self.health = Health(settings)
    self.reminder_unavailable = False
    self.backup_lock = asyncio.Lock()
    self.admin_source = Source(settings.owner_id, settings.guild_id,
                               settings.channels["admin"], False, False)
    self.delivery_lock = asyncio.Lock()
    self.write_lock = asyncio.Lock()
    self.todos = Todos(settings)
    self.reminder_source = Source(settings.owner_id, settings.guild_id,
                                  settings.channels["reminders"], False, False)

  def authorized_reminder(self, interaction):
    source = self.reminder_source
    return (interaction.user.id == source.user_id and interaction.guild_id == source.guild_id
            and interaction.channel_id == source.channel_id and not interaction.user.bot
            and private_channel(interaction.channel, source, self.user.id))

  async def setup_hook(self):
    self.add_view(ReminderView())
    self.scan.start()
    self.daily.start()

  async def close(self):
    self.scan.stop()
    self.daily.stop()
    await super().close()

  async def backup(self, automatic=False):
    async with self.backup_lock, self.records.lock:
      return await asyncio.to_thread(self.health.backup, automatic)

  @tasks.loop(minutes=1)
  async def daily(self):
    if not self.is_ready():
      return
    try:
      result = await self.backup(True)
      if result and "備份失敗" in result:
        channel = self.get_channel(self.admin_source.channel_id)
        if private_channel(channel, self.admin_source, self.user.id) and channel.guild.id == self.admin_source.guild_id:
          await self.reply_private(channel, self.admin_source, result)
    except Exception as error:
      await asyncio.to_thread(self.health.error, "備份排程", type(error).__name__)

  @tasks.loop(seconds=30)
  async def scan(self):
    if not self.is_ready():
      return
    try:
      self.health.last_scan = self.health.clock().isoformat(timespec="seconds")
      async with self.delivery_lock:
        await self.dispatch_due()
    except Exception as error:
      await asyncio.to_thread(self.health.error, "提醒掃描", type(error).__name__)

  async def dispatch_due(self):
    source = self.reminder_source
    channel = self.get_channel(source.channel_id)
    if not private_channel(channel, source, self.user.id) or channel.guild.id != source.guild_id:
      if not self.reminder_unavailable:
        await asyncio.to_thread(self.health.error, "提醒", "頻道不可用或權限不符，已暫停發送")
      self.reminder_unavailable = True
      return
    self.reminder_unavailable = False
    while private_channel(channel, source, self.user.id):
      job = await asyncio.to_thread(self.todos.claim, source)
      if not job:
        break
      ticket, text = job
      try:
        sent = await channel.send(text, view=ReminderView(), suppress_embeds=True,
                                  allowed_mentions=discord.AllowedMentions.none())
      except Exception as error:
        code = "forbidden" if isinstance(error, discord.Forbidden) else type(error).__name__
        await asyncio.to_thread(self.todos.settle, source, ticket, None, code)
        await asyncio.to_thread(self.health.error, "提醒", f"通知 #{ticket} {code}")
      else:
        await asyncio.to_thread(self.todos.settle, source, ticket, sent.id)

  async def reply_private(self, channel, source, text):
    for start in range(0, len(text), 900):
      if not private_channel(channel, source, self.user.id):
        return
      await channel.send(text[start:start+900], allowed_mentions=discord.AllowedMentions.none(),
                         suppress_embeds=True)

  async def on_ready(self):
    print("Discord 已連線，等待指定頻道的訊息。")
    async with self.records.lock:
      if await asyncio.to_thread(self.changes.cleanup, self.admin_source):
        print("仍有附件未清理，請在管理頻道輸入「重試清理」。")

  def event_source(self, event):
    source = Source(self.router.owner_id, event.guild_id, event.channel_id, False, False)
    return source if self.router.resolve(source) else None

  async def on_raw_message_edit(self, event):
    source = self.event_source(event)
    data = event.data
    if not source or "content" not in data or not data.get("edited_timestamp"):
      return
    author = data.get("author", {})
    if (author.get("bot") or data.get("webhook_id") or
        str(author.get("id", source.user_id)) != str(source.user_id)):
      return
    async with self.records.lock:
      await asyncio.to_thread(self.changes.edit, source, event.message_id,
                              data["content"], datetime.fromisoformat(data["edited_timestamp"]))

  async def on_raw_message_delete(self, event):
    await self.mark_missing(event, [event.message_id])

  async def on_raw_bulk_message_delete(self, event):
    await self.mark_missing(event, event.message_ids)

  async def mark_missing(self, event, ids):
    source = self.event_source(event)
    if not source:
      return
    async with self.records.lock:
      pending = await asyncio.to_thread(self.changes.missing, source, ids)
    if not pending:
      return
    channel = self.get_channel(self.admin_source.channel_id)
    if (not self.user or not private_channel(channel, self.admin_source, self.user.id)
        or channel.guild.id != source.guild_id):
      print("刪除要求已保留，請檢查管理頻道權限。")
      return
    numbers = "、".join(f"#{n}" for n in pending)
    await self.reply_private(channel, self.admin_source,
      f"Discord 原訊息已刪除，地端記錄 {numbers} 仍保留。請先在查詢頻道用「原文 編號」核對。"
      "在此輸入「保留 編號」或「確認刪除 編號」。確認後會清除附件、標籤、待辦與歷史。")

  async def manage_records(self, source, text):
    route = self.router.resolve(source)
    if not route or route.purpose != Purpose.ADMIN:
      return "無法操作。"
    if text == "備份":
      return await self.backup()
    if text in ("狀態", "事件") or text.startswith("事件 "):
      return await asyncio.to_thread(self.health.report, text)
    async with self.records.lock, self.delivery_lock:
      if text == "重試清理":
        remaining = await asyncio.to_thread(self.changes.cleanup, source)
        return f"待清理附件剩餘 {remaining} 個。"
      answer = await asyncio.to_thread(self.changes.manage, source, text)
      if text.startswith("確認刪除"):
        remaining = await asyncio.to_thread(self.changes.cleanup, source)
        if remaining:
          answer += f"尚有 {remaining} 個附件未清理，請輸入「重試清理」。"
      return answer

  async def on_message(self, message: discord.Message):
    source = Source(
      user_id=message.author.id,
      guild_id=message.guild.id if message.guild else None,
      channel_id=message.channel.id,
      is_bot=message.author.bot,
      is_webhook=message.webhook_id is not None,
    )
    route = self.router.resolve(source)
    if route is None:
      return
    print(f"已收到本人訊息：#{route.name} → {route.purpose.value}")
    private = self.user and private_channel(message.channel, source, self.user.id)
    if route.purpose == Purpose.ADMIN:
      if private:
        answer = await self.manage_records(source, message.content.strip())
        await self.reply_private(message.channel, source, answer)
      return
    if route.purpose in (Purpose.TODO, Purpose.REMINDER):
      if not private:
        print("待辦或提醒頻道權限不符，已停止處理。")
        return
      ref = message.reference.message_id if message.reference else None
      if route.purpose == Purpose.REMINDER:
        if ref and message.content.strip():
          answer = await asyncio.to_thread(self.todos.act, source, ref, "OK", message.content)
          await self.reply_private(message.channel, source, answer)
        return
      answer, task = await asyncio.to_thread(
        self.todos.command, source, message.id, message.content, ref,
      )
      if task and private_channel(message.channel, source, self.user.id):
        prompt = await message.channel.send(answer, allowed_mentions=discord.AllowedMentions.none())
        await asyncio.to_thread(self.todos.bind, source, task, prompt.id)
      elif answer:
        await self.reply_private(message.channel, source, answer)
      return
    if route.purpose == Purpose.SEARCH:
      if not private:
        print("查詢頻道未通過私人權限檢查，已停止查詢。")
        return
      async with self.write_lock:
        answer = await asyncio.to_thread(self.search.query, source, message.content)
      await self.reply_private(message.channel, source, answer)
      return
    if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION):
      return
    if not message.content and not message.attachments:
      return
    number, failures = await self.records.save(
      source, message.id, message.created_at, message.content, message.attachments,
    )
    if number is None:
      return
    if failures:
      await asyncio.to_thread(self.health.error, "附件", f"記錄 #{number} 未存妥序號 {failures}")
      print(f"記錄 #{number} 已建檔，未存妥的附件序號：{failures}")
    else:
      print(f"記錄 #{number} 已存妥。")
    if private:
      async with self.write_lock:
        hint = await asyncio.to_thread(self.search.hint, source, number)
      if failures:
        hint = f"附件未存妥：{failures}。" + (hint or "")
      if hint:
        await self.reply_private(message.channel, source, hint)

  async def on_error(self, event_method, *args, **kwargs):
    import sys
    await asyncio.to_thread(self.health.error, event_method, type(sys.exception()).__name__)


async def connect(settings: Settings):
  try:
    async with RecordClient(settings) as client:
      await client.start(settings.token)
  except discord.LoginFailure:
    raise SystemExit("Discord 登入失敗，請檢查 DISCORD_TOKEN。") from None
  except discord.PrivilegedIntentsRequired:
    raise SystemExit("請在 Discord Bot 設定中啟用 Message Content Intent。") from None
  except (discord.DiscordException, aiohttp.ClientError, OSError):
    raise SystemExit("Discord 連線失敗，請檢查網路與 Bot 設定。") from None
