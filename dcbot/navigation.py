"""Discord 操作面板與短效選單。所有互動都重新檢查私人頻道。"""

import asyncio
import json
import discord

from . import guide
from .routing import Purpose


PANEL = "**dcbot 快速操作**\n選擇功能查看個人資料。需要協助可在任一私人頻道輸入 help。"
QUICK = {
  "ai": "AI 管理",
  "today": "今日總覽", "todos": "待辦清單", "rules": "生活規則",
  "tracking": "追蹤狀態", "pending": "待確認", "home": "操作說明",
  "week": "週報", "month": "月報", "status": "系統狀態",
}
ADMIN = {
  "today": "預覽 每日總覽", "week": "預覽 週報", "month": "預覽 月報",
  "rules": "查看規則", "tracking": "查看追蹤", "status": "狀態",
}


async def reply(interaction, text, view=None, *, deferred=False):
  # 保留完整原文。分段避免超過 Discord 長度限制。
  chunks = [text[i:i+900] for i in range(0, len(text), 900)] or ["沒有內容。"]
  for i, chunk in enumerate(chunks):
    send = interaction.response.send_message if i == 0 and not deferred else interaction.followup.send
    options = dict(ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
    if i == len(chunks)-1 and view is not None:
      options["view"] = view
    await send(chunk, **options)


def pending(client, offset):
  with client.records._session(client.admin_source) as (db, route):
    if route.purpose != Purpose.ADMIN:
      return []
    return db.execute("""SELECT id,channel_id,created_utc FROM record WHERE space_id=1
        AND author_id=? AND source_state='pending' ORDER BY id LIMIT 5 OFFSET ?""",
        (str(client.admin_source.user_id), offset)).fetchall()


def record_info(client, key):
  with client.records._session(client.search_source) as (db, route):
    if route.purpose != Purpose.SEARCH:
      return
    return db.execute("""SELECT r.source_state,r.content,r.channel_id,e.subject
      FROM record r LEFT JOIN life_event e ON e.record_id=r.id
      WHERE r.id=? AND r.space_id=1 AND r.author_id=?""",
      (key, str(client.search_source.user_id))).fetchone()


class Menu(discord.ui.View):
  def __init__(self, channel_id, persistent=False):
    super().__init__(timeout=None if persistent else 600)
    self.channel_id = channel_id

  def link(self, label, action, key=None, *, danger=False):
    button = discord.ui.Button(label=label,
      custom_id=f"dcbot:panel:{action}" if self.timeout is None else None,
      style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.secondary)

    async def click(interaction):
      client = interaction.client
      source = client.interaction_source(interaction)
      if not source or source.channel_id != self.channel_id:
        return await reply(interaction, "無法操作此選單。")
      if action in ("cancel", "confirm"):
        if self.is_finished():
          return await reply(interaction, "這次確認已結束。")
        self.stop()
      await navigate(interaction, source, action, key)

    button.callback = click
    self.add_item(button)
    return self


def ai_confirmation(client, name):
  deadline = client.ai_confirmations.get(name)
  if deadline is None:
    return None
  menu = Menu(client.admin_source.channel_id)
  key = (name, deadline)
  menu.link("確認啟用", "accept", key).link("取消", "decline", key)
  menu.children[0].style = discord.ButtonStyle.success
  return menu


def panel(client):
  menu = Menu(client.admin_source.channel_id, persistent=True)
  for action, label in QUICK.items():
    menu.link(label, action)
  return menu.link("我的常用","favorites")


def preferences(client,change=None):
  # 只有介面選項，無私人內容。每個私人空間獨立，原子替換。
  path = client.records.root / f"favorites-{client.admin_source.user_id}.json"
  try:
    data = json.loads(path.read_text(encoding="utf8"))
    selected = [k for k in QUICK if k in data] if isinstance(data,list) else []
  except (FileNotFoundError,ValueError):
    selected = []
  if change in QUICK:
    if change in selected:
      selected.remove(change)
    else:
      selected.append(change)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(selected),encoding="utf8")
    temp.replace(path)
  return selected


