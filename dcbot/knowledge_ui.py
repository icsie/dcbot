"""持久元件僅攜帶識別碼，每次操作重新核對來源。"""
import asyncio
import discord

from . import discussion, knowledge, llm, study
from . import navigation
from .routing import Source


async def reply(i,text,view=None):
  await navigation.reply(i,text,view,deferred=i.response.is_done())


class Controls(discord.ui.View):
  def __init__(self, channel):
    super().__init__(timeout=None)
    self.channel = channel

  def add(self, label, action, key=0, value=0, selected=False):
    self.add_item(Control(discord.ui.Button(label=label,
      style=discord.ButtonStyle.success if selected else discord.ButtonStyle.secondary,
      custom_id=f"kb:{action}:{key}:{value}:{self.channel}")))
    return self


class Control(discord.ui.DynamicItem[discord.ui.Button],
              template=r"kb:(?P<op>[a-z]+):(?P<key>\d+):(?P<value>\d+):(?P<channel>\d+)"):
  @classmethod
  async def from_custom_id(cls, interaction, item, match):
    return cls(item)

  async def callback(self, interaction):
    _, op, key, value, channel = self.item.custom_id.split(":")
    await dispatch(interaction, op, int(key), int(value), int(channel))


class Custom(discord.ui.Modal, title="自訂標籤"):
  name = discord.ui.TextInput(label="名稱（可含空格）", max_length=32)

  def __init__(self, job, channel, original):
    super().__init__()
    self.job, self.channel, self.original = job, channel, original

  async def on_submit(self, interaction):
    await dispatch(interaction, "custom", self.job, self.name.value, self.channel, self.original)


def answer_view(channel, job, data):
  row, options, matches, count, _, key = data
  view = Controls(channel)
  for t in options:
    hits = t["click_count"]
    mark = "✓ " if t["selected"] else "常用 " if hits>=3 else "新 " if hits==0 else ""
    view.add(f"{t['rank']}. {mark}{t['name']} · {hits}", "toggle", job, t["id"], t["selected"])
  for label, op in ((f"全部加入 ({count}/10)","all"),("自訂標籤","modal"),
                    (f"相關記錄 ({len(matches)})","related"),("查看原文","original"),
                    ("重新生成","regen"),("深入討論","discuss")):
    view.add(label, op, job)
  if key=="study":
    for label,op in (("建立複習","create"),("產生練習題","practice"),("測驗我","quiz")):
      view.add(label, op, job)
  return view


def card_view(channel, result):
  if isinstance(result,str):
    menu = Controls(channel) if result.startswith("學習卡 ") else None
    if menu:
      for label,op in (("開始複習","start"),("隨機測驗","random"),("查看弱項","weak")):
        menu.add(label,op)
    return result, menu
  text,n,stamp,revealed = result
  menu = Controls(channel)
  if revealed:
    for label,op in (("忘記了","forgot"),("普通","normal"),("已熟悉","familiar")):
      menu.add(label,op,n,stamp)
  else:
    menu.add("查看答案","answer",n,stamp)
  return text,menu


def parent_source(client, thread, user):
  from .discord_adapter import private_channel
  if not isinstance(thread,discord.Thread) or thread.parent_id!=client.channels["ai"]:
    return
  source = Source(user.id,thread.guild.id,thread.parent_id,user.bot,False)
  if (client.router.resolve(source) and thread.is_private() and thread.owner_id==client.user.id
      and private_channel(thread.parent,source,client.user.id)):
    return source


