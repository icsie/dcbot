"""每頁十筆，每則最多五列按鈕。"""
import asyncio
from dataclasses import replace
import re
import sqlite3
import time
import discord

from . import navigation, recent, extras
from .ai_queue import CHANNELS
from .routing import Purpose


async def apply(interaction, source, item, action, value=""):
  client = interaction.client
  if client.interaction_source(interaction) != source:
    return await navigation.reply(interaction, "無法操作此清單。")
  target = item["target"]
  origin = source
  if target in ("待辦","記錄"):
    origin = replace(source,channel_id=int(item.get("channel_id",source.channel_id)))
    if source not in (client.search_source,client.reminder_source,origin,item.get("search_context")) or not client.router.resolve(origin):
      return await navigation.reply(interaction,"無法操作此來源。")
  async with client.records.lock, client.delivery_lock:
    if target=="待辦":
      answer = await asyncio.to_thread(recent.update,client.todos,origin,item,action,value)
    elif target=="記錄":
      answer = await asyncio.to_thread(client.changes.from_list,origin,item,action,value,client.health.clock())
      if action=="delete" and answer.startswith("已刪除"):
        left = await asyncio.to_thread(client.changes.cleanup,client.admin_source)
        if left:
          answer += f" 待清理附件 {left} 個，請在 #管理 輸入「重試清理」。"
    else:
      answer = await asyncio.to_thread(recent.auxiliary,client,source,item,action,value)
  if target=="記錄" and action=="edit" and answer.startswith("已修改本機記錄"):
    if client.router.resolve(origin).name in ("學習","想法"):
      await client.queue_analysis(origin,item["id"])
  if action=="delete":
    await interaction.response.edit_message(content=answer,view=None)
  else:
    await navigation.reply(interaction,answer)
  if action!="test":
    await item["listing"].refresh(interaction)


class TaskForm(discord.ui.Modal):
  def __init__(self, source, item, action):
    edit = action == "edit"
    target = item["target"]
    key = item.get("discussion_id") or item["id"]
    super().__init__(title=f"{target} #{key} " + ("修改本機內容" if edit else "改期"), timeout=600)
    self.source, self.item, self.action = source, item, action
    if target=="規則":
      self.value = discord.ui.TextInput(label="新條件，例如 每天、每3天、每5000公里",max_length=100)
    elif edit:
      content = (item["summary"] or "") if target=="討論" else item["content"]
      label = {"討論":"討論摘要","學習卡":"題目"}.get(target,"內容（Discord 原訊息不變）")
      self.value = discord.ui.TextInput(label=label,style=discord.TextStyle.paragraph,
                                        default=content,max_length=4000)
    else:
      self.value = discord.ui.TextInput(label="取代未完成排程，週期請加「每週」或「每月」",
        placeholder="3、每週 1 或 YYYY-MM-DD HH:MM", max_length=32)
    self.add_item(self.value)

    if target=="學習卡":
      self.answer = discord.ui.TextInput(label="答案",style=discord.TextStyle.paragraph,
                                         default=item["answer"],max_length=4000)
      self.add_item(self.answer)

  async def on_submit(self, interaction):
    if interaction.client.interaction_source(interaction)!=self.source:
      return await navigation.reply(interaction,"無法操作此清單。")
    value = self.value.value
    if self.action=="schedule":
      return await extras.preview_schedule(interaction,self.item,value)
    if self.item["target"]=="規則":
      return await navigation.reply(interaction,
        f"規則 #{self.item['id']:03}｜{self.item['content']}\n確認套用新條件「{value}」？",
        ConfirmChange(self.source,self.item,value))
    if self.item["target"]=="學習卡":
      value = (value,self.answer.value)
    await apply(interaction, self.source, self.item, self.action, value)


class ConfirmChange(discord.ui.View):
  def __init__(self, source, item, condition=None):
    super().__init__(timeout=300)
    self.source, self.item = source, item
    self.condition = condition
    if condition is not None:
      self.confirm.label = '確認修改'
      self.confirm.style = discord.ButtonStyle.primary

  async def finish(self, i, delete):
    if i.client.interaction_source(i) != self.source:
      return await navigation.reply(i,"無法操作此清單。")
    if self.is_finished():
      return await navigation.reply(i,"這次確認已結束。")
    self.stop()
    if delete:
      if self.condition is not None:
        return await apply(i,self.source,self.item,"edit",self.condition)
      return await apply(i,self.source,self.item,"delete")
    await i.response.edit_message(content="已取消，資料維持不變。",view=None)

  @discord.ui.button(label="取消")
  async def cancel(self, interaction, button):
    await self.finish(interaction,False)

  @discord.ui.button(label="確認永久刪除",style=discord.ButtonStyle.danger)
  async def confirm(self, interaction, button):
    await self.finish(interaction,True)


