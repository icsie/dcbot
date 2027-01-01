"""清單的次要操作。所有回呼綁定原頻道，再次驗證本人。"""
import asyncio
from datetime import date,datetime,timedelta
import discord

from . import knowledge, navigation, analysis, llm, ai_queue
from .routing import Purpose
from .rule_admin import RuleAdmin
from .todos import InvalidTime


async def allowed(i,listing):
  if i.client.interaction_source(i)==listing.source and listing.permitted():
    return True
  await navigation.reply(i,"無法操作此清單。")
  return False


class Choices(discord.ui.View):
  def __init__(self,listing):
    super().__init__(timeout=600)
    self.listing = listing

  def add(self,label,callback,*args):
    button = discord.ui.Button(label=label)
    async def click(i):
      if not await allowed(i,self.listing):
        return
      if self.is_finished():
        return await navigation.reply(i,"這次操作已結束。")
      await callback(i,*args)
    button.callback = click
    self.add_item(button)
    return self


async def confirm(i,listing,text,action):
  menu = Choices(listing)
  async def accept(j):
    menu.stop()
    await action(j)
  async def cancel(j):
    menu.stop()
    await j.response.edit_message(content="已取消。",view=None)
  menu.add("確認",accept).add("取消",cancel)
  return await navigation.reply(i,text,menu)


class FilterForm(discord.ui.Modal):
  def __init__(self,listing):
    super().__init__(title="篩選搜尋結果",timeout=600)
    self.listing = listing
    channel,start,end,tag = listing.filters or (None,None,None,"")
    values = (listing.client.router.by_id[channel].name if channel else "",start,end,tag)
    for label,value in zip(("頻道名稱，例如 生活","起日 YYYY-MM-DD","迄日 YYYY-MM-DD","完整標籤"),values):
      self.add_item(discord.ui.TextInput(label=label,default=str(value or ""),required=False,max_length=40))

  async def on_submit(self,i):
    if not await allowed(i,self.listing):
      return
    name,start,end,tag = [c.value.strip() for c in self.children]
    new = self.listing.copy(1)
    key = next((k for k,r in i.client.router.by_id.items() if r.name==name.lstrip("#")),None)
    try:
      start,end = date.fromisoformat(start) if start else None,date.fromisoformat(end) if end else None
      if (name and not key) or (start and end and start>end):
        raise ValueError
    except ValueError:
      return await navigation.reply(i,"請檢查頻道名稱及起訖日期，日期請填 YYYY-MM-DD。",options(new))
    new.filters = (key,start,end,tag) if any((name,start,end,tag)) else None
    await new.send(i)


def options(listing):
  menu = Choices(listing)
  async def change(i,action):
    new = listing.copy(1)
    if action=="filter":
      return await i.response.send_modal(FilterForm(new))
    if action=="rule":
      return await i.response.send_modal(RuleForm(listing))
    if action=="clear":
      new.filters,new.status,new.oldest = None,"",False
    elif action=="order":
      new.oldest = not new.oldest
    else:
      new.status = action
    await new.send(i)
  if listing.text is not None:
    menu.add("設定篩選",change,"filter")
  else:
    menu.add("新到舊" if listing.oldest else "舊到新",change,"order")
    if listing.route.purpose==Purpose.ADMIN:
      menu.add("新增規則",change,"rule").add("啟用",change,"啟用").add("暫停",change,"暫停")
    if listing.route.purpose==Purpose.TODO:
      menu.add("已完成",change,"已完成").add("未完成",change,"")
  return menu.add("清除條件",change,"clear")


