"""每頁十筆，每則最多五列按鈕。"""
import asyncio
from dataclasses import replace
import discord

from . import navigation, recent
from .routing import Purpose


async def apply(interaction, source, item, action, value=""):
  client = interaction.client
  if client.interaction_source(interaction) != source:
    return await navigation.reply(interaction, "無法操作此清單。")
  target = item["target"]
  origin = source
  if target in ("待辦","記錄"):
    origin = replace(source,channel_id=int(item.get("channel_id",source.channel_id)))
    if source not in (client.search_source,client.reminder_source,origin) or not client.router.resolve(origin):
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
  if action == "delete":
    return await interaction.response.edit_message(content=answer,view=None)
  await navigation.reply(interaction, answer + "\n輸入 /list 查看最新清單。")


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
    button = discord.ui.Button(label=label,style=style)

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
      if action in ("edit","schedule"):
        content = (item.get("summary") or "") if target=="討論" else item["content"]
        if action=="edit" and max(len(content),len(item.get("answer","")))>4000:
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
    row.add_item(discord.ui.Button(label=label,url=url))

  def entry(self, text):
    self.add_item(discord.ui.TextDisplay(text))
    row = discord.ui.ActionRow()
    self.add_item(row)
    return row

  def pages(self, page, more, record):
    row = discord.ui.ActionRow()
    def add(label, target):
      button = discord.ui.Button(label=label)
      async def click(i):
        if i.client.interaction_source(i) != self.source:
          return await navigation.reply(i,"無法操作此清單。")
        await show(i.client,self.source,i.channel,target,i,record)
      button.callback = click
      row.add_item(button)
    if page > 1:
      add("上一頁",page-1)
    add("重新整理",page)
    if more:
      add("下一頁",page+1)
    self.add_item(row)


def render(client, source, rows, page, start, record=None):
  route = client.router.resolve(source)
  view = Actions(source)
  heading = {Purpose.SEARCH:"跨頻道記錄",Purpose.ADMIN:"生活規則"}.get(route.purpose,route.name)
  view.add_item(discord.ui.TextDisplay(f"**{heading}清單｜第 {page} 頁**"))
  for item in rows[start:start+5]:
    target = item["target"]
    content = item["content"] or item.get("filename") or "附件"
    title = discord.utils.escape_markdown(" ".join(content.split())[:100 if target=="規則" else 60])
    key = item.get("discussion_id") or item["id"]
    label = f"{target} #{key}"
    if route.purpose==Purpose.SEARCH:
      label = f"<#{item['channel_id']}> " + (f"記錄 #{item['record_id']} · " if target=="待辦" else "") + label
    if target=="待辦":
      when = item["notify"] or item["next_period"]
      status = f"{item['cadence']} {client.todos.display(when)}" if when else "未排程"
      if item["pending"]>1:
        status += f"（待處理 {item['pending']} 期）"
      title += "｜" + status
    row = view.entry(f"**{label}** {title}")
    reminder = route.purpose==Purpose.REMINDER
    if reminder:
      view.jump(row,"前往提醒",source.channel_id,item["message"])
    if target=="待辦":
      view.button(row,item,"完成","done",discord.ButtonStyle.success)
      view.button(row,item,"修改待辦" if reminder else "修改","edit")
      view.button(row,item,"改期","schedule",discord.ButtonStyle.primary)
      if not reminder:
        view.button(row,item,"查看","原文")
    elif target=="規則":
      view.button(row,item,"測試","test")
      view.button(row,item,"暫停" if item["enabled"] else "啟用","toggle")
    elif target=="討論":
      view.jump(row,"進入討論",item["thread"])
      view.button(row,item,"來源原文","原文")
    elif target=="記錄":
      view.button(row,item,"原文","原文")
      view.button(row,item,"相關","相關")
      if not reminder and item["source_state"]=="active" and item["message_id"].isdigit():
        view.jump(row,"前往訊息",item["channel_id"],item["message_id"])
    suffix = target if reminder else ("摘要" if target=="討論" else "")
    if target!="待辦":
      view.button(row,item,"修改"+suffix,"edit")
    view.button(row,item,"刪除"+(target if reminder else ""),"remove",discord.ButtonStyle.danger)
  if start+5 >= min(len(rows),10):
    view.pages(page,len(rows)>10,record)
  return view


async def show(client, source, channel, page=1, interaction=None, record=None):
  route = client.router.resolve(source)
  if not route:
    return
  rows = await asyncio.to_thread(recent.fetch,client.records,source,1 if record else page,record)
  if not rows:
    text = "這一頁沒有記錄。"
    if route.purpose==Purpose.ADMIN:
      text = "目前沒有生活規則。可從操作面板查看說明，或輸入「新增規則 健身 舉啞鈴 每天」。"
    if record:
      text = "找不到可操作的記錄。若原訊息已刪除，請到 #管理 查看「待確認」。"
    if interaction:
      return await navigation.reply(interaction,text)
    return await client.reply_private(channel,source,text)
  for start in range(0,min(10,len(rows)),5):
    view = render(client,source,rows,page,start,record)
    options = dict(view=view,allowed_mentions=discord.AllowedMentions.none())
    if interaction:
      if client.interaction_source(interaction)!=source:
        return
      send = interaction.followup.send if start else interaction.response.send_message
      await send(ephemeral=True,**options)
    else:
      from .discord_adapter import private_channel
      if not client.user or not private_channel(channel,source,client.user.id):
        return
      await channel.send(**options)
