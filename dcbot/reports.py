"""依台北日曆彙整生活規則，預覽與正式發送共用同一份內容。"""

from datetime import date, timedelta
import re

from .rules import decode_rule, evaluate, history, phase_for
from .tracking import difference
from .channel_tracking import overdue
from .insights import review


KINDS = ("每日總覽", "週報", "月報")
DAY = timedelta(days=1)


def period(kind, today):
  if kind == "週報":
    start = today - timedelta(days=today.weekday())
    return start, today, start + 7 * DAY, start + 13 * DAY
  if kind == "月報":
    first = today.replace(day=1)
    end = first - DAY
    return end.replace(day=1), end, first, (first + 32 * DAY).replace(day=1) - DAY
  return today, today, today, today


def daily_item(rule, result, today):
  if rule.daily:
    return "今天尚未完成"
  details = []
  for c, p in zip(rule.conditions, result.progress):
    if p.missing:
      continue
    if c.kind == "below" and p.due:
      details.append(f"{c.field} {p.current:,}，低於 {p.target:,}")
    elif c.kind == "delta":
      details.append(difference(p.target - p.current, "公里"))
    elif isinstance(p.target, date):
      details.append(f"{p.target} {difference((p.target-today).days, '天')}")
    elif c.kind == "event":
      details.append(f"{c.anchor}後待處理")
  return " 或 ".join(details)


def section(title, items):
  return [f"\n**{title}**", *(f"• {item}" for item in items)] if items else []


def render(db, kind, now):
  today = now.date()
  start, end, upcoming, until = period(kind, today)
  groups = {"到期": [], "即將到期": [], "需補貨": []}
  completed, pending, forecasts = [], [], []
  total = 0
  subject = None
  for row in db.execute("SELECT * FROM life_rule WHERE enabled=1 ORDER BY subject,id"):
    starts = date.fromisoformat(row["starts"])
    if starts > end:
      continue
    if subject != row["subject"]:
      subject = row["subject"]
      events = history(db, subject, end)
    name = row["name"]
    title = f"{subject}／{name}"
    rule = decode_rule(row["definition"])
    result = evaluate(rule, name, starts, events, end)
    if kind == "每日總覽":
      phase = phase_for(rule, result, starts, today)
      if not phase:
        continue
      label = "即將到期" if phase == "early" else "到期"
      if any(c.kind == "below" and p.due for c, p in zip(rule.conditions, result.progress)):
        label = "需補貨"
      groups[label].append(f"{title}｜{daily_item(rule, result, today)}")
      continue

    first = max(start, starts)
    done = [e for e in events if first <= e.day <= end and e.action == name]
    if rule.daily:
      count = len({e.day for e in done})
      days = (end-first).days + 1
      completed.append(f"{title}｜完成 {count}/{days} 天")
      if count < days:
        pending.append(f"{title}｜{days-count} 天未記錄完成")
      forecasts.append(f"{title}｜每天一次")
    else:
      count = len(done)
      if count:
        completed.append(f"{title}｜完成 {count} 次")
      if result.due:
        pending.append(f"{title}｜{daily_item(rule, result, end)}")
      for c, p in zip(rule.conditions, result.progress):
        if isinstance(p.target, date) and upcoming <= p.target <= until:
          forecasts.append(f"{title}｜{p.target}")
        elif c.kind == "delta" and not p.missing and not p.due:
          forecasts.append(f"{title}｜目標 {p.target:,} 公里，日期未定")
    total += count
  if kind == "每日總覽":
    groups["逾期待辦"] = overdue(db, now)
    if not any(groups.values()):
      return ""
    lines = [f"**每日總覽｜{today}**"]
    for label, items in groups.items():
      lines.extend(section(label, items))
  else:
    knowledge = review(db, start, end, now)
    if not (completed or pending or forecasts or knowledge):
      return ""
    cutoff = f" {now:%H:%M}" if kind == "週報" else ""
    lines = [f"**{kind}｜{start} 至 {end}{cutoff}**", f"完成合計 {total} 次"]
    lines.extend(section("完成明細", completed))
    lines.extend(section("截至期末未完成", pending or ["無"]))
    lines.extend(section(f"下期預告｜{upcoming} 至 {until}", forecasts or ["無"]))
    lines.extend(knowledge)
  return "\n".join(lines)


def command(records, source, text, now):
  words = text.split()
  with records._session(source, write=words[0] == "設定報表") as (db, route):
    if route.name != "管理":
      return "無法操作。"
    if words == ["查看報表"]:
      labels = {"每日總覽": "每天", "週報": "每週日", "月報": "每月 1 日"}
      rows = db.execute("SELECT * FROM report_schedule ORDER BY rowid")
      return "\n".join(f"{k}｜{labels[k]} {t}" for k, t in rows)
    if len(words) == 2 and words[0] == "預覽" and words[1] in KINDS:
      content = render(db, words[1], now)
      if not content:
        return "今天沒有待提醒事項，將略過每日總覽。" if words[1] == "每日總覽" else "該期間沒有可彙整的事項。"
      return "僅預覽，不影響排程\n" + content
    if len(words) == 3 and words[0] == "設定報表" and words[1] in KINDS:
      if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", words[2], re.ASCII):
        return "請輸入 24 小時制時間，例如 08:30。"
      db.execute("UPDATE report_schedule SET at_time=? WHERE kind=?", (words[2], words[1]))
      return f"已設定{words[1]}時間為 {words[2]}，本期已處理的報表不重送。"
    return "請輸入「查看報表」「預覽 每日總覽」「預覽 週報」「預覽 月報」或「設定報表 週報 20:00」。"


def claim(records, source, now):
  with records._session(source, write=True) as (db, route):
    if route.name != "提醒":
      return
    day = now.date().isoformat()
    for kind, at in db.execute("SELECT * FROM report_schedule ORDER BY rowid"):
      if now.strftime("%H:%M") < at:
        continue
      if (kind == "週報" and now.weekday() != 6) or (kind == "月報" and now.day != 1):
        continue
      if db.execute("SELECT 1 FROM report_delivery WHERE kind=? AND day=?", (kind, day)).fetchone():
        continue
      content = render(db, kind, now)
      ticket = db.execute("INSERT INTO report_delivery(kind,day,state) VALUES(?,?,?)",
                          (kind, day, "sending" if content else "empty")).lastrowid
      if content:
        return ticket, content


def settle(records, source, ticket, success):
  with records._session(source, write=True) as (db, route):
    if route.name == "提醒":
      db.execute("UPDATE report_delivery SET state=? WHERE id=? AND state='sending'",
                 ("sent" if success else "unknown", ticket))
