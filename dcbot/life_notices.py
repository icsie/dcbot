"""生活規則排程。通知與手動待辦各自追蹤。"""

from datetime import UTC, date
import json
import re

from .life import reading
from .rules import Event, decode_rule, evaluate, history, phase_for, save_event


def cycle_key(row, result):
  # 同一里程目標的後續讀數不開新期。組合條件共用一次通知。
  anchors = [(p.source, str(p.target)) for p in result.progress]
  return json.dumps([json.loads(row["definition"])["conditions"], anchors], sort_keys=True)


def inspect_rule(row, events, today):
  rule = decode_rule(row["definition"])
  start = date.fromisoformat(row["starts"])
  result = evaluate(rule, row["name"], start, events, today)
  lines = []
  for c, p in zip(rule.conditions, result.progress):
    if c.kind == "delta" and not p.missing:
      left = p.target - p.current
      lines.append(f"目前 {p.current:,}／目標 {p.target:,} 公里")
      if left:
        lines.append(f"{'剩餘' if left > 0 else '已超過'} {abs(left):,} 公里")
    elif isinstance(p.target, date):
      lines.append(f"目標日期 {p.target}")
      if c.kind == "idle":
        lines.append(f"請更新{c.field}。")
    elif c.kind == "below" and not p.missing:
      lines.append(f"{c.field} {p.current}，低於 {p.target}")
  phase = phase_for(rule, result, start, today)
  return rule, cycle_key(row, result), phase, lines


def ready(previous, phase, stamp, repeat):
  if not previous:
    return True
  if previous["state"] in ("sending", "unknown"):
    return False
  if previous["state"] == "failed":
    return stamp >= previous["claimed"] + 300
  if previous["snooze"]:
    return stamp >= previous["snooze"]
  if previous["phase"] == "early":
    return phase == "due"
  return phase == "due" and stamp >= previous["claimed"] + repeat * 86400


def claim(records, source, now):
  with records._session(source, write=True) as (db, route):
    if route.name != "提醒":
      return
    stamp = int(now.timestamp())
    last_subject = None
    for row in db.execute("SELECT * FROM life_rule WHERE enabled=1 ORDER BY subject,id"):
      if row["subject"] != last_subject:
        last_subject = row["subject"]
        events = history(db, last_subject, now.date())
      rule, cycle, phase, lines = inspect_rule(row, events, now.date())
      if not phase:
        continue
      if rule.daily:
        latest = db.execute("""SELECT snooze,state FROM life_notice WHERE rule_id=?
                               ORDER BY id DESC LIMIT 1""", (row["id"],)).fetchone()
        if latest and latest["state"] == "sent" and latest["snooze"] and stamp < latest["snooze"]:
          continue
      previous = db.execute("""SELECT * FROM life_notice WHERE rule_id=? AND cycle=?
                               ORDER BY id DESC LIMIT 1""", (row["id"], cycle)).fetchone()
      if not ready(previous, phase, stamp, rule.repeat_days):
        continue
      ticket = db.execute("""INSERT INTO life_notice(rule_id,cycle,phase,claimed,state)
                             VALUES(?,?,?,?,'sending')""", (row["id"], cycle, phase, stamp)).lastrowid
      label = "即將到期" if phase == "early" else "已到期"
      if rule.daily:
        label = "今天尚未完成"
        lines = [f"完成後按「完成」，或在 #生活 輸入「{row['subject']} {row['name']}完成」。"]
      title = f"生活提醒 #{ticket}｜{row['subject']}／{row['name']}｜{label}"
      return ticket, "\n".join([title, *lines])


def settle(records, source, ticket, message=None, forbidden=False):
  with records._session(source, write=True) as (db, route):
    if route.name != "提醒":
      return
    state = "sent" if message else ("failed" if forbidden else "unknown")
    db.execute("UPDATE life_notice SET state=?,message=? WHERE id=? AND state='sending'",
               (state, str(message) if message else None, ticket))


