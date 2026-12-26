"""唯讀追蹤查詢。由 Search 在已驗證的查詢工作階段呼叫。"""

from datetime import date, datetime

from .life_notices import cycle_key
from .rules import decode_rule, evaluate, history, phase_for


def event_text(event):
  details = [f"{event.day} {event.action}"]
  for field, value in event.readings.items():
    details.append(f"{value:,} 公里" if field == "里程" else f"{field} {value:,}")
  details.append(f"#{event.record_id}")
  return " ".join(details)


def difference(left, unit):
  if left == 0:
    return "今天到期" if unit == "天" else "已達目標"
  return f"{'剩餘' if left > 0 else '已超過'} {abs(left):,} {unit}"


def rule_lines(db, row, events, now):
  today = now.date()
  name = row["name"]
  rule = decode_rule(row["definition"])
  starts = date.fromisoformat(row["starts"])
  result = evaluate(rule, name, starts, events, today)
  phase = phase_for(rule, result, starts, today)
  completed = next((e for e in reversed(events) if e.action == name), None)
  state = {"early": "即將到期", "due": "已到期", None: "追蹤中"}[phase]
  if today < starts:
    state = "尚未開始"
  elif rule.daily:
    state = "今天尚未完成" if result.due else "今天已完成"
  elif all(p.missing for p in result.progress):
    state = "待補資料"
  elif any(c.kind == "below" for c in rule.conditions) and result.due:
    state = "低於門檻"
  if not row["enabled"]:
    state = "已暫停｜" + state if rule.daily else "已暫停"
  elif phase:
    notice = db.execute("""SELECT snooze,cycle,state FROM life_notice
                           WHERE rule_id=? ORDER BY id DESC LIMIT 1""", (row["id"],)).fetchone()
    if (notice and notice["state"] == "sent" and notice["snooze"]
        and notice["snooze"] > now.timestamp()
        and (rule.daily or notice["cycle"] == cycle_key(row, result))):
      until = datetime.fromtimestamp(notice["snooze"], now.tzinfo)
      state += f"｜延後至 {until:%m/%d %H:%M}"
  lines = [f"**{name}**｜{state}"]
  if completed:
    lines.append("上次完成 " + event_text(completed))
  elif rule.daily or any(c.kind == "delta" for c in rule.conditions):
    lines.append("尚無完成記錄")
  if rule.daily:
    if result.due and row["enabled"]:
      lines.append(f"完成後在 #生活 輸入「{row['subject']} {name}完成」。")
    elif not result.due:
      lines.append(f"下次 {result.progress[0].target}")
    return lines
  for c, p in zip(rule.conditions, result.progress):
    if p.missing:
      if c.kind == "delta":
        lines.append(f"請補登上次{name}的日期與總里程。")
      else:
        lines.append(f"尚無「{c.anchor or c.field}」記錄。")
      continue
    ref = next((e for e in reversed(events) if e.record_id == p.source), None)
    if ref and ref != completed:
      lines.append(("重設起點 " if ref.action in rule.resets else "依據 ") + event_text(ref))
    if c.kind == "delta":
      lines.append(f"下次 {p.target:,} 公里｜" + difference(p.target - p.current, "公里"))
    elif isinstance(p.target, date):
      lines.append(f"下次 {p.target}｜" + difference((p.target - today).days, "天"))
    elif c.kind == "below":
      lines.append(f"{c.field} {p.current:,}｜低於 {p.target:,} 時提醒")
    elif c.kind == "event":
      lines.append(f"觸發事件 {c.anchor}")
  return lines


def tracking_query(db, text, now):
  if not text.endswith("狀態"):
    return None
  subject = text[:-2].strip()
  rows = db.execute("SELECT * FROM life_rule WHERE subject=? ORDER BY id", (subject,)).fetchall()
  if not rows:
    return None  # 沒有對應的追蹤對象，維持字面搜尋。
  events = history(db, subject, now.date())
  lines = [f"**{subject}狀態**｜{now.date()}"]
  if events:
    lines.append("最近回報 " + event_text(events[-1]))
    mileage = next((e for e in reversed(events) if "里程" in e.readings), None)
    if mileage and mileage != events[-1]:
      lines.append("最近里程 " + event_text(mileage))
  else:
    lines.append("尚無回報")
  for row in rows:
    lines.append("")
    lines.extend(rule_lines(db, row, events, now))
  if events:
    lines.append(f"\n查看來源請輸入「原文 {events[-1].record_id}」，可替換為上方任一記錄編號。")
  return "\n".join(lines)