class RuleForm(discord.ui.Modal):
  def __init__(self,listing):
    super().__init__(title="新增生活規則",timeout=600)
    self.listing = listing
    for label,hint in (("主題","健身"),("事件","舉啞鈴"),("條件","每天、每3天、每5000公里"),("開始日期（留空從今天起）","YYYY-MM-DD")):
      self.add_item(discord.ui.TextInput(label=label,placeholder=hint,required=hint!="YYYY-MM-DD",max_length=40))

  async def on_submit(self,i):
    listing = self.listing
    if not await allowed(i,listing) or listing.source!=i.client.admin_source:
      return
    subject,name,condition,start = [v.value.strip() for v in self.children]
    c = i.client
    now = c.health.clock()
    admin = RuleAdmin(c.rule_admin.path,listing.source)
    try:
      admin.starts = date.fromisoformat(start) if start else now.date()
      if any(len(x.split())!=1 for x in (subject,name,condition)) or condition.startswith("重設"):
        raise ValueError
    except ValueError:
      return await navigation.reply(i,"請填主題、事件、單一週期條件及有效開始日期，欄內不含空白。",options(listing))
    preview = await asyncio.to_thread(admin.command,listing.source,f"新增規則 {subject} {name} {condition}",now)
    if not admin.pending:
      return await navigation.reply(i,preview,options(listing))
    command = "確認規則 "+admin.pending[0]
    async def save(j):
      async with c.records.lock,c.delivery_lock:
        msg = await asyncio.to_thread(admin.command,listing.source,command,c.health.clock())
      await j.response.edit_message(content=msg,view=None,allowed_mentions=discord.AllowedMentions.none())
      if listing.messages:
        await listing.refresh(j)
      elif msg.startswith("已新增"):
        await j.followup.send("用 /list 查看新增的生活規則。",ephemeral=True)
    text = preview.split("請在 10 分鐘")[0]+f"開始日 {admin.starts}。非每日週期如需起算事件，請在 #生活 補登。"
    await confirm(i,listing,text,save)


async def schedule(i,item):
  from .list_ui import TaskForm
  listing = item["listing"]
  menu = Choices(listing)
  todos = i.client.todos
  now = todos.clock()
  async def choose(j,when):
    if not when:
      return await j.response.send_modal(TaskForm(listing.source,item,"schedule"))
    await preview_schedule(j,item,when)
  for label,days in (("今天",0),("明天",1),("3 天後",3),("下週",7)):
    when = datetime.combine(now.date()+timedelta(days=days),todos.hour,todos.zone)
    if when<=now:
      when = (now+timedelta(hours=1)).replace(second=0,microsecond=0)
      if when.date()!=now.date():
        continue
    menu.add(label,choose,when.strftime("%Y-%m-%d %H:%M"))
  menu.add("自訂",choose,None)
  await navigation.reply(i,"選擇新日期，確認後才變更。只延後本次請用 #提醒 的延後按鈕。",menu)


async def preview_schedule(i,item,value):
  from .list_ui import apply
  todos = i.client.todos
  listing = item["listing"]
  try:
    cadence,due = todos.parse(value.strip(),todos.clock())
  except InvalidTime as error:
    return await navigation.reply(i,str(error),Choices(listing).add("重選日期",schedule,item))
  async def save(j):
    stamp = todos.local(due).strftime("%Y-%m-%d %H:%M")
    await apply(j,listing.source,item,"schedule",stamp if cadence=="單次" else cadence+" "+stamp)
  await confirm(i,listing,f"取代未完成排程，原週期將改為{cadence}，下次提醒 {todos.display(due)}。",save)