def reconcile(records, source, text):
  with records._session(source, write=True) as (db, route):
    if route.name != "管理":
      return "無法操作。"
    if text == "核對生活提醒":
      rows = db.execute("""SELECT n.id,r.subject,r.name FROM life_notice n JOIN life_rule r
                           ON r.id=n.rule_id WHERE n.state IN ('unknown','sending')""")
      return "\n".join(f"#{r['id']} {r['subject']}／{r['name']}" for r in rows) or "沒有待核對的生活提醒。"
    match = re.fullmatch(r"核對生活提醒 ([0-9]{1,18}) (未送達|已送達)", text)
    if not match:
      return "請輸入「核對生活提醒 編號 已送達」或「核對生活提醒 編號 未送達」。"
    state = "sent" if match[2] == "已送達" else "failed"
    changed = db.execute("""UPDATE life_notice SET state=?,claimed=CASE WHEN ?='failed' THEN 0 ELSE claimed END
                            WHERE id=? AND state IN ('unknown','sending')""", (state, state, match[1]))
    return "已核對。" if changed.rowcount else "查無待核對的通知。"


def act(records, source, message, action, now, value=None):
  with records._session(source, write=True) as (db, route):
    if route.name != "提醒":
      return "無法操作。"
    row = db.execute("""SELECT r.*,n.id ticket,n.cycle,n.snooze FROM life_notice n
                        JOIN life_rule r ON r.id=n.rule_id WHERE n.message=? AND n.state='sent'
                        AND r.enabled=1 AND NOT EXISTS (
                          SELECT 1 FROM life_notice newer WHERE newer.rule_id=r.id AND newer.id>n.id
                        )""", (str(message),)).fetchone()
    if not row:
      return "此提醒已失效。"
    subject, name = row["subject"], row["name"]
    events = history(db, subject, now.date())
    rule, cycle, phase, lines = inspect_rule(row, events, now.date())
    if not phase or cycle != row["cycle"]:
      return "此提醒已失效。"
    if action == "查看":
      refs = [f"#{e.record_id} {e.day} {e.action}" for e in events[-5:]]
      return "\n".join([f"{subject}／{name}", *lines, *refs])[:1900]
    if action == "延後":
      db.execute("UPDATE life_notice SET snooze=? WHERE id=?",
                 (int(now.timestamp()) + 86400, row["ticket"]))
      return "已延後 24 小時，起算值不變。"
    if action != "完成":
      return "無法操作。"
    fields = {c.field for c in rule.conditions if c.field}
    if name == "驗車":
      fields.add("里程")
    if len(fields) > 1:
      return "請在生活頻道分別回報各項讀數。"
    readings = {}
    if fields:
      field = fields.pop()
      if value is None:
        return ("input", "儀表總里程（公里）" if field == "里程" else field)
      if not re.fullmatch(r"[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2}", value):
        return "請重新按完成並填寫有效的非負整數。"
      number = int(value.replace(",", ""))
      if field == "里程":
        try:
          reading(events, now.date(), {}, name, "total", number)
        except ValueError as error:
          return str(error)
      readings[field] = number
    content = f"{subject} {name}完成 " + " ".join(f"{k}{v}" for k, v in readings.items())
    key = db.execute("""INSERT INTO record(space_id,author_id,channel_id,message_id,created_utc,
                        kind,category,content) VALUES(1,?,?,?,?, 'RECORD','生活',?)""",
                     (str(source.user_id), str(source.channel_id), f"life:{message}",
                      now.astimezone(UTC).isoformat(), content.strip())).lastrowid
    save_event(db, subject, Event(key, now.date(), name, readings))
    db.execute("UPDATE life_notice SET state='done' WHERE id=?", (row["ticket"],))
    if rule.daily:
      return f"已記錄 #{key} {subject}／{name}，今天已完成，明天再提醒。"
    return f"已記錄 #{key} {subject}／{name}完成。"
