"""每頁十筆，每則最多五列按鈕。"""
import asyncio
import discord

from . import navigation, recent
from .routing import Purpose


async def apply(interaction, source, item, action, value=""):
  client = interaction.client
  if client.interaction_source(interaction) != source or source != client.todo_source:
    return await navigation.reply(interaction, "無法操作此待辦。")
  async with client.records.lock, client.delivery_lock:
    answer = await asyncio.to_thread(recent.update, client.todos, source, item, action, value)
  if action == "delete":
    return await interaction.response.edit_message(content=answer,view=None)
  await navigation.reply(interaction, answer + "\n輸入 /list 查看最新清單。")


class TaskForm(discord.ui.Modal):
  def __init__(self, source, item, action):
    edit = action == "edit"
    super().__init__(title=f"待辦 #{item['id']} " + ("修改本機內容" if edit else "改期"), timeout=600)
    self.source, self.item, self.action = source, item, action
    if edit:
      self.value = discord.ui.TextInput(label="內容（Discord 原訊息不變）",
        style=discord.TextStyle.paragraph, default=item["content"][:4000], max_length=4000)
    else:
      self.value = discord.ui.TextInput(label="取代未完成排程，週期請加「每週」或「每月」",
        placeholder="3、每週 1 或 YYYY-MM-DD HH:MM", max_length=32)
    self.add_item(self.value)

  async def on_submit(self, interaction):
    await apply(interaction, self.source, self.item, self.action, self.value.value)


class Actions(discord.ui.View):
  def __init__(self, source):
    super().__init__(timeout=600)
    self.source = source

  def button(self, row, item, label, action, style=discord.ButtonStyle.secondary):
    button = discord.ui.Button(label=label,style=style,row=row)

    async def click(i):
      client = i.client
      if client.interaction_source(i) != self.source:
        return await navigation.reply(i,"無法操作此清單。")
      if self.is_finished():
        return await navigation.reply(i,"這次操作已結束，請重新輸入「清單」。")
      if action in ("cancel","delete"):
        self.stop()
      if action == "cancel":
        return await i.response.edit_message(content="已取消，待辦維持不變。",view=None)
      if action == "remove":
        menu = Actions(self.source)
        menu.button(0,item,"取消","cancel")
        menu.button(0,item,"確認永久刪除","delete",discord.ButtonStyle.danger)
        return await navigation.reply(i,
          f"待辦 #{item['id']}｜{item['content'][:300]}\n將永久刪除本機待辦、排程與完成記錄。"
          "Discord 原訊息會保留。", menu)
      if action in ("edit","schedule"):
        if action=="edit" and len(item["content"])>4000:
          return await navigation.reply(i,"這筆內容超過表單上限，請編輯 Discord 原訊息。")
        return await i.response.send_modal(TaskForm(self.source,item,action))
      if action in ("done","delete"):
        return await apply(i,self.source,item,action)
      key = item.get("record_id",item["id"])
      text = await asyncio.to_thread(client.search.query,client.search_source,f"{action} {key}")
      await navigation.reply(i,text)

    button.callback = click
    self.add_item(button)

  def jump(self, row, label, channel, message=None):
    url = f"https://discord.com/channels/{self.source.guild_id}/{channel}"
    if message:
      url += f"/{message}"
    self.add_item(discord.ui.Button(label=label,row=row,url=url))


def render(client, source, rows, page, start):
  route = client.router.resolve(source)
  view = Actions(source)
  heading = "跨頻道記錄" if route.purpose==Purpose.SEARCH else route.name
  lines = [f"**{heading}清單｜第 {page} 頁**"]
  for idx,item in enumerate(rows[start:start+5]):
    title = discord.utils.escape_markdown(" ".join(item["content"].split())[:45])
    if route.purpose == Purpose.REMINDER:
      n = (page-1)*10 + start + idx + 1
      lines.append(f"**{n}.** {title}")
      view.jump(idx,f"{n}. 前往提醒",source.channel_id,item["message"])
      continue
    key = item["id"]
    label = f"#{key}"
    if route.purpose == Purpose.TODO:
      when = item["notify"] or item["next_period"]
      status = f"{item['cadence']} {client.todos.display(when)}" if when else "未排程"
      if item["pending"]>1:
        status += f"（待處理 {item['pending']} 期）"
      lines.append(f"**{label}** {title}｜{status}")
      view.button(idx,item,label+" 查看","原文")
      view.button(idx,item,"完成","done",discord.ButtonStyle.success)
      view.button(idx,item,"修改","edit")
      view.button(idx,item,"改期","schedule",discord.ButtonStyle.primary)
      view.button(idx,item,"刪除","remove",discord.ButtonStyle.danger)
    else:
      channel = item["channel_id"]
      prefix = f"<#{channel}> " if route.purpose==Purpose.SEARCH else ""
      lines.append(f"**{label}** {prefix}{title}")
      view.button(idx,item,label+" 原文","原文")
      view.button(idx,item,"相關","相關")
      if item["thread"]:
        view.jump(idx,"進入討論",item["thread"])
      elif item["source_state"]=="active" and item["message_id"].isdigit():
        view.jump(idx,"前往訊息",channel,item["message_id"])
  if start==5 and len(rows)>10:
    lines.append(f"下一頁請輸入「清單 {page+1}」。")
  return "\n".join(lines), view


async def show(client, source, channel, page=1, interaction=None):
  route = client.router.resolve(source)
  if not route or route.purpose==Purpose.ADMIN:
    if interaction:
      await navigation.reply(interaction,"#管理 請使用「操作面板」。")
    return
  rows = await asyncio.to_thread(recent.fetch,client.records,source,page)
  for start in range(0,max(1,min(10,len(rows))),5):
    if rows:
      text,view = render(client,source,rows,page,start)
    else:
      text,view = "這一頁沒有記錄。",None
    if interaction:
      if client.interaction_source(interaction)!=source:
        return
      await navigation.reply(interaction,text,view,deferred=start>0)
    else:
      await client.reply_private(channel,source,text,view)