async def favorites(i,source,key):
  client = i.client
  try:
    async with client.panel_lock:
      selected = await asyncio.to_thread(preferences,client,key)
  except OSError:
    return await reply(i,"常用設定讀寫失敗，請檢查資料目錄權限。")
  menu = Menu(source.channel_id)
  if key=="manage":
    for action,label in QUICK.items():
      menu.link(("移除 " if action in selected else "收藏 ")+label,"favorites",action)
    return await reply(i,"選擇要加入或移除的功能。",menu)
  for action in selected:
    menu.link(QUICK[action],action)
  menu.link("管理常用","favorites","manage")
  return await reply(i,"我的常用" if selected else "按「管理常用」加入常用功能。",menu)


def help_menu(client, source, term=""):
  menu = Menu(source.channel_id)
  topic = guide.topic_for(term)
  if topic:
    menu.link("返回主選單", "home")
    if topic != "delete":
      menu.link("刪除說明", "topic", "delete")
  else:
    channel = client.router.resolve(source).name
    first = guide.CHANNELS[channel][1]
    for key in sorted(guide.TOPICS, key=lambda k: k != first):
      menu.link(guide.TOPICS[key][0], "topic", key)
  if source == client.admin_source:
    menu.link("待確認", "pending").link("查看規則", "rules").link("快速操作", "panel")
  if topic:
    for target, label in ((client.admin_source, "前往管理"), (client.search_source, "前往查詢")):
      if source != target:
        menu.add_item(discord.ui.Button(label=label,
          url=f"https://discord.com/channels/{target.guild_id}/{target.channel_id}"))
  return menu


def shortcuts(source, number, tracked=False):
  menu = Menu(source.channel_id).link("查看原文", "original", number)
  if tracked:
    menu.link("查看狀態", "progress", number)
  return menu.link("操作說明", "home").link("刪除說明", "topic", "delete")


def deletion_menu(source, key):
  return (Menu(source.channel_id).link("查看原文", "original", key)
          .link("保留記錄", "keep", key).link("刪除記錄", "remove", key, danger=True)
          .link("待確認清單", "pending"))


def todo_list(client):
  with client.todos.session(client.todo_source, Purpose.TODO) as db:
    return client.todos.listing(db, False)


