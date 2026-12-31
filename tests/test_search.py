from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import discord

from dcbot.discord_adapter import private_channel
from dcbot.records import Records
from dcbot.routing import Router, Source
from dcbot.search import Search
from dcbot.storage import StorageError, _create_v1, _create_v2, initialize_database, open_database


class SearchTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    initialize_database(self.root, 11, 22)
    self.records = Records(self.root, Router(11, 22, {"life": 33, "search": 44, "work": 55}))
    self.search = Search(self.records)
    self.life = Source(11, 22, 33, False, False)
    self.query = Source(11, 22, 44, False, False)

  async def save(self, number, text, source=None):
    return (await self.records.save(source or self.life, number, datetime.now(UTC), text, []))[0]

  def ask(self, text):
    return self.search.query(self.query, text)

  async def test_D01_edit_and_skip(self):
    await self.save(1, "輪胎 C++")
    self.assertIn("輪胎", self.search.hint(self.life, 1))
    self.assertIsNone(self.search.hint(self.life, 1))
    self.assertIn("共 1 筆", self.ask("輪胎"))
    self.ask("標籤 1 保養")
    self.assertIn("共 1 筆", self.ask("保養"))
    self.assertIn("請選擇", self.ask("分類 1 其他"))
    self.ask("分類 1 工作")
    self.assertIn("工作", self.ask("原文 1"))
    self.assertEqual(self.records.get(self.query, 1)[0]["content"], "輪胎 C++")

  async def test_D02_distinct_and_cross_channel(self):
    for i in range(1, 4):
      await self.save(i, str(i), Source(11, 22, 55, False, False))
      self.ask(f"標籤 {i} 汽車 輪胎")
    await self.save(4, "汽車輪胎")
    self.assertIn("相關 3 筆", self.search.hint(self.life, 4))
    self.ask("標籤 4 汽車 輪胎")
    self.assertIn("共 3 筆", self.ask("相關 4"))
    self.assertNotIn("#4", self.ask("相關 4"))

  async def test_H02_literal_and_pages(self):
    for i in range(6):
      await self.save(i, f"C++ {i}")
    self.assertIn("第 2/2 頁", self.ask("第2頁 c++"))
    self.assertIn("共 6 筆", self.ask("C++"))
    for word in ("%", "_", "不存在"):
      self.assertIn("0 筆", self.ask(word))
    self.assertIn("請輸入", self.ask(" "))
    self.assertIsNone(self.records.get(self.query, 7))
    with self.assertRaises(StorageError):
      self.search.query(Source(99, 22, 44, False, False), "原文 1")

  def test_H01_private_visibility(self):
    channel = Mock(spec=discord.TextChannel)
    channel.overwrites = {Mock(id=i): discord.PermissionOverwrite(view_channel=i != 22)
                          for i in (11, 22, 88)}
    self.assertTrue(private_channel(channel, self.query, 88))
    channel.overwrites[Mock(id=99)] = discord.PermissionOverwrite(view_channel=True)
    self.assertFalse(private_channel(channel, self.query, 88))

  def test_H02_upgrade(self):
    root = self.root / "previous"
    root.mkdir()
    with closing(open_database(root / "dcbot.sqlite3")) as db, db:
      _create_v1(db, "11", "22")
      _create_v2(db)
      db.execute("INSERT INTO record VALUES(1,1,'11','33','123','2026','RECORD',NULL,'舊記錄')")
    initialize_database(root, 11, 22)
    self.assertTrue(list(root.glob("before-v10-*")))
    self.assertIn("舊記錄", Search(Records(root, self.records.router)).query(self.query, "原文 1"))