class Actions(discord.ui.LayoutView):
  def __init__(self, source):
    super().__init__(timeout=600)
    self.source = source

  def button(self, row, item, label, action, style=discord.ButtonStyle.secondary):
    if action=="tags":
      origin = self.source.channel_id if not item.get("channel_id") else int(item["channel_id"])
      route = item["listing"].client.router.by_id.get(origin)
      if route and route.name in CHANNELS:
        label = f"標籤 #{item['id']}"
    button = discord.ui.Button(label=label,style=style)
    if action=="tags":
      button.custom_id = f"tags:{item['id']}:{button.custom_id}"

    async def click(i):
      client = i.client
      if client.interaction_source(i) != self.source:
        return await navigation.reply(i,"無法操作此清單。")
      if self.is_finished():
        return await navigation.reply(i,"這次操作已結束，請重新輸入「清單」。")
      target = item["target"]
      if action == "remove":
        impact = {"待辦":"本機待辦、排程與完成記錄", "規則":"生活規則及其提醒，保留原始記錄",
                  "記錄":"本機原文、附件、標籤關聯、相關排程、AI 回答、討論及學習卡",
                  "討論":"本機討論及對話，保留來源記錄", "學習卡":"學習卡及複習歷史，保留來源記錄"}
        key = item.get("discussion_id") or item["id"]
        title = item["content"] or item.get("filename") or "附件"
        return await navigation.reply(i,
          f"{target} #{key}｜{title[:300]}\n將永久刪除{impact[target]}。Discord 原訊息會保留。",
          ConfirmChange(self.source,item))
      if action=="tags":
        expected = button.custom_id
        payload = getattr(i,"data",None)
        if isinstance(payload,dict) and payload.get("custom_id")!=expected:
          return await navigation.reply(i,"按鈕和記錄不符，請重新開啟清單。")
        return await extras.tags(i,item)
      if action=="rename":
        return await extras.rename(i,item)
      if action=="schedule":
        return await extras.schedule(i,item)
      if action=="edit":
        content = (item.get("summary") or "") if target=="討論" else item["content"]
        if action=="edit" and max(len(content),len(item["answer"] or "") if target=="學習卡" else 0)>4000:
          return await navigation.reply(i,"內容超過 Discord 表單的 4000 字限制，未修改。")
        return await i.response.send_modal(TaskForm(self.source,item,action))
      if action in ("done","toggle","test"):
        return await apply(i,self.source,item,action)
      key = item.get("record_id",item["id"])
      text = await asyncio.to_thread(client.search.query,client.search_source,f"{action} {key}")
      await navigation.reply(i,text)

    button.callback = click
    row.add_item(button)

  def jump(self, row, label, channel, message=None):
    url = f"https://discord.com/channels/{self.source.guild_id}/{channel}"
    if message:
      url += f"/{message}"
    row.add_item(discord.ui.Button(label=label,emoji=None if label else "🔗",url=url))

  def entry(self, text):
    self.add_item(discord.ui.TextDisplay(text))
    row = discord.ui.ActionRow()
    self.add_item(row)
    return row

  def pages(self,listing,more):
    if listing.record:
      return
    row = discord.ui.ActionRow()
    def add(label,target):
      button = discord.ui.Button(label=label)
      async def click(i):
        if i.client.interaction_source(i)!=self.source:
          return await navigation.reply(i,"無法操作此清單。")
        if target=="rule":
          return await i.response.send_modal(extras.RuleForm(listing))
        if target=="options":
          return await navigation.reply(i,"選擇顯示方式",extras.options(listing))
        await listing.copy(target).send(i)
      button.callback = click
      row.add_item(button)
    if listing.route.purpose==Purpose.ADMIN and not listing.results:
      add("新增規則","rule")
    add("篩選" if listing.results else "排序與篩選","options")
    if listing.page>1:
      add("上一頁",listing.page-1)
    if more:
      add("下一頁",listing.page+1)
    self.add_item(row)


