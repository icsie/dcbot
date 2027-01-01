"""Discord 事件入口與本機收存狀態。"""

import asyncio
from weakref import WeakSet
import re
from datetime import datetime
from time import perf_counter
import aiohttp
import discord
from discord.ext import tasks
from .todos import Todos
from .changes import Changes
from .health import Health
from . import ai_queue, list_ui
from . import ai_admin, knowledge, knowledge_ui, study, insights, llm

from .config import Settings
from .routing import Purpose, Router, Source
from .rule_admin import RuleAdmin
from .life import capture
from . import channel_tracking, guide, life_notices, navigation, reports, slash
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


async def life_action(interaction, message, action, value=None):
  client = interaction.client
  if not client.authorized_reminder(interaction):
    await interaction.response.send_message("無法操作此提醒。", ephemeral=True)
    return
  async with client.delivery_lock:
    result = await asyncio.to_thread(life_notices.act, client.records, client.reminder_source,
                                     message, action, client.health.clock(), value)
  if isinstance(result, tuple):
    await interaction.response.send_modal(LifeReading(message, result[1]))
  else:
    await interaction.response.send_message(result, ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())


class LifeReading(discord.ui.Modal, title="完成生活事項"):
  def __init__(self, message, label):
    super().__init__()
    self.message = message
    self.reading = discord.ui.TextInput(label=label, max_length=11)
    self.add_item(self.reading)

  async def on_submit(self, interaction):
    await life_action(interaction, self.message, "完成", self.reading.value.strip())


class LifeView(discord.ui.View):
  def __init__(self):
    super().__init__(timeout=None)

  @discord.ui.button(label="完成", custom_id="life:done", style=discord.ButtonStyle.success)
  async def done(self, interaction, button):
    await life_action(interaction, interaction.message.id, "完成")

  @discord.ui.button(label="稍後提醒（24 小時）", custom_id="life:later")
  async def later(self, interaction, button):
    await life_action(interaction, interaction.message.id, "延後")

  @discord.ui.button(label="查看紀錄", custom_id="life:history")
  async def show(self, interaction, button):
    await life_action(interaction, interaction.message.id, "查看")


class TrackingView(discord.ui.View):
  def __init__(self):
    super().__init__(timeout=None)

  async def respond(self, interaction, later):
    client = interaction.client
    result = "無法操作。"
    if client.authorized_reminder(interaction):
      async with client.delivery_lock:
        result = await asyncio.to_thread(channel_tracking.act, client.records, client.reminder_source,
                                         interaction.message.id, client.health.clock(), later)
    await interaction.response.send_message(result, ephemeral=True)

  @discord.ui.button(label="完成追蹤", custom_id="tracking:done", style=discord.ButtonStyle.success)
  async def done(self, interaction, button):
    await self.respond(interaction, False)

  @discord.ui.button(label="明天再提醒", custom_id="tracking:later")
  async def later(self, interaction, button):
    await self.respond(interaction, True)