async def dispatch(i, op, key, value, channel, original=None):
  client = i.client
  if i.channel_id!=channel or i.guild_id!=client.admin_source.guild_id:
    return await reply(i,"無法操作此選單。")
  source = client.interaction_source(i)
  try:
    if op in ("study","todos"):
      source = parent_source(client,i.channel,i.user)
      if not source or i.channel_id!=key:
        raise knowledge.Invalid("討論來源不符。")
      result = await asyncio.to_thread(discussion.context,client.records,source,key,
        export=op,version=value,channels=client.channels)
      return await reply(i,result)
    if not source:
      raise knowledge.Invalid("無法操作此選單。")
    if op in ("start","random","weak","answer","forgot","normal","familiar","create","quiz","practice"):
      action = {"start":"開始複習","random":"隨機測驗","weak":"查看弱項"}.get(op,op)
      result = await asyncio.to_thread(study.cards,client.records,source,client.health.clock(),
                                       action,key,value,i.message.id)
      return await reply(i,*card_view(channel,result))
    original = original or i.message
    nested = op in ("read","link","ignore","confirm","merge","begin")
    args = client.records,source,key,None if nested else original.id
    if op=="modal":
      await asyncio.to_thread(knowledge.operate,*args)
      return await i.response.send_modal(Custom(key,channel,original))
    await i.response.defer(ephemeral=True,thinking=True)
    async with client.knowledge_lock:
      if op in ("toggle","custom","all"):
        data = await asyncio.to_thread(knowledge.operate,*args,op,value,i.id)
        from .list_ui import tags_changed
        await asyncio.gather(original.edit(view=answer_view(channel,key,data)),
          tags_changed(client,data[0]["record_id"],i))
        return await reply(i,data[4]+f" 相關 {len(data[2])} 筆。")
      if op in ("read","link","ignore"):
        return await reply(i,await asyncio.to_thread(knowledge.operate,*args,op,value))
      data = await asyncio.to_thread(knowledge.operate,*args)
    row,_,matches,_,_,_ = data
    if op=="original":
      return await reply(i,row["content"])
    if op=="regen":
      await client.queue_analysis(source,row["record_id"],retry=(row["version"],))
      return await reply(i,"已處理重新生成要求，請查看原頻道。")
    menu = Controls(channel)
    if op=="related":
      lines = []
      for _,n,words,content in matches[:3]:
        lines.append(f"#{n}｜{words}｜{content[:65]}")
        for label,action in (("查看","read"),("關聯","confirm"),("合併討論","merge"),("忽略","ignore")):
          menu.add(f"{label} #{n}",action,key,n)
      return await reply(i,"\n".join(lines) or "尚無相關記錄。",menu if lines else None)
    if op=="confirm":
      return await reply(i,f"確認關聯 #{row['record_id']} 和 #{value}？",
                         menu.add("確認建立關聯","link",key,value))
    if op in ("discuss","merge"):
      extra = f"及 #{value} 原文" if value else ""
      name = await asyncio.to_thread(discussion.next_title,client.records,source,key)
      return await reply(i,f"將在私人 #ai討論 建立「{name}」。每次提問會送出 #{row['record_id']} 原文、"
                         f"回答、已採用標籤{extra}及最近 7 則對話至地端模型。",
                         menu.add("確認開始","begin",key,value))
    if op=="begin":
      from .discord_adapter import private_channel
      if value:
        await asyncio.to_thread(knowledge.operate,*args,"merge",value)
      parent = client.get_channel(client.channels["ai"])
      if not private_channel(parent,source,client.user.id) or parent.guild.id!=source.guild_id:
        raise knowledge.Invalid("#ai討論 未通過私人權限檢查。")
      name = await asyncio.to_thread(discussion.next_title,client.records,source,key)
      thread = await parent.create_thread(name=name,
        type=discord.ChannelType.private_thread,invitable=False)
      await asyncio.to_thread(discussion.begin,client.records,source,key,thread.id,value)
      await thread.add_user(i.user)
      await thread.send("直接提問，或輸入「整理摘要」「轉成待辦」「加入學習」「結束討論」。")
      return await reply(i,f"已建立 <#{thread.id}>。")
  except knowledge.Invalid as error:
    await reply(i,str(error))
  except discord.DiscordException:
    await reply(i,"Discord 操作失敗，請檢查私人頻道及討論串權限。")


async def remind(client,channel,source):
  from .discord_adapter import private_channel
  while private_channel(channel,source,client.user.id):
    card = await asyncio.to_thread(study.cards,client.records,source,client.health.clock(),"claim")
    if not card:
      break
    text,view = card_view(source.channel_id,card)
    try:
      if not private_channel(channel,source,client.user.id):
        raise PermissionError
      sent = await channel.send(text,view=view,allowed_mentions=discord.AllowedMentions.none(),
                                suppress_embeds=True)
    except (discord.Forbidden, PermissionError):
      await asyncio.to_thread(study.settle,client.records,source,card[1],card[2],None)
      break
    except discord.DiscordException as exc:
      await asyncio.to_thread(client.health.error,"複習",type(exc).__name__)
      break
    await asyncio.to_thread(study.settle,client.records,source,card[1],card[2],sent.id)


async def thread_message(client,message):
  thread = message.channel
  if message.webhook_id or not (source:=parent_source(client,thread,message.author)):
    return
  text = message.content.strip()
  if not text or text.startswith(("!","/")):
    return
  async def send(content,view=None):
    for start in range(0,len(content),900):
      if not parent_source(client,thread,message.author):
        return
      await thread.send(content[start:start+900],allowed_mentions=discord.AllowedMentions.none(),
                        suppress_embeds=True,view=view if start+900>=len(content) else None)
  async def run(**kwargs):
    return await asyncio.to_thread(discussion.context,client.records,source,thread.id,
                                   channels=client.channels,**kwargs)
  async def check_continuation():
    if parent_source(client,thread,message.author)!=source:
      raise knowledge.Invalid("討論權限已變更。")
    await run(validate_only=True)

  if client.dialog_lock.locked() or client.ai.slots.locked():
    return await send("AI 忙碌中，請稍後重新提問。")
  async with client.dialog_lock, client.ai.slots:
    try:
      if text=="結束討論":
        await send(await run(close=True))
        await thread.edit(archived=True)
        return
      if text in ("轉成待辦","加入學習"):
        op = "todos" if text=="轉成待辦" else "study"
        draft,version = await run(export=op)
        return await send("預覽\n"+draft,Controls(thread.id).add("確認"+text,op,thread.id,version))
      context = await run(question=text,event=message.id)
      if context:
        summary = text=="整理摘要"
        prompt = "以繁體中文整理討論摘要與下一步。" if summary else "依提供的資料以繁體中文回答最後一個問題。"
        result = await llm.complete(context,system=llm.LANGUAGE + prompt+
          "請一次完整說明，必要時詳列步驟與範例，不要要求使用者輸入繼續。",parts=3,before_continue=check_continuation)
        await send(await run(answer=result,event=message.id,summary=summary))
    except (knowledge.Invalid,llm.LLMError) as error:
      await send(str(error))