def render(listing,rows,start):
  source,client,route = listing.source,listing.client,listing.route
  results = listing.results
  cross = results or listing.record or route.purpose==Purpose.SEARCH
  view = Actions(source)
  hint = "/search" if results else (f"/list {listing.record}" if listing.record else "/list")
  heading = f"**{listing.heading()}｜第 {listing.page} 頁** · 逾時用 {hint} 重開"
  if listing.filters:
    channel,begin,end,tag = listing.filters
    heading += f"\n{f'<#{channel}>' if channel else '全部頻道'}｜{begin or '不限'} ～ {end or '不限'}｜{tag or '全部標籤'}"
  if results and results.info:
    heading += "\n"+results.info[:500]
  view.add_item(discord.ui.TextDisplay(heading))
  for item in rows[start:start+5]:
    item = dict(item,listing=listing)
    if results or listing.record:
      item["search_context"] = source
    target = item["target"]
    content = item["content"] or item.get("filename") or "附件"
    title = discord.utils.escape_markdown(" ".join(content.split())[:100 if target=="規則" else 60])
    key = item.get("discussion_id") or item["id"]
    label = f"{target} #{key}"
    if target=="討論":
      title = discord.utils.escape_markdown(item["title"])
      label = "討論"
    if cross:
      label = f"<#{item['channel_id']}> " + (f"記錄 #{item['record_id']} · " if target=="待辦" else "") + label
    if target=="待辦":
      when = item["notify"] or item["next_period"]
      status = f"{item['cadence']} {client.todos.display(when)}" if when else "未排程"
      if item["pending"]>1:
        status += f"（待處理 {item['pending']} 期）"
      title += "｜" + status
    row = view.entry(f"**{label}** {title}")
    reminder = not cross and route.purpose==Purpose.REMINDER
    if reminder:
      view.jump(row,"前往提醒",source.channel_id,item["message"])
    if target=="待辦":
      view.button(row,item,"完成","done",discord.ButtonStyle.success)
      view.button(row,item,"修改待辦" if reminder else "修改","edit")
      view.button(row,item,"改期","schedule",discord.ButtonStyle.primary)
      if not reminder:
        view.button(row,item,"查看","原文")
    elif target=="已完成":
      view.button(row,item,"原文","原文")
      continue
    elif target=="規則":
      view.button(row,item,"測試","test")
      view.button(row,item,"暫停" if item["enabled"] else "啟用","toggle")
    elif target=="討論":
      view.jump(row,"進入討論",item["thread"])
      view.button(row,item,"來源原文","原文")
      view.button(row,item,"補標題","rename")
    elif target=="記錄":
      view.button(row,item,"原文","原文")
      view.button(row,item,"標籤","tags",discord.ButtonStyle.success if item["tagged"] else discord.ButtonStyle.secondary)
      if not reminder and item["source_state"]=="active" and item["message_id"].isdigit():
        view.jump(row,None,item["channel_id"],item["message_id"])
    suffix = target if reminder else ("摘要" if target=="討論" else "")
    if target!="待辦":
      view.button(row,item,"修改"+suffix,"edit")
    view.button(row,item,"刪除"+(target if reminder else ""),"remove",discord.ButtonStyle.danger)
  if start+5 >= min(len(rows),recent.PAGE_SIZE):
    view.pages(listing,len(rows)>recent.PAGE_SIZE)
  return view