class RecordClient(discord.Client):
  def __init__(self, settings: Settings):
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.message_content = True
    super().__init__(intents=intents, max_messages=None)
    self.login_started = perf_counter()
    self.gateway_started = None
    self.command_sync = None
    self.router = Router(settings.owner_id, settings.guild_id, settings.channels)
    self.records = Records(settings.data_dir, self.router)
    self.search = Search(self.records, lambda: self.health.clock())
    self.changes = Changes(self.records, settings.timezone)
    self.health = Health(settings)
    self.reminder_unavailable = False
    self.backup_lock = asyncio.Lock()
    self.admin_source = Source(settings.owner_id, settings.guild_id,
                               settings.channels["admin"], False, False)
    self.ai = ai_queue.AnalysisQueue(self.records, self.admin_source, self.health)
    self.channels = settings.channels
    self.knowledge_lock = asyncio.Lock()
    self.open_listings = WeakSet()
    self.dialog_lock = asyncio.Lock()
    self.ai_confirmations = {}
    self.search_source = Source(settings.owner_id, settings.guild_id,
                                settings.channels["search"], False, False)
    self.todo_source = Source(settings.owner_id, settings.guild_id,
                              settings.channels["todos"], False, False)
    self.panel_lock = asyncio.Lock()
    self.tree = slash.create_tree(self)
    self.delivery_lock = asyncio.Lock()
    self.write_lock = asyncio.Lock()
    self.rule_admin = RuleAdmin(settings.data_dir / "dcbot.sqlite3", self.admin_source)
    self.timezone = settings.timezone
    self.todos = Todos(settings)
    self.reminder_source = Source(settings.owner_id, settings.guild_id,
                                  settings.channels["reminders"], False, False)

  def interaction_source(self, interaction):
    source = Source(interaction.user.id, interaction.guild_id, interaction.channel_id,
                    interaction.user.bot, False)
    if (self.user and self.router.resolve(source) and isinstance(interaction.channel, discord.TextChannel)
        and interaction.channel.id == source.channel_id
        and interaction.channel.guild.id == source.guild_id
        and private_channel(interaction.channel, source, self.user.id)):
      return source

  def authorized_reminder(self, interaction):
    source = self.reminder_source
    return (interaction.user.id == source.user_id and interaction.guild_id == source.guild_id
            and interaction.channel_id == source.channel_id and not interaction.user.bot
            and private_channel(interaction.channel, source, self.user.id))

  async def setup_hook(self):
    started = perf_counter()
    print(f"Discord 登入 {started-self.login_started:.2f} 秒，正在初始化本機服務。", flush=True)
    self.add_dynamic_items(knowledge_ui.Control)
    await asyncio.to_thread(self.ai.recover)
    self.add_view(navigation.panel(self))
    self.add_view(ReminderView())
    self.add_view(LifeView())
    self.add_view(TrackingView())
    self.scan.start()
    self.daily.start()
    self.gateway_started = perf_counter()
    print(f"本機初始化 {self.gateway_started-started:.2f} 秒，正在連線 Discord Gateway。", flush=True)
    self.command_sync = asyncio.create_task(self.sync_commands(), name="dcbot-slash-sync")

  async def sync_commands(self):
    await self.wait_until_ready()
    started = perf_counter()
    try:
      changed = await slash.register(self)
      if changed is not None:
        print(f"斜線指令背景同步 {perf_counter()-started:.2f} 秒，變更 {changed} 項。")
    except Exception as error:
      await asyncio.to_thread(self.health.error, "斜線指令", type(error).__name__)
      print("斜線指令背景同步失敗，仍可使用文字指令。")

  async def close(self):
    if self.command_sync is not None:
      self.command_sync.cancel()
      await asyncio.gather(self.command_sync,return_exceptions=True)
      self.command_sync = None
    await self.ai.close()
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
        await self.dispatch_reports()
    except Exception as error:
      await asyncio.to_thread(self.health.error, "提醒掃描", type(error).__name__)

  async def dispatch_reports(self):
    source = self.reminder_source
    channel = self.get_channel(source.channel_id)
    while (private_channel(channel, source, self.user.id)
           and channel.guild.id == source.guild_id):
      job = await asyncio.to_thread(reports.claim, self.records, source, self.health.clock())
      if not job:
        return
      ticket, text = job
      try:
        for offset in range(0, len(text), 900):
          if not private_channel(channel, source, self.user.id):
            raise PermissionError
          await channel.send(text[offset:offset+900], suppress_embeds=True,
                             allowed_mentions=discord.AllowedMentions.none())
      except Exception as error:
        await asyncio.to_thread(reports.settle, self.records, source, ticket, False)
        await asyncio.to_thread(self.health.error, "報表", f"報表 #{ticket} {type(error).__name__}")
        return
      await asyncio.to_thread(reports.settle, self.records, source, ticket, True)

  async def dispatch_due(self):
    source = self.reminder_source
    channel = self.get_channel(source.channel_id)
    if not private_channel(channel, source, self.user.id) or channel.guild.id != source.guild_id:
      if not self.reminder_unavailable:
        await asyncio.to_thread(self.health.error, "提醒", "頻道不可用或權限不符，已暫停發送")
      self.reminder_unavailable = True
      return
    self.reminder_unavailable = False
    await knowledge_ui.remind(self,channel,source)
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

    while private_channel(channel, source, self.user.id):
      job = await asyncio.to_thread(life_notices.claim, self.records, source, self.health.clock())
      if not job:
        break
      ticket, text = job
      try:
        sent = await channel.send(text, view=LifeView(), suppress_embeds=True,
                                  allowed_mentions=discord.AllowedMentions.none())
      except Exception as error:
        await asyncio.to_thread(life_notices.settle, self.records, source, ticket,
                                forbidden=isinstance(error, discord.Forbidden))
        await asyncio.to_thread(self.health.error, "提醒", f"生活提醒 #{ticket} {type(error).__name__}")
        break
      else:
        await asyncio.to_thread(life_notices.settle, self.records, source, ticket, sent.id)

    while private_channel(channel, source, self.user.id):
      job = await asyncio.to_thread(channel_tracking.claim, self.records, source, self.health.clock())
      if not job:
        break
      key, text = job
      try:
        sent = await channel.send(text, view=TrackingView(), suppress_embeds=True,
                                  allowed_mentions=discord.AllowedMentions.none())
      except Exception as error:
        await asyncio.to_thread(channel_tracking.settle, self.records, source, key, None)
        await asyncio.to_thread(self.health.error, "追蹤", f"記錄 #{key} {type(error).__name__}")
        break
      else:
        await asyncio.to_thread(channel_tracking.settle, self.records, source, key, sent.id)

  async def reply_private(self, channel, source, text, view=None):
    for start in range(0, len(text), 900):
      if not private_channel(channel, source, self.user.id):
        return
      options = {"view": view} if view is not None and start+900 >= len(text) else {}
      await channel.send(text[start:start+900], allowed_mentions=discord.AllowedMentions.none(),
                         suppress_embeds=True, **options)

  async def on_ready(self):
    if self.gateway_started is not None:
      print(f"Gateway 與伺服器資料就緒 {perf_counter()-self.gateway_started:.2f} 秒。")
      self.gateway_started = None
    print("Discord 已連線，等待指定頻道的訊息。", flush=True)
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
    channel = self.get_channel(source.channel_id)
    private = bool(self.user and private_channel(channel, source, self.user.id)
                   and channel.guild.id == source.guild_id)
    async with self.records.lock, self.delivery_lock:
      result = await asyncio.to_thread(self.changes.edit, source, event.message_id,
                                       data["content"], datetime.fromisoformat(data["edited_timestamp"]),
                                       private)
    if private and isinstance(result, str):
      await self.reply_private(channel, source, result)
    if result and private and ai_queue.eligible(data["content"]):
      number = await asyncio.to_thread(ai_admin.edited,self.records,source,event.message_id)
      if number:
        await self.queue_analysis(source,number)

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
    view = (navigation.deletion_menu(self.admin_source, pending[0]) if len(pending) == 1 else
            navigation.Menu(self.admin_source.channel_id).link("待確認清單", "pending"))
    await self.reply_private(channel, self.admin_source,
      f"Discord 原訊息已刪除，地端記錄 {numbers} 仍保留。請用下方按鈕核對、保留或確認永久刪除。", view)

  async def manage_records(self, source, text):
    route = self.router.resolve(source)
    if not route or route.purpose != Purpose.ADMIN:
      return "無法操作。"
    if text == "備份":
      return await self.backup()
    if text=="AI測試":
      try:
        return await llm.probe()
      except llm.LLMError as error:
        return str(error)
    if text.startswith(("AI狀態","啟用AI","確認啟用AI","停用AI")):
      command, _, name = text.partition(" ")
      name = name.strip().lstrip("#")
      now = asyncio.get_running_loop().time()
      if command=="啟用AI" and name in ai_queue.CHANNELS:
        self.ai_confirmations[name] = now + 300
      elif command=="確認啟用AI" and self.ai_confirmations.pop(name,0) <= now:
        return "尚未確認資料範圍或已逾時。請先輸入「啟用AI 想法」或「啟用AI 學習」。"
      elif command=="停用AI":
        self.ai_confirmations.pop(name,None)
      return await asyncio.to_thread(ai_admin.manage,self.records,source,text)
    if text in ("狀態", "事件") or text.startswith("事件 "):
      return await asyncio.to_thread(self.health.report, text)
    async with self.records.lock, self.delivery_lock:
      if text.startswith(channel_tracking.COMMANDS):
        return await asyncio.to_thread(channel_tracking.command, self.records, source, text, self.health.clock())
      if text.startswith(("預覽", "查看報表", "設定報表")):
        return await asyncio.to_thread(reports.command, self.records, source, text, self.health.clock())
      if text.startswith("核對生活提醒"):
        return await asyncio.to_thread(life_notices.reconcile, self.records, source, text)
      if text and text.split()[0].endswith("規則"):
        return await asyncio.to_thread(self.rule_admin.command, source, text, self.health.clock())
      if text == "重試清理":
        remaining = await asyncio.to_thread(self.changes.cleanup, source)
        return f"待清理附件剩餘 {remaining} 個。"
      answer = await asyncio.to_thread(self.changes.manage, source, text)
      if text.startswith("確認刪除"):
        remaining = await asyncio.to_thread(self.changes.cleanup, source)
        if remaining:
          answer += f"尚有 {remaining} 個附件未清理，請輸入「重試清理」。"
      return answer

  async def queue_analysis(self, source, number, *, retry=False, quiet=False):
    def authorized():
      channel = self.get_channel(source.channel_id)
      return (self.user and isinstance(channel, discord.TextChannel)
              and channel.guild.id == source.guild_id and channel.id == source.channel_id
              and private_channel(channel, source, self.user.id))

    async def notify(text, prompt=None, job=None):
      if not authorized():
        raise PermissionError
      channel = self.get_channel(source.channel_id)
      mentions = discord.AllowedMentions.none()
      view = None
      if "輸入 AI " in text and "分析中" not in text:
        view = navigation.Menu(source.channel_id).link("重試","retry",number)
      if prompt is None:
        return await channel.send(text, allowed_mentions=mentions, suppress_embeds=True,view=view)
      if job:
        data = await asyncio.to_thread(knowledge.operate,self.records,source,job,prompt.id)
        view = knowledge_ui.answer_view(source.channel_id,job,data)
        if data[5]=="ideas" and data[2]:
          text += "\n相似想法｜"+"、".join(f"#{n} {words}" for _,n,words,_ in data[2][:3])
      if not authorized():
        raise PermissionError
      await prompt.edit(content=text[:900], allowed_mentions=mentions,view=view)
      if len(text) > 900:
        await self.reply_private(channel, source, text[900:])

    return await self.ai.submit(source, number, notify, authorized, retry=retry, quiet=quiet)

  async def on_message(self, message: discord.Message):
    if isinstance(message.channel,discord.Thread):
      return await knowledge_ui.thread_message(self,message)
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
    text = message.content.strip()
    if not getattr(message, "attachments", ()):
      listing = re.fullmatch(r"(清單|/list|記錄)(?:\s+([1-9][0-9]{0,17}))?",text)
      if listing and (listing[1]!="記錄" or listing[2]):
        if private:
          page = int(listing[2] or 1) if listing[1]=="清單" else 1
          if page>999999:
            return await self.reply_private(message.channel,source,"頁碼請填 1 至 999999。")
          number = int(listing[2]) if listing[2] and listing[1]!="清單" else None
          await list_ui.show(self,source,message.channel,page,record=number)
        return
      if private and re.fullmatch(r"清單\s+[-0-9]+",text):
        return await self.reply_private(message.channel,source,"頁碼請填 1 至 999999。")
      if private and (text.startswith("/list ") or re.fullmatch(r"記錄\s+[-0-9]+",text)):
        return await self.reply_private(message.channel,source,"編號請填正整數，例如 /list 33。翻頁請用清單 2。")
    topic = guide.request(text) if not getattr(message, "attachments", ()) else None
    if topic is not None:
      if private:
        await self.reply_private(message.channel, source, guide.page(route.name, topic),
                                 navigation.help_menu(self, source, topic))
      return
    if route.purpose == Purpose.ADMIN:
      if private:
        if text == "操作面板":
          answer = await navigation.pin_panel(self, message.channel)
        else:
          answer = await self.manage_records(source, text)
        view = None
        if text.startswith("啟用AI "):
          view = navigation.ai_confirmation(self,text.partition(" ")[2].strip().lstrip("#"))
        elif text == "待確認":
          view = navigation.Menu(source.channel_id).link("逐筆核對", "pending")
        elif text == "操作面板" and "無法讀取" in answer:
          view = navigation.panel(self)
        await self.reply_private(message.channel, source, answer, view)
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
      if text.split(" ",1)[0]=="知識圖譜":
        image = await asyncio.to_thread(insights.graph,self.records,source,text,self.health.clock())
        if not image:
          return await self.reply_private(message.channel,source,"尚無符合條件的標籤。")
        if private_channel(message.channel,source,self.user.id):
          await message.channel.send("知識圖譜",file=discord.File(image,filename="knowledge.png"))
        return
      if text in ("學習狀態","開始複習","隨機測驗","查看弱項"):
        result = await asyncio.to_thread(study.cards,self.records,source,self.health.clock(),text)
        return await self.reply_private(message.channel,source,*knowledge_ui.card_view(source.channel_id,result))
      return await list_ui.query(self,source,message.channel,message.content,event=message.id)
    if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION):
      return
    ai_channel = private and route.name in ai_queue.CHANNELS
    retry = re.fullmatch(r"AI(?:重試)?\s+([0-9]+)",text)
    if ai_channel and not message.attachments and (retry or text.startswith("AI重試 ")):
      if retry and len(retry[1])<=18 and int(retry[1]):
        await self.queue_analysis(source,int(retry[1]),retry=True)
      else:
        await self.reply_private(message.channel,source,"請輸入 AI 加上記錄編號，例如 AI 33。")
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
        summary = None
        if route.name == "生活":
          async with self.delivery_lock:
            summary = await asyncio.to_thread(capture, self.records, source, number, self.timezone)
        elif route.name in channel_tracking.CHANNELS:
          async with self.delivery_lock:
            summary = await asyncio.to_thread(channel_tracking.capture, self.records, source, number, self.timezone)
        hint = await asyncio.to_thread(self.search.hint, source, number)
        if summary:
          hint = "\n".join(filter(None, (summary, hint)))
      if failures:
        hint = f"附件未存妥：{failures}。" + (hint or "")
      if hint:
        tracked = route.name == "生活" and bool(summary and summary.startswith("已記錄"))
        await self.reply_private(message.channel, source, hint, navigation.shortcuts(source, number, tracked))
      if ai_channel and ai_queue.eligible(text):
        await self.queue_analysis(source, number)

  async def on_error(self, event_method, *args, **kwargs):
    import sys
    await asyncio.to_thread(self.health.error, event_method, type(sys.exception()).__name__)


async def connect(settings: Settings, *, monitor=None):
  try:
    async with RecordClient(settings) as client:
      watcher = asyncio.create_task(monitor(client)) if monitor else None
      try:
        await client.start(settings.token)
      finally:
        if watcher:
          watcher.cancel()
          await asyncio.gather(watcher,return_exceptions=True)
  except discord.LoginFailure:
    raise SystemExit("Discord 登入失敗，請檢查 DISCORD_TOKEN。") from None
  except discord.PrivilegedIntentsRequired:
    raise SystemExit("請在 Discord Bot 設定中啟用 Message Content Intent。") from None
  except (discord.DiscordException, aiohttp.ClientError, OSError):
    raise SystemExit("Discord 連線失敗，請檢查網路與 Bot 設定。") from None
