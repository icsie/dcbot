from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dcbot.config import load_settings
from dcbot.routing import Source
from dcbot.storage import StorageError, initialize_database, open_database
from dcbot.todos import Todos


class TodoTests(unittest.TestCase):
  def setUp(self):
    root = Path(self.enterContext(TemporaryDirectory()))
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.settings = replace(load_settings(template, require_token=False), data_dir=root)
    s = self.settings
    initialize_database(root, s.owner_id, s.guild_id)
    self.source = Source(s.owner_id, s.guild_id, s.channels["todos"], False, False)
    self.reminder = replace(self.source, channel_id=s.channels["reminders"])
    self.serial = 0
    self.at("2026-12-25 15:00")
    self.restart()

  def at(self, text):
    self.now = datetime.fromisoformat(text).replace(tzinfo=self.settings.timezone)

  def restart(self):
    self.service = Todos(self.settings, lambda: self.now)

  def ask(self, text, ref=None):
    self.serial += 1
    return self.service.command(self.source, self.serial, text, ref)[0]

  def once(self):
    self.ask("整理課綱")
    self.ask("3")
    self.at("2026-12-28 08:00")

  def send(self, message):
    ticket, text = self.service.claim(self.reminder)
    self.service.settle(self.reminder, ticket, message)
    return text

  def quiet(self):
    self.assertIsNone(self.service.claim(self.reminder))

  def test_E01_E02_E03_daily(self):
    self.once()
    self.at("2026-12-28 07:59")
    self.quiet()
    for day in (28, 29, 30):
      self.at(f"2026-12-{day} 08:00")
      self.assertIn("整理課綱", self.send(day))
      self.quiet()
    self.assertEqual(self.ask("清單").count("整理課綱"), 1)
    self.assertIn("失效", self.service.act(self.reminder, 28, "OK"))
    self.service.act(self.reminder, 30, "OK")
    self.at("2026-12-31 08:00")
    self.quiet()
    self.assertIn("整理課綱", self.ask("完成記錄"))
    self.assertNotIn("整理課綱", self.ask("清單"))

  def test_E04_custom(self):
    self.once()
    self.send(100)
    self.assertIn("未來", self.service.act(self.reminder, 100, "2026-12-01 10:00"))
    self.service.act(self.reminder, 100, "2026-12-31 10:00")
    self.at("2026-12-31 09:59")
    self.quiet()
    self.at("2026-12-31 10:00")
    self.send(101)
    self.at("2027-01-01 08:00")
    self.send(102)

  def test_E05_duplicate_and_week(self):
    self.once()
    self.send(100)
    self.service.act(self.reminder, 100, "1")
    self.restart()
    self.assertIn("失效", self.service.act(self.reminder, 100, "1"))
    self.at("2026-12-29 08:00")
    self.send(101)
    self.assertIn("2027-01-05", self.service.act(self.reminder, 101, "7"))

  def test_E06_month_end_and_progress(self):
    self.ask("詢問里程")
    self.ask("每月 2027-01-31 09:00")
    for day in ("01-31", "02-28", "03-31"):
      self.at(f"2027-{day} 09:00")
      self.send(day)
      self.service.act(self.reminder, day, "OK", "本期進度")
      self.quiet()
    self.assertEqual(self.ask("完成記錄").count("本期進度"), 3)

  def test_E06_monthly_mileage(self):
    self.ask("詢問里程")
    self.ask("每月 2027-01-15 08:00")
    for month, progress in [(1, None), (2, "里程 140000")]:
      self.at(f"2027-0{month}-15 08:00")
      self.assertIn("詢問里程", self.send(month))
      self.service.act(self.reminder, month, "OK", progress)
      self.at(f"2027-0{month}-16 08:00")
      self.quiet()
    self.assertIn("2027-03-15", self.ask("清單"))
    self.assertIn("里程 140000", self.ask("完成記錄"))

  def test_E07_binding_and_invalid(self):
    self.ask("甲")
    self.ask("乙")
    self.assertIn("指定", self.ask("3"))
    self.assertEqual(self.ask("清單").count("未排程"), 2)
    self.assertIn("編輯自己", self.ask("清單"))
    self.assertIn("待確認", self.ask("清單"))
    self.service.bind(self.source, 2, 900)
    self.assertIn("未來", self.ask("2020-01-01 08:00", 900))
    self.assertIn("#2", self.ask("3", 900))
    self.assertIn("#1", self.ask("排程 1 4"))

  def test_E08_catch_up(self):
    self.ask("每週任務")
    self.ask("每週 2026-12-26 08:00")
    self.at("2027-01-10 11:00")
    self.restart()
    self.send(800)
    self.restart()
    self.quiet()
    self.service.act(self.reminder, 800, "OK")
    self.assertIn("2027-01-16", self.ask("清單"))
    self.assertEqual(self.ask("完成記錄").count("已完成"), 3)

  def test_E08_delivery_failure(self):
    self.once()
    ticket, _ = self.service.claim(self.reminder)
    self.service.settle(self.reminder, ticket, error="forbidden")
    self.quiet()
    self.at("2026-12-28 08:05")
    ticket, _ = self.service.claim(self.reminder)
    self.service.settle(self.reminder, ticket, error="TimeoutError")
    self.restart()
    self.quiet()
    with closing(open_database(self.service.path)) as db:
      self.assertEqual(db.execute("SELECT state FROM delivery ORDER BY id").fetchall(),
                       [("failed",), ("unknown",)])

  def test_H01_unauthorized(self):
    with self.assertRaises(StorageError):
      self.service.act(replace(self.reminder, user_id=999), 1, "OK")
