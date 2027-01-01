"""v1.3 K06–K15，隔離合成資料與模擬 Discord。"""
import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from dcbot import analysis, discussion, insights, knowledge, knowledge_ui, reports, study
from dcbot.backup import create_backup, restore
from dcbot.config import load_settings
from dcbot.discord_adapter import RecordClient
from dcbot.routing import Source
from dcbot.storage import initialize_database, open_database


class KnowledgeFlow(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.enterContext(patch("socket.socket.connect",side_effect=AssertionError))
    root = self.root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1]/"config.example.toml"
    s = self.s = replace(load_settings(template,require_token=False),data_dir=root/"data",
                         backup_dir=root/"backup",owner_id=11,guild_id=22)
    initialize_database(s.data_dir,11,22)
    self.db = self.enterContext(closing(open_database(s.data_dir/"dcbot.sqlite3")))
    self.client = c = await self.enterAsyncContext(RecordClient(s))
    c._connection.user = Mock(id=999)
    self.now = datetime.now(s.timezone)
    self.src = {k:Source(11,22,v,False,False) for k,v in s.channels.items()}
    self.channels = {}
    for n in s.channels.values():
      ch = Mock(spec=discord.TextChannel)
      ch.id,ch.guild = n,SimpleNamespace(id=22)
      ch.overwrites = {Mock(id=22):discord.PermissionOverwrite(view_channel=False),
                       Mock(id=11):discord.PermissionOverwrite(view_channel=True)}
      ch.send = AsyncMock()
      self.channels[n] = ch
    self.enterContext(patch.object(c,"get_channel",side_effect=self.channels.get))
    self.model = self.enterContext(patch.object(analysis,"analyze"))
    self.model.return_value = analysis.Analysis("合成回答",("Python","C++","繁體中文"))
    self.seq = 0
    self.records = c.records

  async def post(self,key="study",text="測試學習",enable=True):
    self.seq += 1
    ch = self.channels[self.s.channels[key]]
    if enable and key in ("study","ideas"):
      await self.admin("啟用AI "+("學習" if key=="study" else "想法"))
      await self.admin("確認啟用AI "+("學習" if key=="study" else "想法"))
    msg = SimpleNamespace(id=self.seq,author=SimpleNamespace(id=11,bot=False),channel=ch,
      guild=ch.guild,content=text,created_at=self.now,attachments=[],webhook_id=None)
    progress = SimpleNamespace(id=1000+self.seq,edit=AsyncMock())
    ch.send.return_value = progress
    await self.client.on_message(msg)
    await asyncio.gather(*self.client.ai.tasks)
    return progress

  async def admin(self,text):
    return await self.client.manage_records(self.src["admin"],text)

  def op(self,action="show",value=None,event=None):
    return knowledge.operate(self.records,self.src["study"],1,1001,action,value,event)

  def query(self,text):
    return self.client.search.query(self.src["search"],text)

  async def test_U26_legacy_ai_first_request(self):
    await self.post("ideas","舊想法",enable=False)
    await self.post("ideas","AI 1",enable=False)
    ch = self.channels[self.s.channels["ideas"]]
    self.assertIn("尚未啟用",ch.send.await_args.args[0])
    await self.post("study","AI 1")
    self.model.assert_not_awaited()
    await self.post("ideas","AI 1")
    self.model.assert_awaited_once()
    await self.post("ideas","AI 1")
    self.assertIn("已分析",ch.send.await_args.args[0])
    self.assertEqual(self.db.execute("SELECT record_id,state FROM llm_response").fetchall(),[(1,"ready")])
    self.assertEqual(self.db.execute("SELECT count(*) FROM record").fetchone()[0],1)
    await self.post("ideas","!noai 私人內容")
    await self.post("ideas","AI 2")
    self.model.assert_awaited_once()

  async def test_U28_distinct_tag_buttons(self):
    for n in range(1,10):
      await self.post("ideas",f"想法內容{n}",enable=False)
    await self.admin("啟用AI 想法")
    await self.admin("確認啟用AI 想法")
    ch = self.channels[self.s.channels["ideas"]]
    ch.send.reset_mock()
    await self.post("ideas","清單",enable=False)
    view = ch.send.await_args_list[0].kwargs["view"]
    for index,n in ((0,9),(2,7)):
      self.assertIn(f"記錄 #{n}",view.children[1+2*index].content)
      button = next(b for b in view.children[2+2*index].children if b.label and b.label.startswith("標籤"))
      self.assertEqual(button.label,f"標籤 #{n}")
      self.assertTrue(button.custom_id.startswith(f"tags:{n}:"))
      msg = SimpleNamespace(id=4000+n,edit=AsyncMock())
      ch.send.return_value = msg
      i = SimpleNamespace(client=self.client,user=SimpleNamespace(id=11,bot=False),guild_id=22,
        channel_id=ch.id,channel=ch,message=msg,id=200+n,response=AsyncMock(),followup=AsyncMock())
      i.data = {"custom_id":"tags:999:wrong"}
      await button.callback(i)
      self.assertIn("不符",i.response.send_message.await_args.args[0])
      i.data = {"custom_id":button.custom_id}
      await button.callback(i)
      await asyncio.gather(*self.client.ai.tasks)
      self.assertEqual(self.model.await_args.args[1],f"想法內容{n}")
      self.assertEqual(self.db.execute("SELECT record_id FROM llm_response ORDER BY id DESC LIMIT 1").fetchone(),(n,))

  async def test_U27_live_tag_highlight(self):
    for key,n in (("ideas",1),("study",2)):
      await self.post(key,"未分析筆記",enable=False)
      await self.admin("啟用AI "+("學習" if key=="study" else "想法"))
      await self.admin("確認啟用AI "+("學習" if key=="study" else "想法"))
      ch = self.channels[self.s.channels[key]]
      listing = await self.post(key,"清單",enable=False)
      first = ch.send.await_args.kwargs["view"]
      def tag(view):
        return next(b for b in view.walk_children() if getattr(b,"label",None)==f"標籤 #{n}")
      self.assertEqual(tag(first).style,discord.ButtonStyle.secondary)
      msg = SimpleNamespace(id=3000+n,edit=AsyncMock())
      ch.send.return_value = msg
      i = SimpleNamespace(client=self.client,user=SimpleNamespace(id=11,bot=False),guild_id=22,
        channel_id=ch.id,channel=ch,message=msg,id=100+n,response=AsyncMock(),followup=AsyncMock())
      i.response.is_done = Mock(return_value=True)
      await tag(first).callback(i)
      await asyncio.gather(*self.client.ai.tasks)
      self.assertEqual(self.model.await_count,n)
      control = msg.edit.await_args.kwargs["view"].children[0]
      await control.callback(i)
      active = listing.edit.await_args.kwargs["view"]
      self.assertEqual(tag(active).style,discord.ButtonStyle.success)
      with patch("dcbot.llm.complete",return_value='{"answer":"新的面向","keywords":["Python","AsyncIO"]}') as more:
        await tag(active).callback(i)
        self.assertIn("未分析筆記",more.await_args.args[0])
        self.assertIn("Python",more.await_args.args[0])
        panel = i.followup.send.await_args.kwargs["view"]
        self.assertIn("✓ Python",[b.label for b in panel.children])
        await next(b for b in panel.children if b.label=="手動編輯").callback(i)
        i.response.send_modal.assert_awaited_once()
        i.id += 100
        await next(b for b in panel.children if b.label=="AsyncIO").callback(i)
        panel = i.response.edit_message.await_args.kwargs["view"]
        self.assertIn("✓ AsyncIO",[b.label for b in panel.children])
        await next(b for b in panel.children if b.label=="再探索").callback(i)
        self.assertIn("AsyncIO",more.await_args.args[0])
        self.assertEqual(more.await_count,2)
        i.id += 100
        await next(b for b in panel.children if b.label=="✓ AsyncIO").callback(i)
      i.id += 100
      await control.callback(i)
      self.assertEqual(tag(listing.edit.await_args.kwargs["view"]).style,discord.ButtonStyle.secondary)
      await tag(first).callback(i)
      self.assertIn("未分析筆記",i.followup.send.await_args.args[0])
      self.assertIn("Python",[b.label for b in i.followup.send.await_args.kwargs["view"].children])
      self.assertEqual(self.model.await_count,n)

  async def test_K06_buttons(self):
    p = await self.post()
    view = p.edit.await_args.kwargs["view"]
    self.assertTrue(view.is_persistent())
    self.assertIn("Python · 0",view.children[0].item.label)
    self.assertEqual(len(view.children),12)
    inter = SimpleNamespace(client=self.client,user=SimpleNamespace(id=11,bot=False),
      guild_id=22,channel_id=self.s.channels["study"],channel=self.channels[self.s.channels["study"]],
      message=p,id=77,response=AsyncMock(),followup=AsyncMock())
    inter.response.is_done = Mock(return_value=True)
    await view.children[0].callback(inter)
    self.assertIn("✓ Python · 1",p.edit.await_args.kwargs["view"].children[0].item.label)
    self.model.return_value = analysis.Analysis("空",())
    self.assertEqual(len((await self.post()).edit.await_args.kwargs["view"].children),9)
    self.model.return_value = analysis.Analysis("滿",tuple(map(str,range(10))))
    self.assertEqual(len((await self.post()).edit.await_args.kwargs["view"].children),19)

  async def test_K07_counts(self):
    await self.post()
    for event in (1,1,2,3):
      self.op("toggle",1,event)
    self.assertEqual(self.db.execute("SELECT click_count,usage_count,suggestion_count FROM tag WHERE id=1").fetchone(),(2,1,1))
    self.query("標籤 1 python C++")
    self.query("標籤 1 python C++")
    self.assertEqual(self.db.execute("SELECT sum(click_count) FROM tag").fetchone()[0],3)
    self.query("標籤 1 "+" ".join(map(str,range(9))))
    self.assertIn("略過 2",self.op("all",None,7)[4])
    self.assertEqual(self.op("custom","Raspberry Pi",8)[3],10)

  async def test_K08_admin(self):
    self.assertIn("請先",await self.admin("確認啟用AI 學習"))
    self.assertIn("確認啟用AI",await self.admin("啟用AI 學習"))
    await self.post(enable=False)
    await self.post(text="!noai 不傳送")
    await self.post(text=" ")
    await self.admin("停用AI 學習")
    await self.post(enable=False)
    self.model.assert_not_awaited()
    self.assertIn("#學習 停用",await self.admin("AI狀態"))
    with patch("dcbot.llm.probe",return_value="合成成功") as probe:
      self.assertIn("成功",await self.admin("AI測試"))
      probe.assert_awaited_once_with()
    self.assertIn("無法",await self.client.manage_records(replace(self.src["admin"],user_id=55),"AI狀態"))

  async def test_K09_stats(self):
    await self.post()
    self.query("標籤 1 Python C++")
    self.assertIn("Python",self.query("熱門標籤 本月 學習"))
    self.assertNotIn("Python",self.query("熱門標籤 本週 想法"))
    self.assertIn("C++",self.query("標籤 python"))
    self.assertIn("Python",self.query("最近標籤 今年"))
    self.assertNotIn("Python",knowledge.rerank(self.db,1,["完全無關"]))
    self.query("分類 1 工作")
    self.assertIn("Python",self.query("熱門標籤 學習"))

  async def test_K10_similar(self):
    await self.post()
    for i in range(5):
      await self.post("ideas",f"測試學習 {i}")
    first = self.op()[2][:3]
    self.assertEqual(len(first),3)
    self.assertIn("python",first[0][2])
    self.op("ignore",first[0][1])
    self.assertNotIn(first[0],self.op()[2])
    self.op("link",first[1][1])
    self.assertEqual(self.db.execute("SELECT count(*) FROM record_relation WHERE state='linked'").fetchone()[0],1)

  async def test_K11_manual_edit_invalidates_export_preview(self):
    await self.post()
    discussion.begin(self.records,self.src["study"],1,88)
    def run(**kwargs):
      return discussion.context(self.records,self.src["ai"],88,channels=self.s.channels,**kwargs)
    run(question="整理摘要",event=43)
    run(answer="原摘要",event=43,summary=True)
    _,version = run(export="todos")
    with self.db:
      self.db.execute("UPDATE discussion SET summary='新摘要' WHERE thread_id='88'")
    with self.assertRaisesRegex(knowledge.Invalid,"重新預覽"):
      run(export="todos",version=version)
    self.assertEqual(self.db.execute("SELECT count(*) FROM todo").fetchone()[0],0)
    draft,new = run(export="todos")
    self.assertEqual(draft,"新摘要")
    self.assertIn("已建立",run(export="todos",version=new))

  async def test_U29_disable_stops_continuation(self):
    await self.post()
    discussion.begin(self.records,self.src["study"],1,88)
    thread = Mock(spec=discord.Thread)
    thread.parent_id = self.s.channels["ai"]
    thread.parent = self.channels[thread.parent_id]
    thread.id,thread.guild,thread.owner_id = 88,thread.parent.guild,999
    thread.is_private.return_value = True
    msg = SimpleNamespace(channel=thread,author=SimpleNamespace(id=11,bot=False),
                          content="問題",webhook_id=None,id=78)
    async def disable(messages):
      await self.admin("停用AI 學習")
      return "部分回答","length"
    with patch("dcbot.llm._part",side_effect=disable) as part:
      await self.client.on_message(msg)
      self.assertEqual(part.await_count,1)

  async def test_K11_discuss(self):
    await self.post()
    await self.post("ideas","另一筆")
    discussion.begin(self.records,self.src["study"],1,88,2)
    def run(**kwargs):
      return discussion.context(self.records,self.src["ai"],88,channels=self.s.channels,**kwargs)
    self.assertIn("另一筆",run(question="整理摘要",event=43))
    run(answer="整理完成",event=43,summary=True)
    draft,version = run(export="todos")
    self.assertEqual(draft,"整理完成")
    self.assertIn("已建立",run(export="todos",version=version))
    self.assertIn("轉存過",run(export="todos",version=version))
    self.assertIn("學習",run(export="study",version=version))
    self.assertIn("結束",run(close=True))
    with self.assertRaises(knowledge.Invalid):
      run(question="拒絕",event=44)

  async def test_K12_review(self):
    await self.post()
    def card(action,key="study",stamp=0):
      return study.cards(self.records,self.src[key],self.now,action,1,stamp,1001)
    self.assertIn("練習題",card("practice"))
    self.assertEqual(self.db.execute("SELECT count(*) FROM study_card").fetchone()[0],0)
    question,n,stamp,_ = card("create")
    self.assertNotIn("合成回答",question)
    self.assertIsNotNone(card("claim","reminders"))
    self.assertIsNone(card("claim","reminders"))
    self.assertEqual(card("answer","study",stamp)[0],"合成回答")
    for action,days in zip(["forgot","normal"]+["familiar"]*4,[1,3,7,14,30,60]):
      self.assertIn(f"{days} 天",card(action,"study",stamp))
      with self.assertRaises(knowledge.Invalid):
        card(action,"study",stamp)
      self.now += timedelta(days=days)
      stamp = card("開始複習","search")[2]
    self.assertIn("熟悉 1",card("學習狀態","search"))

  async def test_K13_graph(self):
    def graph(text):
      return insights.graph(self.records,self.src["search"],text,self.now+timedelta(seconds=1))
    self.assertIsNone(graph("知識圖譜"))
    for i in range(3):
      await self.post()
      self.query(f"標籤 {i+1} 繁體中文 "+" ".join(f"詞{i}{j}" for j in range(9)))
    with patch.object(insights,"draw",wraps=insights.draw) as draw:
      image = graph("知識圖譜 繁體中文 本月 學習")
      self.assertEqual(len(draw.call_args.args[0]),25)
      self.assertEqual(Image.open(image).format,"PNG")
    self.assertIsNone(graph("知識圖譜 想法"))

  async def test_K14_review(self):
    await self.post()
    self.query("標籤 1 Python")
    with self.db:
      self.db.execute("UPDATE record SET created_utc='2026-12-31T15:30:00+00:00'")
      self.db.execute("UPDATE tag_event SET created_utc='2026-12-31 15:30:00'")
    now = datetime(2027,1,1,15,tzinfo=self.s.timezone)
    with self.records._session(self.src["admin"]) as (db,_):
      for kind in ("月報","週報"):
        text = reports.render(db,kind,now)
        self.assertIn("學習 1",text)
        self.assertIn("Python",text)

  async def test_K15_lifecycle(self):
    await self.post()
    self.op("all",None,43)
    study.cards(self.records,self.src["study"],self.now,"create",1,0,1001)
    discussion.begin(self.records,self.src["study"],1,88)
    batch,_ = create_backup(self.s,self.now)
    folder,counts = restore(self.s,batch,self.root/"restore")
    self.assertEqual(counts["study_card"],1)
    src = self.src["study"]
    self.client.changes.edit(src,1,"修改",self.now+timedelta(seconds=1),True)
    with self.assertRaises(knowledge.Invalid):
      self.op()
    self.client.changes.missing(src,[1])
    await self.admin("確認刪除 1")
    for table in ("record","discussion","study_card","llm_response","llm_keyword","tag_event"):
      self.assertEqual(self.db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
    self.assertEqual(self.db.execute("SELECT sum(click_count),sum(usage_count) FROM tag").fetchone(),(3,0))

  async def test_K15_edit_optout_and_regenerate(self):
    await self.post(text="!noai 私人")
    await self.post(text="第一版")
    self.channels[self.s.channels["study"]].send.return_value = SimpleNamespace(id=1003,edit=AsyncMock())
    for n in (1,2):
      await self.client.on_raw_message_edit(SimpleNamespace(
        guild_id=22,channel_id=self.s.channels["study"],message_id=n,
        data={"content":"修改後","edited_timestamp":self.now.isoformat(),"author":{"id":"11"}}))
      await asyncio.gather(*self.client.ai.tasks)
    self.assertEqual(self.model.await_count,2)
    self.assertEqual(self.db.execute("SELECT state FROM llm_response WHERE record_id=2 AND version=2").fetchone(),
                     ("ready",))
    self.assertEqual(self.db.execute("SELECT state FROM llm_response WHERE record_id=1").fetchall(),
                     [("cancelled",)])
    self.assertEqual(self.db.execute("SELECT state FROM llm_response WHERE record_id=2 AND version=1").fetchone(),
                     ("stale",))

  async def test_K06_restart_and_permission(self):
    p = await self.post()
    button = p.edit.await_args.kwargs["view"].children[0].item
    control = await knowledge_ui.Control.from_custom_id(None,button,None)
    other = await self.enterAsyncContext(RecordClient(self.s))
    other._connection.user = Mock(id=999)
    other.add_dynamic_items(knowledge_ui.Control)
    ch = self.channels[self.s.channels["study"]]
    i = SimpleNamespace(client=other,user=SimpleNamespace(id=55,bot=False),guild_id=22,
      channel_id=ch.id,channel=ch,message=p,id=92,response=AsyncMock(),followup=AsyncMock())
    i.response.is_done = Mock(return_value=False)
    await control.callback(i)
    self.assertEqual(self.op()[3],0)
    i.user.id = 11
    await control.callback(i)
    await control.callback(i)
    self.assertEqual(self.op()[3],1)

  async def test_K11_private_thread(self):
    await self.post()
    discussion.begin(self.records,self.src["study"],1,88)
    thread = Mock(spec=discord.Thread)
    thread.parent_id = self.s.channels["ai"]
    thread.parent = self.channels[thread.parent_id]
    thread.id,thread.guild,thread.owner_id = 88,thread.parent.guild,999
    thread.send = AsyncMock()
    msg = SimpleNamespace(channel=thread,author=SimpleNamespace(id=11,bot=False),
                          content="問題",webhook_id=None,id=78)
    with patch("dcbot.llm.complete",return_value="合成回應") as send:
      thread.is_private.return_value = False
      await self.client.on_message(msg)
      send.assert_not_awaited()
      thread.is_private.return_value = True
      await self.client.on_message(msg)
      await self.client.on_message(msg)
      self.assertEqual(send.await_count,1)
      self.assertEqual(send.await_args.kwargs["parts"],3)
      await self.admin("停用AI 學習")
      msg.id = 79
      await self.client.on_message(msg)
      self.assertEqual(send.await_count,1)

  async def test_K12_dispatch_once(self):
    await self.post()
    study.cards(self.records,self.src["study"],self.now,"create",1,0,1001)
    reminder = self.channels[self.s.channels["reminders"]]
    reminder.send.return_value = SimpleNamespace(id=55)
    await self.client.dispatch_due()
    await self.client.dispatch_due()
    reminder.send.assert_awaited_once()
    self.assertNotIn("合成回答",reminder.send.await_args.args[0])

  async def test_K07_noop_replay(self):
    await self.post()
    self.op("all",None,11)
    self.op("all",None,12)
    self.op("toggle",1,13)
    self.op("all",None,12)
    self.assertEqual(self.op()[3],2)
    self.assertEqual(self.op("custom"," Raspberry   Pi ",14)[3],3)
    self.assertIn("Raspberry Pi",self.query("標籤 raspberry pi"))

  async def test_K11_restart_isolation(self):
    await self.post()
    discussion.begin(self.records,self.src["study"],1,41)
    await self.post(text="另一來源")
    discussion.begin(self.records,self.src["study"],2,42)
    def ask(records,thread,question,event):
      return discussion.context(records,self.src["ai"],thread,channels=self.s.channels,
                                question=question,event=event)
    ask(self.records,41,"甲討論",1)
    restarted = await self.enterAsyncContext(RecordClient(self.s))
    self.assertIn("甲討論",ask(restarted.records,41,"延續",2))
    self.assertNotIn("甲討論",ask(restarted.records,42,"另一個",3))

  async def test_K14_preview_and_delivery(self):
    await self.post()
    now = datetime(2027,1,3,23,59,tzinfo=self.s.timezone)
    with self.db:
      self.db.execute("UPDATE record SET created_utc='2027-01-03T14:30:00+00:00'")
    preview = reports.command(self.records,self.src["admin"],"預覽 週報",now)
    self.assertIn("知識回顧",preview)
    self.assertEqual(self.db.execute("SELECT count(*) FROM report_delivery").fetchone()[0],0)
    ticket,body = reports.claim(self.records,self.src["reminders"],now)
    self.assertIn("知識回顧",body)
    reports.settle(self.records,self.src["reminders"],ticket,True)
    self.assertIsNone(reports.claim(self.records,self.src["reminders"],now))