def record_tags(item,expected=None,names=None,event=None,*,explore=False,toggle=False):
  listing = item["listing"]
  with listing.client.records._session(listing.source,write=names is not None) as (db,route):
    number = item["id"]
    row = db.execute("""SELECT edited_utc,message_id,content FROM record WHERE id=? AND space_id=1 AND author_id=?
      AND channel_id=? AND source_state!='pending'""",(number,str(listing.source.user_id),str(item["channel_id"]))).fetchone()
    current = [r[0] for r in db.execute("SELECT tag FROM record_tag WHERE record_id=? ORDER BY tag",(number,))]
    if (not row or any(row[k]!=item[k] for k in ("edited_utc","message_id","content"))
        or (expected is not None and current!=expected)):
      raise knowledge.Invalid("記錄或標籤已變更，請重新查閱。")
    if names is not None:
      return knowledge.change_tags(db,number,names,"toggle" if toggle else "replace",event)
    if not explore:
      return current
    origin = listing.client.router.by_id.get(int(item["channel_id"]))
    key = ai_queue.CHANNELS.get(origin.name) if origin else None
    if not key:
      return current,None,None,[],False
    ready = db.execute("""SELECT id,answer FROM llm_response WHERE record_id=? AND state='ready'
      AND source_edited_utc IS ? ORDER BY version DESC LIMIT 1""",(number,row["edited_utc"])).fetchone()
    words = [r[0] for r in db.execute("""SELECT t.name FROM llm_keyword k JOIN tag t ON t.id=k.tag_id
      WHERE k.response_id=? ORDER BY k.rank""",(ready["id"],))] if ready else []
    enabled = bool(ai_queue.eligible(row["content"]) and db.execute("""SELECT 1 FROM llm_setting
      WHERE channel=? AND enabled=1 AND NOT EXISTS(SELECT 1 FROM llm_response
      WHERE record_id=? AND error_code='optout')""",(key,number)).fetchone())
    return current,key,ready,words,enabled


class TagsForm(discord.ui.Modal):
  def __init__(self,item,current):
    super().__init__(title=f"記錄 #{item['id']} 標籤",timeout=600)
    self.item,self.current = item,current
    self.add_item(discord.ui.TextInput(label="每行一個。新增、刪行或合併成同名標籤",required=False,
      style=discord.TextStyle.paragraph,default="\n".join(current),max_length=400))

  async def on_submit(self,i):
    listing = self.item["listing"]
    if not await allowed(i,listing):
      return
    try:
      words = [knowledge.normalize(x) for x in self.children[0].value.splitlines() if x.strip()]
      names = list({v.casefold():v for v in words}.values())
      if len(names)>10:
        raise knowledge.Invalid("最多 10 個標籤。")
    except knowledge.Invalid as e:
      return await navigation.reply(i,str(e),Choices(listing).add("修改標籤",tags,self.item,True))
    async def save(j):
      try:
        msg = await asyncio.to_thread(record_tags,self.item,self.current,names,j.id)
      except knowledge.Invalid as e:
        msg = str(e)
      await j.response.edit_message(content=msg,view=None)
      from .list_ui import tags_changed
      await tags_changed(j.client,self.item["id"],j)
    await confirm(i,listing,"此筆原標籤："+("、".join(self.current) or "無")+"\n改為："+("、".join(names) or "無"),save)


def tag_choices(item,selected,words):
  listing = item["listing"]
  menu = Choices(listing)
  seen = set()
  for word in selected+words:
    if word.casefold() in seen:
      continue
    if len(seen)>=20:
      break
    seen.add(word.casefold())
    active = word in selected
    menu.add(("✓ " if active else "")+word,choose_tag,item,word,list(dict.fromkeys(selected+words))[:20])
    if active:
      menu.children[-1].style = discord.ButtonStyle.success
  menu.add("手動編輯",tags,item,True)
  menu.add("再探索",tags,item,False,words)
  return menu


async def choose_tag(i,item,word,words):
  from .list_ui import tags_changed
  try:
    msg = await asyncio.to_thread(record_tags,item,names=[word],event=i.id,toggle=True)
    current = await asyncio.to_thread(record_tags,item)
  except knowledge.Invalid as e:
    return await navigation.reply(i,str(e))
  await i.response.edit_message(view=tag_choices(item,current,words))
  await tags_changed(i.client,item["id"],i)
  if "略過 0 個" not in msg:
    await i.followup.send(msg,ephemeral=True)


