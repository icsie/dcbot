"""v1.2 U01–U08：合成私人訊息、按鈕與指令，不連線 Discord。"""

import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

from dcbot import guide, navigation, slash, recent
from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient
from dcbot.routing import ROUTES
from dcbot.storage import initialize_database, open_database


class GuideTests(unittest.TestCase):
  def test_U01_aliases_and_topics(self):
    for text in ("help", "HELP", "幫助", "使用說明", "指令"):
      self.assertEqual(guide.request(text), "")
    for term, key in (("刪除", "delete"), ("健身", "rules"), ("備份", "backup"),
                      ("規則", "rules"), ("提醒", "remind")):
      self.assertEqual(guide.topic_for(guide.request("help " + term)), key)
    self.assertIn("找不到", guide.page("管理", "xyz123"))

  def test_U07_questions_not_notes(self):
    for question in ("如何修改待辦？", "怎麼刪除待辦事項"):
      self.assertIn("待確認", guide.page("待辦", guide.request(question)))
    for text, term in (("如何刪除？", "刪除"), ("請問，如何刪除錯誤訊息？", "刪除"),
                       ("怎麼新增規則？", "規則"), ("如何關閉提醒？", "提醒"),
                       ("怎麼查看健身紀錄？", "查詢")):
      self.assertEqual(guide.request(text), term)
    for text in ("今天研究如何刪除訊息", "helpful", "如何刪除是會議議題", "健身 舉啞鈴完成",
                 "如何做好深蹲？", "搜尋 help", "指令稿", "如何刪除？\n第二行"):
      self.assertIsNone(guide.request(text))


class NavigationTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
    self.root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.s = s = replace(load_settings(template, require_token=False), data_dir=self.root)
    initialize_database(self.root, s.owner_id, s.guild_id)
    await self.restart()
    self.owner = SimpleNamespace(id=s.owner_id, bot=False)
    self.guild = SimpleNamespace(id=s.guild_id)
    self.channels = {}
    for key, number in s.channels.items():
      ch = Mock(spec=discord.TextChannel)
      ch.id, ch.guild = number, self.guild
      ch.send = AsyncMock()
      ch.overwrites = {
        Mock(id=s.guild_id): discord.PermissionOverwrite(view_channel=False),
        Mock(id=s.owner_id): discord.PermissionOverwrite(view_channel=True),
      }
      self.channels[key] = ch
    self.db = self.enterContext(closing(open_database(self.root / "dcbot.sqlite3")))
    self.seq = 100

  async def restart(self):
    self.client = await self.enterAsyncContext(RecordClient(self.s))
    self.client._connection.user = Mock(id=999)

  async def post(self, key, text, attachments=()):
    self.seq += 1
    ch = self.channels[key]
    ch.send.reset_mock()
    message = SimpleNamespace(id=self.seq, author=self.owner, guild=self.guild, channel=ch,
                              content=text, attachments=attachments, webhook_id=None, reference=None,
                              created_at=datetime.now(self.s.timezone))
    await self.client.on_message(message)
    return ch.send.await_args

  def interaction(self, key="admin"):
    ch = self.channels[key]
    return SimpleNamespace(client=self.client, channel=ch, channel_id=ch.id, guild_id=self.guild.id,
                           user=self.owner, response=AsyncMock(), followup=AsyncMock())

  async def click(self, view, label, key="admin", interaction=None):
    i = interaction or self.interaction(key)
    button = next(b for b in view.walk_children() if getattr(b,"label",None) == label)
    await button.callback(i)
    return i.response.send_message.await_args

  async def invoke(self, name, key="admin", **kwargs):
    i = self.interaction(key)
    cmd = self.client.tree.get_command(name, guild=discord.Object(id=self.guild.id))
    await cmd.callback(i, **kwargs)
    return i.response.send_message.await_args

  async def missing(self, key, message_id):
    ch = self.channels["admin"]
    ch.send.reset_mock()
    event = SimpleNamespace(message_id=message_id, channel_id=self.channels[key].id, guild_id=self.guild.id)
    with patch.object(self.client, "get_channel", return_value=ch):
      await self.client.on_raw_message_delete(event)
    return ch.send.await_args.kwargs["view"]

  async def test_K08_ai_confirmation(self):
    first = (await self.post("admin", "啟用AI 想法")).kwargs["view"]
    self.assertEqual([b.label for b in first.children], ["確認啟用", "取消"])
    self.assertIn("#想法 停用", (await self.post("admin", "AI狀態")).args[0])
    i = self.interaction()
    await self.click(first, "取消", interaction=i)
    self.assertIsNone(i.response.edit_message.await_args.kwargs["view"])
    self.assertIn("請先", (await self.post("admin", "確認啟用AI 想法")).args[0])
    current = (await self.post("admin", "啟用AI #想法")).kwargs["view"]
    await self.click(first, "確認啟用", interaction=i)
    self.assertIn("失效", i.response.edit_message.await_args.kwargs["content"])
    denied = self.interaction()
    denied.user = SimpleNamespace(id=99999,bot=False)
    await self.click(current, "確認啟用", interaction=denied)
    self.assertIn("#想法 停用", (await self.post("admin", "AI狀態")).args[0])
    await self.click(current, "確認啟用", interaction=i)
    self.assertIn("#想法 啟用", (await self.post("admin", "AI狀態")).args[0])
    panel = (await self.click(navigation.panel(self.client), "AI 管理")).kwargs["view"]
    study = (await self.click(panel, "啟用學習")).kwargs["view"]
    await self.click(study, "確認啟用", interaction=i)
    self.assertIn("#學習 啟用", (await self.post("admin", "AI狀態")).args[0])

  def list_text(self, message):
    return "\n".join(c.content for c in message.kwargs["view"].children
                     if isinstance(c,discord.ui.TextDisplay))

  async def test_U11_U12_U13_cross_record_and_controls(self):
    await self.post("life","輪胎檢查")
    for key in ROUTES:
      call = await self.invoke("list",key,record=1)
      self.assertIn("輪胎檢查",self.list_text(call))
    self.assertIn("正整數",(await self.post("life","/list 0")).args[0])
    self.assertIn("其中一項",(await self.invoke("list","admin",page=1,record=1)).args[0])
    call = await self.post("admin","/list 1")
    view = call.kwargs["view"]
    self.assertIn("逾時",self.list_text(call))
    buttons = view.children[2].children
    self.assertEqual([b.label for b in buttons],["原文","標籤",None,"修改","刪除"])
    self.assertTrue(buttons[2].url.endswith("/101"))
    self.assertEqual(str(buttons[2].emoji),"🔗")
    await self.edit_list(view,"admin","輪胎對調")
    edit = self.channels["admin"].send.return_value.edit.await_args
    self.assertIn("輪胎對調",self.list_text(edit))
    await self.restart()
    self.assertIn("輪胎對調",self.list_text(await self.post("work","記錄 1")))

  async def test_U12_U14_U24_page_and_management(self):
    for n in range(11):
      await self.post("life",f"測試{n}")
    for key in ROUTES:
      for cmd in ("status","rules","report"):
        response = await self.invoke(cmd,key)
        self.assertTrue(response.kwargs["ephemeral"])
        self.assertNotIn("請在私人",response.args[0])
    i = self.interaction("work")
    i.edit_original_response = AsyncMock()
    await self.client.tree.get_command("list",guild=discord.Object(id=self.guild.id)).callback(i,page=2)
    # 工作沒有記錄，直接改用生活。
    self.assertIn("沒有",i.response.send_message.await_args.args[0])
    i = self.interaction("life")
    i.edit_original_response = AsyncMock()
    await self.client.tree.get_command("list",guild=discord.Object(id=self.guild.id)).callback(i,page=2)
    view = i.response.send_message.await_args.kwargs["view"]
    await self.delete_list(view,"life")
    self.assertIn("第 1 頁",self.list_text(i.edit_original_response.await_args))
    self.assertIn("測試10",self.list_text(i.edit_original_response.await_args))

  async def test_U15_U19_U21_tags_and_filter(self):
    await self.post("life","汽車輪胎")
    await self.post("work","汽車輪胎報價")
    i = self.interaction("life")
    await self.click((await self.invoke("list","life")).kwargs["view"],"標籤","life",i)
    form = i.response.send_modal.await_args.args[0]
    form.children[0]._value = "Car\ncar\nTire"
    await form.on_submit(i)
    j = self.interaction("life")
    j.id = 990
    confirm = i.response.send_message.await_args.kwargs["view"]
    await self.click(confirm,"確認","life",j)
    await self.click(confirm,"確認","life",j)
    self.assertEqual(self.db.execute("SELECT count(*) FROM tag_event").fetchone()[0],2)
    self.assertIn("報價",self.list_text(await self.post("search","相關 1")))
    self.assertIn("汽車輪胎",self.list_text(await self.post("search","標籤 Car")))
    result = await self.invoke("search","life",keyword="汽車")
    menu = await self.click(result.kwargs["view"],"篩選","life")
    await self.click(menu.kwargs["view"],"設定篩選","life",i)
    form = i.response.send_modal.await_args.args[0]
    for field,value in zip(form.children,["生活","2020-01-01","2099-01-01","Tire"]):
      field._value = value
    await form.on_submit(i)
    result = i.response.send_message.await_args
    self.assertIn("共 1 筆",self.list_text(result))
    self.assertNotIn("報價",self.list_text(result))
    menu = await self.click(result.kwargs["view"],"篩選","life")
    cleared = await self.click(menu.kwargs["view"],"清除條件","life")
    self.assertIn("共 2 筆",self.list_text(cleared))

  async def test_U16_U22_rule_form(self):
    i = self.interaction()
    await self.click((await self.invoke("list")).kwargs["view"],"新增規則",interaction=i)
    form = i.response.send_modal.await_args.args[0]
    for field,value in zip(form.children,["健身","舉啞鈴","每天","2026-12-01"]):
      field._value = value
    await form.on_submit(i)
    confirm = i.response.send_message.await_args.kwargs["view"]
    self.assertFalse(self.db.execute("SELECT * FROM life_rule").fetchall())
    await self.click(confirm,"確認")
    await self.click(confirm,"確認")
    self.assertEqual(self.db.execute("SELECT starts FROM life_rule").fetchall(),[("2026-12-01",)])
    menu = await self.click((await self.invoke("list")).kwargs["view"],"排序與篩選")
    self.assertIn("舉啞鈴",self.list_text(await self.click(menu.kwargs["view"],"啟用")))
    self.assertIn("沒有",(await self.click(menu.kwargs["view"],"暫停")).args[0])

  async def test_U17_U22_schedule_filter(self):
    await self.post("todos","買水果")
    view = (await self.invoke("list","todos")).kwargs["view"]
    menu = await self.click(view,"改期","todos")
    preview = await self.click(menu.kwargs["view"],"明天","todos")
    self.assertIn("單次",preview.args[0])
    await self.click(preview.kwargs["view"],"確認","todos")
    view = (await self.invoke("list","todos")).kwargs["view"]
    await self.click(view,"完成","todos")
    menu = await self.invoke("list","todos")
    completed = await self.click(menu.kwargs["view"],"已完成","todos")
    self.assertIn("買水果",self.list_text(completed))
    self.assertNotIn("完成",[b.label for b in completed.kwargs["view"].children[2].children])

  async def test_U18_U20_retry_pending(self):
    with patch.object(self.client,"queue_analysis",new_callable=AsyncMock) as submit:
      await self.post("ideas","AI 33")
      self.assertTrue(submit.await_args.kwargs["retry"])
      await self.post("ideas","AI 33 筆記")
    self.assertEqual(self.db.execute("SELECT content FROM record").fetchall(),[("AI 33 筆記",)])
    view = await self.missing("ideas",102)
    self.assertIn("AI 33 筆記",(await self.click(view,"查看原文")).args[0])
    await self.restart()
    menu = await self.click(navigation.panel(self.client),"待確認")
    self.assertIn("#1",menu.args[0])

  async def test_U23_favorites_persist(self):
    async def home():
      return (await self.click(navigation.panel(self.client),"我的常用")).kwargs["view"]
    manage = await self.click(await home(),"管理常用")
    await self.click(manage.kwargs["view"],"收藏 今日總覽")
    await self.restart()
    self.assertTrue((await self.click(await home(),"今日總覽")).kwargs["ephemeral"])
    manage = await self.click(await home(),"管理常用")
    await self.click(manage.kwargs["view"],"移除 今日總覽")
    self.assertFalse(navigation.preferences(self.client))

  async def test_U25_discussion_title(self):
    from dcbot import discussion
    self.assertEqual(discussion.title(37,"請問汽車輪胎對調時機？"),"#37 汽車輪胎對調時機")
    self.assertNotIn("private",discussion.title(1,"https://private.test token=private"))
    await self.post("study","Python 協程")
    with self.db:
      self.db.execute("INSERT INTO llm_response(record_id,version,model,state) VALUES(1,1,'test','ready')")
      self.db.executemany("INSERT INTO discussion(response_id,thread_id) VALUES(1,?)",[("555",),("556",)])
    await self.restart()
    call = await self.invoke("list","ai")
    self.assertIn("#1 Python 協程 · 2",self.list_text(call))
    self.assertEqual(self.list_text(call).count("Python 協程"),2)

  async def test_U12_U24_two_messages_and_failure(self):
    for n in range(6):
      await self.post("inbox",f"測試內容{n}")
    i = self.interaction("inbox")
    i.edit_original_response = AsyncMock()
    await self.client.tree.get_command("list",guild=discord.Object(id=self.guild.id)).callback(i)
    first = i.response.send_message.await_args.kwargs["view"]
    second = i.followup.send.return_value
    await self.delete_list(first,"inbox")
    self.assertIn("測試內容0",self.list_text(i.edit_original_response.await_args))
    self.assertIn("無記錄",self.list_text(second.edit.await_args))
    updated = i.edit_original_response.await_args.kwargs["view"]
    i.edit_original_response.side_effect = OSError
    await self.edit_list(updated,"inbox","保留已儲存的修改")
    self.assertEqual(self.db.execute("SELECT count(*) FROM record WHERE content='保留已儲存的修改'").fetchone()[0],1)

  async def test_U25_legacy_preview_failure_and_retry(self):
    await self.post("study","測試主題")
    with self.db:
      self.db.execute("INSERT INTO llm_response(record_id,version,model,state,answer) VALUES(1,1,'test','ready','## 協程與執行緒比較')")
      self.db.execute("INSERT INTO discussion(response_id,thread_id) VALUES(1,'555')")
    thread = Mock(spec=discord.Thread)
    thread.name,thread.archived = "討論 #1",False
    thread.parent_id,thread.parent = self.channels["ai"].id,self.channels["ai"]
    thread.guild,thread.owner_id = self.guild,999
    thread.is_private.return_value = True
    thread.edit = AsyncMock(side_effect=[discord.Forbidden(SimpleNamespace(status=403,reason="Denied"),"Denied"),None])
    with patch.object(self.client,"get_channel",return_value=thread):
      view = (await self.invoke("list","ai")).kwargs["view"]
      preview = await self.click(view,"補標題","ai")
      self.assertIn("協程與執行緒比較",preview.args[0])
      thread.edit.assert_not_called()
      msg = await self.click(preview.kwargs["view"],"確認","ai")
      self.assertIn("失敗",msg.args[0])
      preview = await self.click(view,"補標題","ai")
      await self.click(preview.kwargs["view"],"確認","ai")
      thread.edit.assert_awaited_with(name="#1 協程與執行緒比較")
      thread.name = "自訂名稱"
      self.assertIn("預設名稱",(await self.click(view,"補標題","ai")).args[0])

  async def test_U11_oversized_page(self):
    self.assertIn("頁碼",(await self.post("life","清單 999999999999999999")).args[0])
    self.assertEqual(self.db.execute("SELECT count(*) FROM record").fetchone()[0],0)

  async def test_U09_lists_all_routes(self):
    for key in ROUTES:
      message = await self.invoke("list",key)
      self.assertTrue(message.kwargs["ephemeral"])
      if key=="admin":
        self.assertIn("操作面板",message.args[0])
      else:
        self.assertIn("沒有",message.args[0])
        self.assertIn("沒有",(await self.post(key,"清單")).args[0])
    self.assertEqual(self.db.execute("SELECT count(*) FROM record").fetchone()[0],0)
    await self.post("life","其他頻道")
    for n in range(12):
      await self.post("inbox",f"第{n}筆")
    await self.post("inbox","清單")
    a,b = self.channels["inbox"].send.await_args_list
    self.assertIn("第11筆",self.list_text(a))
    self.assertIn("第2筆",self.list_text(b))
    self.assertNotIn("第1筆",self.list_text(b))
    self.assertNotIn("其他頻道",self.list_text(await self.post("inbox","清單 2")))
    self.assertIn("其他頻道",self.list_text(await self.invoke("list","search",page=2)))
    self.assertIn("第11筆",(await self.click(a.kwargs["view"],"原文","inbox")).args[0])
    second = await self.click(b.kwargs["view"],"下一頁","inbox")
    self.assertIn("第1筆",self.list_text(second))
    self.assertTrue(second.kwargs["ephemeral"])

  async def test_U09_inline_layout(self):
    for n in range(21):
      await self.post("todos",f"買東西{n}")
    i = self.interaction("todos")
    await self.client.tree.get_command("list",guild=discord.Object(id=self.guild.id)).callback(i,page=2)
    for offset,call in enumerate([i.response.send_message.await_args,i.followup.send.await_args]):
      self.assertFalse(call.args)
      view = call.kwargs["view"]
      self.assertLessEqual(view.total_children_count,40)
      parts = view.to_components()
      for n in range(5):
        self.assertIn(f"買東西{10-offset*5-n}｜",parts[1+2*n]["content"])
        self.assertEqual([c["label"] for c in parts[2+2*n]["components"]],
                         ["完成","修改","改期","查看","刪除"])
    self.assertEqual([c["label"] for c in parts[-1]["components"]],["排序與篩選","上一頁","下一頁"])
    await view.children[4].children[0].callback(self.interaction("todos"))
    self.assertIn("買東西4",(await self.post("todos","完成記錄")).args[0])

  async def test_U09_todo_forms_and_done(self):
    await self.post("life","不同的記錄編號")
    await self.post("todos","原本")
    async def menu():
      return (await self.post("todos","清單")).kwargs["view"]
    for label,value in (("修改","更新"),("改期","每週 3")):
      i = self.interaction("todos")
      await self.click(await menu(),label,"todos",i)
      if label=="改期":
        await self.click(i.response.send_message.await_args.kwargs["view"],"自訂","todos",i)
      modal = i.response.send_modal.await_args.args[0]
      modal.value._value = value
      submit = self.interaction("todos")
      await modal.on_submit(submit)
      if label=="改期":
        await self.click(submit.response.send_message.await_args.kwargs["view"],"確認","todos")
    message = await self.invoke("list","todos")
    self.assertIn("更新",self.list_text(message))
    self.assertIn("每週",self.list_text(message))
    view = message.kwargs["view"]
    self.assertIn("完成",(await self.click(view,"完成","todos")).args[0])
    self.assertIn("變更",(await self.click(view,"完成","todos")).args[0])
    self.assertEqual(self.db.execute("SELECT count(*) FROM occurrence").fetchone()[0],1)
    self.assertIn("更新",(await self.post("todos","完成記錄")).args[0])
    self.assertIn("更新",self.list_text(await self.post("todos","清單")))

  async def test_U09_delete_and_permissions(self):
    await self.post("todos","待刪除")
    view = (await self.invoke("list","todos")).kwargs["view"]
    self.assertIn("無法",(await self.click(view,"刪除","life")).args[0])
    confirm = (await self.click(view,"刪除","todos")).kwargs["view"]
    await self.click(confirm,"取消","todos")
    self.assertIn("已結束",(await self.click(confirm,"確認永久刪除","todos")).args[0])
    confirm = (await self.click(view,"刪除","todos")).kwargs["view"]
    self.assertEqual(self.db.execute("SELECT count(*) FROM todo").fetchone()[0],1)
    i = self.interaction("todos")
    await self.click(confirm,"確認永久刪除","todos",i)
    i.response.edit_message.assert_awaited_once()
    self.assertEqual(self.db.execute("SELECT count(*) FROM todo").fetchone()[0],0)
    await self.post("todos","另一筆")
    self.assertIn("變更",(await self.click(view,"完成","todos")).args[0])
    self.assertIn("另一筆",self.list_text(await self.post("todos","清單")))

  async def test_U09_due_reschedule(self):
    await self.post("todos","原本")
    await self.post("todos","1")
    todos = self.client.todos
    from datetime import timedelta
    tomorrow = todos.clock()+timedelta(days=2)
    todos.clock = lambda: tomorrow
    ticket,_ = todos.claim(self.client.reminder_source)
    todos.settle(self.client.reminder_source,ticket,900)
    sent = await self.invoke("list","reminders")
    self.assertTrue(sent.kwargs["view"].children[2].children[0].url.endswith("/900"))
    src = self.client.todo_source
    row = recent.fetch(self.client.records,src,1)[0]
    self.assertIn("改為",recent.update(todos,src,row,"schedule","3"))
    self.assertIn("失效",todos.act(self.client.reminder_source,900,"OK"))
    self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())

  async def edit_list(self, view, key, value, label="修改"):
    i = self.interaction(key)
    await self.click(view,label,key,i)
    form = i.response.send_modal.await_args.args[0]
    form.value._value = value
    submit = self.interaction(key)
    await form.on_submit(submit)
    return submit.response.send_message.await_args

  async def delete_list(self, view, key, label="刪除"):
    warning = await self.click(view,label,key)
    i = self.interaction(key)
    await self.click(warning.kwargs["view"],"確認永久刪除",key,i)
    return i.response.edit_message.await_args.kwargs["content"]

  async def test_U10_interactive_search(self):
    await self.post("life","輪胎保養")
    for channel in ROUTES:
      result = await self.invoke("search",channel,keyword="輪胎")
      self.assertTrue(result.kwargs["ephemeral"])
      self.assertIn(f"<#{self.channels['life'].id}>",self.list_text(result))
      self.assertIn("輪胎保養",self.list_text(result))
    result = await self.invoke("search","search",keyword="輪胎")
    self.assertTrue(result.kwargs["ephemeral"])
    view = result.kwargs["view"]
    self.assertIn("已修改",(await self.edit_list(view,"search","輪胎對調")).args[0])
    updated = await self.invoke("search","search",keyword="輪胎")
    self.assertIn("輪胎對調",self.list_text(updated))
    self.assertIn("已刪除",await self.delete_list(updated.kwargs["view"],"search"))
    self.assertIn("0 筆",(await self.post("search","輪胎")).args[0])

  async def test_U10_search_from_admin_and_reminders(self):
    await self.post("life","輪胎保養")
    result = await self.invoke("search","admin",keyword="輪胎")
    view = result.kwargs["view"]
    self.assertIn("無法",(await self.click(view,"原文","work")).args[0])
    self.assertIn("已修改",(await self.edit_list(view,"admin","輪胎對調")).args[0])
    updated = await self.invoke("search","admin",keyword="輪胎")
    self.assertIn("輪胎對調",self.list_text(updated))
    result = await self.invoke("search","reminders",keyword="輪胎")
    self.assertIn("已刪除",await self.delete_list(result.kwargs["view"],"reminders"))
    await self.post("todos","買牛奶")
    result = await self.invoke("search","work",keyword="牛奶")
    self.assertIn("已修改",(await self.edit_list(result.kwargs["view"],"work","買豆漿")).args[0])
    self.assertIn("買豆漿",self.list_text(await self.invoke("list","todos")))

  async def test_U10_filtered_pages(self):
    for n in range(11):
      await self.post("inbox",f"輪胎{n}")
    await self.post("life","其他")
    last = await self.post("search","輪胎")
    second = await self.click(last.kwargs["view"],"下一頁","search")
    self.assertIn("共 11 筆",self.list_text(second))
    self.assertIn("輪胎0",self.list_text(second))
    self.assertNotIn("其他",self.list_text(second))

  async def test_U10_record_and_search(self):
    for n,key in enumerate(("inbox","work","life","study","ideas","favorites","ai"),1):
      await self.post(key,"初始")
      view = (await self.post(key,"清單")).kwargs["view"]
      self.assertIn("已修改",(await self.edit_list(view,key,"修正")).args[0])
      self.assertIn("變更",await self.delete_list(view,key))
      result = await self.invoke("list","search",record=n)
      self.assertIn("修正",self.list_text(result))
      self.assertIn("已修改",(await self.edit_list(result.kwargs["view"],"search","再修正")).args[0])
      view = (await self.invoke("list","search",record=n)).kwargs["view"]
      self.assertIn("已刪除",await self.delete_list(view,"search"))
      self.assertIn("找不到",(await self.invoke("list","search",record=n)).args[0])
    self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())

  async def test_U10_todo_from_search(self):
    await self.post("life","原始")
    await self.post("todos","記得買牛奶")
    view = (await self.invoke("list","search",record=2)).kwargs["view"]
    self.assertIn("已修改",(await self.edit_list(view,"search","改買豆漿")).args[0])
    self.assertIn("改買豆漿",self.list_text(await self.invoke("list","todos")))
    view = (await self.invoke("list","search",record=2)).kwargs["view"]
    self.assertIn("已刪除",await self.delete_list(view,"search"))
    self.assertIn("原始",self.list_text(await self.invoke("list","search")))

  async def test_U10_admin_rule_independent(self):
    preview = await self.post("admin","新增規則 健身 舉啞鈴 每天")
    await self.post("admin","確認規則 "+preview.args[0].split("「確認規則 ")[1].split("」")[0])
    await self.post("life","健身 舉啞鈴完成")
    view = (await self.invoke("list","admin")).kwargs["view"]
    preview = await self.edit_list(view,"admin","每2天")
    answer = await self.click(preview.kwargs["view"],"確認修改")
    self.assertIn("已修改規則",answer.args[0])
    self.assertIn("變更",await self.delete_list(view,"admin"))
    current = (await self.post("admin","清單")).kwargs["view"]
    self.assertIn("已刪除規則",await self.delete_list(current,"admin"))
    self.assertIn("舉啞鈴完成",self.list_text(await self.invoke("list","life")))

  async def test_U10_card_and_discussion(self):
    await self.post("study","來源筆記")
    with self.db:
      self.db.execute("INSERT INTO llm_response(record_id,version,model,state) VALUES(1,1,'test','ready')")
      self.db.execute("INSERT INTO discussion(response_id,thread_id) VALUES(1,'555')")
      self.db.execute("INSERT INTO study_card(response_id,question,answer,next_due) VALUES(1,'Q','A',1)")
      self.db.execute("INSERT INTO study_review(card_id,due,message_id) VALUES(1,1,'777')")
    view = (await self.invoke("list","ai")).kwargs["view"]
    self.assertIn("已修改",(await self.edit_list(view,"ai","新摘要","修改摘要")).args[0])
    view = (await self.invoke("list","ai")).kwargs["view"]
    self.assertIn("已刪除本機討論",await self.delete_list(view,"ai"))
    view = (await self.invoke("list","reminders")).kwargs["view"]
    self.assertIn("已刪除學習卡",await self.delete_list(view,"reminders","刪除學習卡"))
    self.assertIn("來源筆記",self.list_text(await self.invoke("list","study")))

  async def test_U02_all_routes_help_does_not_record(self):
    for key, route in ROUTES.items():
      response = await self.post(key, "help")
      self.assertIn("#" + route.name, response.args[0])
      menu = response.kwargs["view"]
      detail = await self.click(menu, "刪除記錄", key)
      self.assertIn("/list 12", detail.args[0])
      home = await self.click(detail.kwargs["view"], "返回主選單", key)
      self.assertIn("操作中心", home.args[0])
    await self.post("todos", "如何刪除錯誤訊息？")
    for table in ("todo", "record", "life_event", "todo_event"):
      self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
    await self.post("life", "今天研究如何刪除錯誤訊息")
    file = SimpleNamespace(id=2, filename="note", size=1, content_type="text/plain",
                           read=AsyncMock(return_value=b"a"))
    await self.post("life", "help", [file])
    self.assertEqual(self.db.execute("SELECT count(*) FROM record").fetchone()[0], 2)

  async def test_U03_cancel_keep_and_replay(self):
    await self.post("life", "私人記錄")
    menu = await self.missing("life", self.seq)
    self.assertIn("私人記錄", (await self.click(menu, "查看原文")).args[0])
    warning = await self.click(menu, "刪除記錄")
    self.assertIn("永久清除", warning.args[0])
    confirm = warning.kwargs["view"]
    await self.click(confirm, "取消")
    self.assertIn("結束", (await self.click(confirm, "確認永久刪除 #1")).args[0])
    self.assertIn("已保留", (await self.click(menu, "保留記錄")).args[0])
    self.assertIn("已處理", (await self.click(menu, "刪除記錄")).args[0])
    self.assertEqual(self.db.execute("SELECT source_state FROM record").fetchone()[0], "kept")

  async def test_U03_multiple_pending_after_restart(self):
    for n in range(5):
      await self.post("life", f"測試 {n}")
      await self.missing("life", self.seq)
    await self.restart()
    page = await self.click(navigation.panel(self.client),"待確認")
    page2 = await self.click(page.kwargs["view"], "下一頁")
    self.assertIn("#5", page2.args[0])
    item = await self.click(page2.kwargs["view"], "查看 #5")
    self.assertIn("測試 4", item.args[0])
    self.assertIn("已保留", (await self.click(item.kwargs["view"], "保留記錄")).args[0])

  async def test_U04_panel_reuse_and_persistent_buttons(self):
    ch = self.channels["admin"]
    pinned = []
    async def pins(**kwargs):
      for message in pinned:
        yield message
    ch.pins = pins
    message = SimpleNamespace(author=self.client.user, content=navigation.PANEL, pin=AsyncMock(),
                              jump_url="https://example.invalid/panel")
    ch.send.return_value = message
    await self.post("admin", "操作面板")
    message.pin.assert_awaited_once()
    first = ch.send.await_args_list[0].kwargs["view"]
    self.assertTrue(first.is_persistent())
    pinned.append(message)
    await self.restart()
    self.assertIn("已置頂", (await self.post("admin", "操作面板")).args[0])
    ch.send.assert_awaited_once()
    menu = navigation.panel(self.client)
    self.assertEqual([b.custom_id for b in first.children], [b.custom_id for b in menu.children])
    for button in menu.children:
      response = await self.click(menu, button.label)
      self.assertTrue(response.kwargs["ephemeral"])

  async def test_U04_pin_denied_and_help_fallback(self):
    ch = self.channels["admin"]
    async def pins(**kwargs):
      for item in []:
        yield item
    ch.pins = pins
    denied = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "blocked")
    ch.send.return_value = SimpleNamespace(pin=AsyncMock(side_effect=denied))
    self.assertIn("手動置頂", (await self.post("admin", "操作面板")).args[0])
    home = await self.post("admin", "help")
    self.assertIn("快速操作", (await self.click(home.kwargs["view"], "快速操作")).args[0])
    topic = await self.post("life", "help 刪除")
    urls = [b.url for b in topic.kwargs["view"].children if b.url]
    self.assertIn(f"https://discord.com/channels/{self.guild.id}/{ch.id}", urls)

  async def test_U04_U06_setup_hook(self):
    self.enterContext(patch.object(type(self.client.http),"get_guild_commands",new_callable=AsyncMock,return_value=[]))
    with patch.object(type(self.client.http), "upsert_guild_command", new_callable=AsyncMock) as send:
      await self.client.setup_hook()
      send.assert_not_awaited()
      self.assertTrue(any(view.is_persistent() and isinstance(view, navigation.Menu)
                          for view in self.client.persistent_views))
      self.client.scan.cancel()
      self.client.daily.cancel()

  async def test_U06_slow_sync_does_not_block_ready(self):
    gate, started = asyncio.Event(), asyncio.Event()
    async def slow(*args):
      started.set()
      await gate.wait()
      return []
    with (patch.object(self.client,"wait_until_ready",new_callable=AsyncMock),
          patch.object(type(self.client.http),"get_guild_commands",side_effect=slow),
          patch.object(type(self.client.http),"upsert_guild_command",new_callable=AsyncMock) as send):
      await asyncio.wait_for(self.client.setup_hook(),2)
      await asyncio.wait_for(started.wait(),2)
      await asyncio.wait_for(self.client.on_ready(),2)
      self.assertIn("操作中心",(await self.post("life","help")).args[0])
      self.assertFalse(self.client.command_sync.done())
      gate.set()
      await self.client.command_sync
      self.assertEqual(send.await_count,6)

  async def test_U06_only_changed_commands(self):
    commands = self.client.tree.get_commands(guild=discord.Object(id=self.s.guild_id))
    remote = [c.to_dict(self.client.tree) for c in commands]
    for body in remote:
      body["version"] = "123"
      for option in body["options"]:
        if not option.get("required"):
          option.pop("required",None)
    with (patch.object(type(self.client.http),"get_guild_commands",new_callable=AsyncMock,return_value=remote),
          patch.object(type(self.client.http),"upsert_guild_command",new_callable=AsyncMock) as send):
      self.assertEqual(await slash.register(self.client),0)
      send.assert_not_awaited()
      next(c for c in remote if c["name"]=="list")["options"].pop()
      self.assertEqual(await slash.register(self.client),1)
      self.assertEqual(send.await_args.args[-1]["name"],"list")

  async def test_U05_U08_fitness_and_delete(self):
    preview = await self.post("admin", "新增規則 健身 舉啞鈴 每天")
    token = preview.args[0].split("「確認規則 ")[1].split("」")[0]
    await self.post("admin", "確認規則 " + token)
    recorded = await self.post("life", "健身 舉啞鈴完成")
    message = self.seq
    shortcuts = recorded.kwargs["view"]
    self.assertIn("今天已完成", (await self.click(shortcuts, "查看狀態", "life")).args[0])
    self.assertIn("舉啞鈴完成", (await self.click(shortcuts, "查看原文", "life")).args[0])
    self.assertIn("舉啞鈴", self.list_text(await self.invoke("list","search",record=1)))
    await self.missing("life", message)
    pending = await self.click(navigation.panel(self.client),"待確認")
    item = await self.click(pending.kwargs["view"],"查看 #1")
    preview = await self.click(item.kwargs["view"], "刪除記錄")
    self.assertEqual(self.db.execute("SELECT count(*) FROM life_event").fetchone()[0], 1)
    answer = await self.click(preview.kwargs["view"], "確認永久刪除 #1")
    self.assertIn("已刪除", answer.args[0])
    self.assertIn("今天尚未完成", (await self.invoke("search", "search", keyword="健身狀態")).args[0])
    self.assertEqual(self.db.execute("SELECT count(*) FROM life_event").fetchone()[0], 0)
    self.network.assert_not_called()

  async def test_U06_slash_registration_and_read_only(self):
    tree = self.client.tree
    self.enterContext(patch.object(type(self.client.http),"get_guild_commands",new_callable=AsyncMock,return_value=[
      {"id":"9","type":1,"name":"delete","description":"在管理頻道核對待刪除的記錄，須另外確認"},
      {"id":"10","type":1,"name":"delete","description":"其他功能"},
      {"id":"11","type":1,"name":"other"}]))
    remove = self.enterContext(patch.object(type(self.client.http),"delete_guild_command",new_callable=AsyncMock))
    self.assertFalse(tree.get_commands())
    with patch.object(type(self.client.http), "upsert_guild_command", new_callable=AsyncMock) as send:
      await slash.register(self.client)
      self.assertEqual({c.args[-1]["name"] for c in send.await_args_list},
                       {"help", "list", "status", "rules", "search", "report"})
      remove.assert_awaited_once_with(self.client.application_id,self.guild.id,9)
      self.assertTrue(all(c.args[-2] == self.s.guild_id for c in send.await_args_list))
      send.side_effect = OSError
      await slash.register(self.client)
    self.assertIn("操作中心", (await self.post("admin", "help")).args[0])
    self.assertIn("刪除記錄", (await self.invoke("help", "life", topic="刪除")).args[0])
    for name in ("status", "rules", "report"):
      self.assertTrue((await self.invoke(name)).kwargs["ephemeral"])
      self.assertTrue((await self.invoke(name, "life")).kwargs["ephemeral"])
    await self.post("life", "原始")
    await self.invoke("search", "search", keyword="標籤 1 更動")
    self.assertFalse(self.db.execute("SELECT * FROM record_tag").fetchall())

  async def test_U08_permissions_rechecked(self):
    await self.post("life", "私人")
    menu = await self.missing("life", self.seq)
    for field, value in (("user", Mock(id=77, bot=False)), ("guild_id", 777),
                         ("channel_id", self.channels["life"].id)):
      i = self.interaction()
      setattr(i, field, value)
      self.assertIn("無法", (await self.click(menu, "保留記錄", interaction=i)).args[0])
    self.channels["admin"].overwrites = {}
    self.assertIn("無法", (await self.click(menu, "保留記錄")).args[0])
    self.assertIn("無法", (await self.invoke("list")).args[0])
    self.assertIsNone(await self.post("admin", "help"))
    self.assertEqual(self.db.execute("SELECT source_state FROM record").fetchone()[0], "pending")
