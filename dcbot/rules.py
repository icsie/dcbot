"""生活規則。呼叫端負責權限、交易及傳入台北當地日期。"""

from calendar import monthrange
from dataclasses import asdict, dataclass
from datetime import date, timedelta
import json


@dataclass(frozen=True)
class Event:
  record_id: int
  day: date
  action: str
  readings: dict[str, int]


@dataclass(frozen=True)
class Condition:
  kind: str
  amount: int = 0
  field: str = ""
  anchor: str = ""
  months: tuple[int, ...] = ()
  day: int = 1

  def __post_init__(self):
    if self.kind not in ("calendar", "months", "days", "delta", "below", "event", "idle"):
      raise ValueError("未知規則類型")
    if self.kind in ("delta", "below", "idle") and not self.field:
      raise ValueError("缺少追蹤欄位")
    if self.kind in ("event", "months", "days") and not self.anchor:
      raise ValueError("缺少起算事件")
    if type(self.amount) is not int or (
        self.kind in ("months", "days", "delta", "idle") and self.amount <= 0):
      raise ValueError("週期須為正整數")
    if self.kind == "calendar":
      if not self.months or any(type(m) is not int or not 1 <= m <= 12 for m in self.months):
        raise ValueError("月份無效")
      if type(self.day) is not int or not 1 <= self.day <= 31:
        raise ValueError("日期無效")


@dataclass(frozen=True)
class Rule:
  conditions: tuple[Condition, ...]
  resets: tuple[str, ...] = ()
  mode: str = "any"

  def __post_init__(self):
    if not self.conditions or self.mode not in ("any", "all"):
      raise ValueError("請指定條件及組合方式")


@dataclass(frozen=True)
class Progress:
  due: bool
  target: int | date | None = None
  current: int | None = None
  source: int | None = None
  missing: bool = False


@dataclass(frozen=True)
class Result:
  due: bool
  progress: tuple[Progress, ...]


def _month_day(year, month, day):
  return date(year, month, min(day, monthrange(year, month)[1]))


def _check(c, name, resets, starts, events, today):
  completed = next((e for e in reversed(events) if e.action == name or e.action in resets), None)
  if c.kind == "calendar":
    # 未完成的期別保留至完成，從啟用日所在月份開始檢查。
    first = max(starts.replace(day=1), completed.day + timedelta(days=1)
                if completed else starts.replace(day=1))
    for year in (first.year, first.year + 1):
      for month in sorted(c.months):
        target = _month_day(year, month, c.day)
        if target >= first and (not completed or (year, month) !=
                                (completed.day.year, completed.day.month)):
          return Progress(today >= target, target, source=completed.record_id if completed else None)

  if c.kind in ("months", "days", "event"):
    anchor = next((e for e in reversed(events) if e.action == c.anchor), None)
    if not anchor:
      return Progress(False, missing=True)
    if c.kind == "event":
      active = not completed or events.index(anchor) > events.index(completed)
      return Progress(active, source=anchor.record_id)
    if c.kind == "months":
      year, month = divmod(anchor.day.year * 12 + anchor.day.month - 1 + c.amount, 12)
      target = _month_day(year, month + 1, anchor.day.day)
    else:
      target = anchor.day + timedelta(days=c.amount)
    return Progress(today >= target, target, source=anchor.record_id)

  latest = next((e for e in reversed(events) if c.field in e.readings), None)
  if c.kind == "idle":
    target = (latest.day if latest else starts) + timedelta(days=c.amount)
    return Progress(today >= target, target, source=latest.record_id if latest else None)
  if not latest:
    return Progress(False, missing=True)
  current = latest.readings[c.field]
  if c.kind == "below":
    return Progress(current < c.amount, c.amount, current, latest.record_id)
  if not completed or c.field not in completed.readings:
    return Progress(False, current=current, missing=True)
  target = completed.readings[c.field] + c.amount
  return Progress(current >= target, target, current, completed.record_id)


def evaluate(rule, name, starts, events, today):
  history = sorted((e for e in events if e.day <= today), key=lambda e: (e.day, e.record_id))
  checks = tuple(_check(c, name, rule.resets, starts, history, today) for c in rule.conditions)
  combine = any if rule.mode == "any" else all
  return Result(today >= starts and combine(p.due for p in checks), checks)


def add_rule(db, subject, name, starts, rule):
  if not subject.strip() or not name.strip() or name in rule.resets:
    raise ValueError("請核對對象、規則名稱與重設事件")
  return db.execute("""
    INSERT INTO life_rule(subject,name,starts,definition) VALUES(?,?,?,?)
  """, (subject, name, starts.isoformat(), json.dumps(asdict(rule)))).lastrowid


def save_event(db, subject, event):
  if not subject.strip() or not event.action.strip() or any(
      not key.strip() or type(value) is not int or value < 0 for key, value in event.readings.items()):
    raise ValueError("請核對事件和讀數")
  db.execute("""
    INSERT INTO life_event(record_id,subject,day,action,readings) VALUES(?,?,?,?,?)
    ON CONFLICT(record_id) DO UPDATE SET subject=excluded.subject,day=excluded.day,
      action=excluded.action,readings=excluded.readings
  """, (event.record_id, subject, event.day.isoformat(), event.action, json.dumps(event.readings)))


def status(db, subject, today):
  events = [Event(key, date.fromisoformat(day), action, json.loads(values))
            for key, day, action, values in db.execute("""
              SELECT record_id,day,action,readings FROM life_event
              WHERE subject=? AND day<=? ORDER BY day,record_id
            """, (subject, today.isoformat()))]
  results = {}
  for name, starts, definition in db.execute("""
      SELECT name,starts,definition FROM life_rule WHERE subject=? AND enabled=1
  """, (subject,)):
    data = json.loads(definition)
    conditions = tuple(Condition(**{**item, "months": tuple(item["months"])})
                       for item in data["conditions"])
    rule = Rule(conditions, tuple(data["resets"]), data["mode"])
    results[name] = evaluate(rule, name, date.fromisoformat(starts), events, today)
  return results