async def tags(i,item,manual=False,previous=None):
  from dataclasses import replace
  listing = item["listing"]
  try:
    current,key,ready,words,enabled = await asyncio.to_thread(record_tags,item,explore=True)
  except knowledge.Invalid as e:
    return await navigation.reply(i,str(e))
  if manual or not key:
    return await i.response.send_modal(TagsForm(item,current))
  origin = replace(listing.source,channel_id=int(item["channel_id"]))
  await i.response.defer(ephemeral=True,thinking=True)
  number = item["id"]
  if not current and not ready and previous is None:
    status = await i.client.queue_analysis(origin,number,retry=True,quiet=True)
    menu = Choices(listing).add("手動加標籤",tags,item,True)
    return await navigation.reply(i,status or "無法在原頻道啟動 AI，請確認私人頻道權限。",menu,deferred=True)
  note = "沿用原回答的關鍵字。"
  if current or previous is not None:
    from .discord_adapter import private_channel
    def authorized():
      channel = i.client.get_channel(origin.channel_id)
      return (i.client.interaction_source(i)==listing.source and channel and
              channel.guild.id==origin.guild_id and private_channel(channel,origin,i.client.user.id))
    if not enabled or not authorized():
      note = "這筆記錄目前無法送 AI，仍可手動編輯標籤。"
    elif i.client.ai.slots.locked():
      note = "AI 忙碌中，稍後可按「再探索」。"
    else:
      try:
        async with i.client.ai.slots:
          result = await analysis.explore_tags(key,item["content"],current,previous or words)
        if not authorized():
          return
        updated,_,_,_,enabled = await asyncio.to_thread(record_tags,item,explore=True)
        if not enabled or updated!=current:
          return await navigation.reply(i,"標籤或 AI 設定已變更，請重新開啟。",deferred=True)
        blocked = {w.casefold() for w in current+(previous or [])}
        fresh = [w for w in result.keywords if w.casefold() not in blocked]
        if fresh:
          words = fresh
        note = result.answer if fresh else "這輪沒有新建議，可調整標籤後再探索。"
      except knowledge.Invalid as error:
        return await navigation.reply(i,str(error),deferred=True)
      except llm.LLMError as error:
        note = str(error)
  text = f"**記錄 #{number}**\n{item['content']}\n\n{note}\n綠色 ✓ 為已選標籤，點選可加入或移除。"
  await navigation.reply(i,text,tag_choices(item,current,words),deferred=True)


def current_discussion(item):
  listing = item["listing"]
  with listing.client.records._session(listing.source) as (db,route):
    row = db.execute("""SELECT r.content,r.edited_utc FROM discussion d
      JOIN llm_response a ON a.id=d.response_id JOIN record r ON r.id=a.record_id
      WHERE d.id=? AND d.thread_id=? AND r.id=? AND r.space_id=1 AND r.author_id=?
      AND r.source_state!='pending'""",(item["discussion_id"],item["thread"],item["id"],
      str(listing.source.user_id))).fetchone()
    return row and row["content"]==item["content"] and row["edited_utc"]==item["edited_utc"]


async def rename(i,item):
  from .knowledge_ui import parent_source
  listing = item["listing"]
  thread = i.client.get_channel(int(item["thread"]))
  def valid(j):
    return (thread and parent_source(j.client,thread,j.user)==listing.source
            and thread.name==f"討論 #{item['id']}" and not thread.archived)
  if not valid(i):
    return await navigation.reply(i,"只補上未封存、仍使用預設名稱的私人討論串。請先開啟原討論。")
  async def save(j):
    if not valid(j) or not await asyncio.to_thread(current_discussion,item):
      return await navigation.reply(j,"討論已變更，請重新查閱。")
    try:
      await thread.edit(name=item["title"])
      await j.response.edit_message(content="已更新討論標題。",view=None)
    except discord.HTTPException:
      await navigation.reply(j,"改名失敗，請核對權限後再按「補標題」。")
  await confirm(i,listing,f"將「{thread.name}」改為「{item['title']}」？",save)