async def navigate(interaction, source, action, key=None):
  client = interaction.client
  route = client.router.resolve(source)
  if action in ("home", "topic"):
    term = key or ""
    return await reply(interaction, guide.page(route.name, term), help_menu(client, source, term))
  if action in ("original", "progress"):
    row = await asyncio.to_thread(record_info, client, key)
    if not row or (source != client.admin_source and row["channel_id"] != str(source.channel_id)):
      return await reply(interaction, "記錄已不存在或無法查閱。")
    if action == "progress" and not row["subject"]:
      return await reply(interaction, "這筆記錄目前沒有追蹤事件。")
    query = f"原文 {key}" if action == "original" else row["subject"] + "狀態"
    answer = await asyncio.to_thread(client.search.query, client.search_source, query)
    return await reply(interaction, answer)
  if action=="retry" and route.name in ("學習","想法"):
    await interaction.response.defer(ephemeral=True,thinking=True)
    await client.queue_analysis(source,key,retry=True)
    return await reply(interaction,"請查看本頻道的 AI 處理結果。",deferred=True)
  if source != client.admin_source:
    return await reply(interaction, "請在私人 #管理 使用這個功能。")
  if action=="favorites":
    return await favorites(interaction,source,key)
  if action == "panel":
    return await reply(interaction, PANEL, panel(client))
  if action=="ai":
    menu = Menu(source.channel_id).link("測試服務","probe")
    for name in ("想法","學習"):
      menu.link("啟用"+name,"enable",name).link("停用"+name,"disable",name)
    return await reply(interaction,await client.manage_records(source,"AI狀態"),menu)
  if action=="probe":
    await interaction.response.defer(ephemeral=True,thinking=True)
    return await reply(interaction,await client.manage_records(source,"AI測試"),deferred=True)
  if action in ("enable","disable"):
    cmd = "啟用AI" if action == "enable" else "停用AI"
    answer = await client.manage_records(source,cmd+" "+key)
    return await reply(interaction,answer,ai_confirmation(client,key) if action=="enable" else None)
  if action in ("accept","decline"):
    name, deadline = key
    if (client.ai_confirmations.get(name) != deadline or
        deadline <= asyncio.get_running_loop().time()):
      answer = f"這次確認已失效。請使用最新的確認訊息或重新輸入「啟用AI {name}」。"
    elif action == "decline":
      client.ai_confirmations.pop(name)
      answer = f"已取消，#{name} 的 AI 設定維持不變。"
    else:
      answer = await client.manage_records(source,"確認啟用AI "+name)
    return await interaction.response.edit_message(content=answer,view=None)
  if action == "todos":
    return await reply(interaction, await asyncio.to_thread(todo_list, client))
  if action in ADMIN:
    return await reply(interaction, await client.manage_records(source, ADMIN[action]))
  if action == "pending":
    offset = key or 0
    rows = await asyncio.to_thread(pending, client, offset)
    if not rows:
      return await reply(interaction, "本頁沒有待確認記錄。先在 Discord 刪除自己的原訊息，再回來查看。",
                         Menu(source.channel_id).link("重新查看", "pending").link("刪除說明", "topic", "delete"))
    menu = Menu(source.channel_id)
    lines = ["**待確認記錄**｜先選編號核對原文"]
    for row in rows[:4]:
      lines.append(f"#{row['id']} <#{row['channel_id']}> {row['created_utc'][:10]} UTC")
      menu.link(f"查看 #{row['id']}", "detail", row["id"])
    if offset:
      menu.link("上一頁", "pending", offset-4)
    if len(rows) > 4:
      menu.link("下一頁", "pending", offset+4)
    return await reply(interaction, "\n".join(lines), menu)
  if action == "cancel":
    return await interaction.response.edit_message(content="已取消本次操作，記錄仍待確認。", view=None)
  row = await asyncio.to_thread(record_info, client, key)
  if not row or row["source_state"] != "pending":
    return await reply(interaction, "這筆記錄已處理或不在待確認清單。")
  label = f"記錄 #{key}｜<#{row['channel_id']}>\n{row['content'][:200] or '（僅附件）'}"
  if action == "detail":
    return await reply(interaction, label, deletion_menu(source, key))
  if action == "remove":
    menu = Menu(source.channel_id).link("取消", "cancel").link(
      f"確認永久刪除 #{key}", "confirm", key, danger=True)
    return await reply(interaction, label + "\n將永久清除本機原文、附件、標籤及關聯追蹤與待辦。確定刪除？", menu)
  if action in ("keep", "confirm"):
    command = "保留" if action == "keep" else "確認刪除"
    answer = await client.manage_records(source, f"{command} {key}")
    return await reply(interaction, answer, Menu(source.channel_id).link("待確認清單", "pending"))


async def pin_panel(client, channel):
  """只有本人明確在管理頻道要求時才發布或置頂。"""
  async with client.panel_lock:
    try:
      async for message in channel.pins(limit=None):
        if message.author.id == client.user.id and message.content == PANEL:
          if isinstance(message,discord.Message):
            await message.edit(view=panel(client))
          return f"操作面板已置頂。{message.jump_url}"
    except discord.HTTPException:
      return "無法讀取置頂清單，請檢查讀取訊息歷史權限。可先輸入 help 使用快速操作。"
    message = await channel.send(PANEL, view=panel(client), allowed_mentions=discord.AllowedMentions.none())
    try:
      await message.pin(reason="本人要求建立 dcbot 操作面板")
    except discord.HTTPException:
      return "面板已建立，無法自動置頂。請手動置頂上方訊息，或輸入 help 使用快速操作。"
    return "操作面板已置頂。"
