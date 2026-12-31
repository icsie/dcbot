"""T09：以合成事件驗證規則及 SQLite 升級。"""

from contextlib import closing
from tests.schema_fixture import as_v9
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dcbot.rules import Condition, Event, Rule, add_rule, evaluate, save_event, status
from dcbot.storage import StorageError, initialize_database, open_database


START = date(2026, 1, 1)


class RuleTests(unittest.TestCase):
  def test_L02_calendar(self):
    rule = Rule((Condition("calendar", months=(5, 11)),))
    def check(day, *events):
      return evaluate(rule, "驗車", START, events, day)
    self.assertFalse(check(date(2026, 4, 30)).due)
    self.assertTrue(check(date(2026, 5, 1)).due)
    may = Event(1, date(2026, 5, 12), "驗車", {})
    nov = Event(2, date(2026, 11, 1), "驗車", {})
    self.assertEqual(check(may.day, may, nov).progress[0].target, nov.day)
    self.assertEqual(check(nov.day, may, nov).progress[0].target, date(2027, 5, 1))

  def test_L02_relative_and_event(self):
    purchase = Event(1, date(2023, 8, 31), "購買", {})
    def check(condition, events):
      return evaluate(Rule((condition,)), "保固", date(2023, 1, 1), events, date(2024, 2, 29))
    trigger = Condition("event", anchor="購買")
    self.assertFalse(check(trigger, []).due)
    self.assertTrue(check(trigger, [purchase]).due)
    self.assertFalse(check(trigger, [purchase, Event(2, purchase.day, "保固", {})]).due)
    result = check(Condition("months", 6, anchor="購買"), [purchase])
    self.assertTrue(result.due)
    self.assertEqual(result.progress[0].target, date(2024, 2, 29))

  def test_L02_low_stock_and_idle(self):
    for count in (2, 3, 4):
      event = Event(1, START, "盤點", {"庫存": count})
      rule = Rule((Condition("below", 3, "庫存"),))
      self.assertEqual(evaluate(rule, "補貨", START, [event], START).due, count < 3)
    idle = Rule((Condition("idle", 30, "里程"),))
    update = Event(2, START + timedelta(days=1), "回報", {"里程": 0})
    for days in (29, 30):
      self.assertEqual(evaluate(idle, "詢問", START, [update],
                                update.day + timedelta(days=days)).due, days == 30)

  def test_L02_missing_and_invalid(self):
    result = evaluate(Rule((Condition("delta", 5, "里程"),)), "保養", START, [], START)
    self.assertTrue(result.progress[0].missing)
    self.assertFalse(result.due)
    for args in (("delta", 0, "里程"), ("idle", 30), ("calendar",), ("unknown",)):
      with self.assertRaises(ValueError):
        Condition(*args)

  def test_L03_first_of_time_or_distance(self):
    rule = Rule((Condition("delta", 5000, "里程"), Condition("months", 6, anchor="保養")))
    first = Event(1, START, "保養", {"里程": 10000})
    for month, km in ((6, 14999), (6, 15000), (7, 14999), (7, 15000)):
      current = Event(2, date(2026, month, 1), "驗車", {"里程": km})
      result = evaluate(rule, "保養", START, [first, current], current.day)
      self.assertEqual(result.due, month == 7 or km >= 15000)
      done = Event(3, current.day, "保養", current.readings)
      self.assertFalse(evaluate(rule, "保養", START, [first, current, done], done.day).due)


class RuleStorageTests(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.path = self.root / "dcbot.sqlite3"
    initialize_database(self.root, 11, 22)
    with closing(open_database(self.path)) as db, db:
      for key in range(1, 5):
        db.execute("""INSERT INTO record(space_id,author_id,channel_id,message_id,
                    created_utc,kind,content) VALUES(1,'11','33',?,'2026','RECORD','測試')""", (key,))

  def test_L02_vehicle_reset_restart_and_isolation(self):
    with closing(open_database(self.path)) as db, db:
      for car in ("甲", "乙"):
        add_rule(db, car, "對調", START, Rule((Condition("delta", 10000, "里程"),), ("換胎",)))
      add_rule(db, "甲", "保養", START, Rule((Condition("delta", 5000, "里程"),)))
      save_event(db, "甲", Event(1, START, "保養", {"里程": 140000}))
      save_event(db, "甲", Event(2, START, "對調", {"里程": 140000}))
      save_event(db, "乙", Event(3, START, "對調", {"里程": 80000}))
      for _ in range(2):
        save_event(db, "甲", Event(4, START, "換胎", {"里程": 146000}))
    initialize_database(self.root, 11, 22)
    with closing(open_database(self.path)) as db, db:
      results = status(db, "甲", START)
      self.assertEqual(results["對調"].progress[0].target, 156000)
      self.assertTrue(results["保養"].due)
      self.assertEqual(status(db, "乙", START)["對調"].progress[0].target, 90000)
      self.assertEqual(db.execute("SELECT count(*) FROM todo").fetchone(), (0,))
      db.execute("DELETE FROM record WHERE id=4")
      self.assertEqual(status(db, "甲", START)["對調"].progress[0].target, 150000)

  def test_L07_upgrade_v6(self):
    with closing(open_database(self.path)) as db, db:
      as_v9(db)
      db.execute("DROP TABLE channel_item")
      db.execute("DROP TABLE channel_rule")
      db.execute("DROP TABLE report_schedule")
      db.execute("DROP TABLE report_delivery")
      db.execute("DROP TABLE life_notice")
      db.execute("PRAGMA user_version=6")
      add_rule(db, "甲", "保養", START, Rule((Condition("delta", 5000, "里程"),)))
      save_event(db, "甲", Event(1, START, "保養", {"里程": 140000}))
    initialize_database(self.root, 11, 22)
    with closing(open_database(self.path)) as db:
      self.assertEqual(status(db, "甲", START)["保養"].progress[0].target, 145000)
      self.assertEqual(db.execute("SELECT count(*) FROM life_notice").fetchone(), (0,))
    with closing(open_database(next(self.root.glob("before-v10-*")))) as db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (6,))

  def test_L02_v5_rollback_retry_preserves_todo(self):
    with closing(open_database(self.path)) as db, db:
      as_v9(db)
      db.execute("DROP TABLE channel_item")
      db.execute("DROP TABLE channel_rule")
      db.execute("DROP TABLE report_schedule")
      db.execute("DROP TABLE report_delivery")
      db.execute("DROP TABLE life_notice")
      db.execute("DROP TABLE life_event")
      db.execute("DROP TABLE life_rule")
      db.execute("PRAGMA user_version=5")
      db.execute("INSERT INTO todo(record_id,prompt) VALUES(1,'既有待辦')")
      db.execute("CREATE INDEX life_history ON todo(prompt)")
    with self.assertRaises(StorageError):
      initialize_database(self.root, 11, 22)
    with closing(open_database(self.path)) as db, db:
      self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (5,))
      self.assertFalse(db.execute("SELECT name FROM sqlite_schema WHERE name LIKE 'life_%' AND type='table'").fetchall())
      db.execute("DROP INDEX life_history")
    initialize_database(self.root, 11, 22)
    snapshots = list(self.root.glob("before-v10-*"))
    self.assertEqual(len(snapshots), 2)
    for path in [self.path, *snapshots]:
      with closing(open_database(path)) as db:
        self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (10 if path == self.path else 5,))
        self.assertEqual(db.execute("SELECT prompt FROM todo").fetchall(), [("既有待辦",)])
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