class Listing:
  """保留讀取條件與訊息控制代碼，寫入後只重新查詢，不重放操作。"""
  def __init__(self,client,source,channel,page=1,record=None,text=None):
    self.client,self.source,self.channel = client,source,channel
    self.page,self.record,self.text = page,record,text
    self.filters = None
    self.oldest,self.status = False,""
    self.messages = []
    self.visible_records = set()
    self.expires = 0
    self.ephemeral = False
    self.lock = asyncio.Lock()
    self.results = None
    self.route = client.router.resolve(source)

  def copy(self,page):
    new = Listing(self.client,self.source,self.channel,page,self.record,self.text)
    new.filters,new.oldest,new.status = self.filters,self.oldest,self.status
    return new

  def heading(self):
    if self.record:
      return f"記錄 #{self.record}"
    if self.results:
      title = discord.utils.escape_markdown(self.results.keyword[:50])
      return f"搜尋「{title}」｜共 {self.results.total} 筆"
    name = {Purpose.SEARCH:"跨頻道記錄",Purpose.ADMIN:"生活規則"}.get(self.route.purpose,self.route.name)
    return name+"清單"+("｜舊到新" if self.oldest else "")+("｜"+self.status if self.status else "")

  async def load(self,event=None,initial=False):
    c = self.client
    if self.text is not None:
      async with c.write_lock:
        answer = await asyncio.to_thread(c.search.query,c.search_source,self.text,event,
          interactive=True,page_number=None if initial else self.page,filters=self.filters)
      if isinstance(answer,str):
        return answer
      self.results,self.page = answer,answer.index
      return answer.rows
    lookup = c.search_source if self.record else self.source
    return await asyncio.to_thread(recent.fetch,c.records,lookup,self.page,self.record,self.oldest,self.status)

  def empty(self):
    if self.record:
      return "找不到可操作的記錄。若原訊息已刪除，請到 #管理 查看「待確認」。"
    if self.route.purpose==Purpose.ADMIN:
      return "目前沒有符合的生活規則。可從操作面板查看說明，或按「新增規則」。"
    return "這一頁沒有記錄。請改用 /search 或 /list。"

  def views(self,rows):
    self.visible_records = {r["id"] for r in rows[:recent.PAGE_SIZE] if r["target"]=="記錄"}
    self.expires = time.monotonic()+600
    self.client.open_listings.add(self)
    return [render(self,rows,start) for start in range(0,min(recent.PAGE_SIZE,len(rows)),5)]

  def permitted(self):
    from .discord_adapter import private_channel
    return self.client.user and private_channel(self.channel,self.source,self.client.user.id)

  async def send(self,i=None,event=None,initial=False):
    if not self.route or (i and self.client.interaction_source(i)!=self.source) or not self.permitted():
      return
    self.ephemeral = i is not None
    rows = await self.load(event,initial)
    if isinstance(rows,str) or not rows:
      message = rows if isinstance(rows,str) else self.empty()
      if event and self.text and (tag_edit:=re.fullmatch(r"標籤\s+([0-9]{1,18})\s+.+",self.text.strip())):
        await tags_changed(self.client,int(tag_edit[1]))
      menu = None
      if self.record or message.startswith("符合的記錄"):
        menu = navigation.Menu(self.source.channel_id).link("刪除說明","topic","delete")
        if self.source==self.client.admin_source:
          menu.link("待確認","pending")
      elif not rows or message.startswith(("找到 0","請選擇第")):
        menu = extras.options(self)
      if i:
        return await navigation.reply(i,message,menu)
      return await self.client.reply_private(self.channel,self.source,message,menu)
    for index,view in enumerate(self.views(rows)):
      if not self.permitted():
        return
      options = dict(view=view,allowed_mentions=discord.AllowedMentions.none())
      if i:
        if self.client.interaction_source(i)!=self.source:
          return
        if index:
          message = await i.followup.send(ephemeral=True,wait=True,**options)
        else:
          await i.response.send_message(ephemeral=True,**options)
          message = i
      else:
        message = await self.channel.send(**options)
      self.messages.append(message)

  async def refresh(self,i,*,tags_only=False):
    async with self.lock:
      if not self.messages or not self.permitted():
        return
      if tags_only:
        if self.expires<time.monotonic():
          return
        if self.ephemeral and self.client.interaction_source(self.messages[0])!=self.source:
          return
      elif self.client.interaction_source(i)!=self.source:
        return
      try:
        rows = await self.load()
        if self.page>1 and (not rows or isinstance(rows,str)):
          self.page -= 1
          rows = await self.load()
        views = self.views(rows) if rows and not isinstance(rows,str) else []
        for n,msg in enumerate(self.messages):
          if not self.permitted():
            return
          if n<len(views):
            view = views[n]
          else:
            view = discord.ui.LayoutView()
            view.add_item(discord.ui.TextDisplay("本段已無記錄。"+("請重新搜尋。" if self.text else "可用 /list 重開。")))
          method = "edit_original_response" if self.ephemeral and n==0 else "edit"
          edit = getattr(msg,method,None)
          if edit:
            await edit(view=view,allowed_mentions=discord.AllowedMentions.none())
        if len(views)>len(self.messages) and not tags_only:
          opts = dict(view=views[-1],allowed_mentions=discord.AllowedMentions.none())
          if self.ephemeral:
            msg = await i.followup.send(ephemeral=True,wait=True,**opts)
          else:
            msg = await self.channel.send(**opts)
          self.messages.append(msg)
      except (discord.HTTPException,OSError,sqlite3.Error):
        if tags_only:
          return
        await i.followup.send("更新畫面失敗，請重新查閱，無需再次操作。",ephemeral=True,view=extras.options(self))


async def tags_changed(client,number,i=None):
  # 僅更新已顯示這筆記錄的清單，沿用各自的私人訊息，不轉貼到點選頻道。
  if i is not None and not client.interaction_source(i):
    return
  await asyncio.gather(*(listing.refresh(i,tags_only=True) for listing in list(client.open_listings)
    if number in listing.visible_records and listing.expires>=time.monotonic()))


async def query(client,source,channel,text,interaction=None,event=None):
  if not interaction and source!=client.search_source:
    return
  await Listing(client,source,channel,text=text).send(interaction,event,initial=True)


async def show(client,source,channel,page=1,interaction=None,record=None):
  await Listing(client,source,channel,page,record).send(interaction)
