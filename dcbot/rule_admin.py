"""私人管理頻道的規則指令。未確認的變更只保留在記憶體。"""

from contextlib import closing
from dataclasses import asdict, replace
from datetime import date, datetime
import json
import re
import secrets
import sqlite3

from .rules import Condition, Rule, add_rule, decode_rule, evaluate, history
from .storage import open_database


HELP = """新增規則 汽車 保養 每5000公里
查看規則 [對象]、測試規則 編號、修改規則 編號 新條件
暫停規則、啟用規則、刪除規則 後接編號
確認規則 確認碼、取消規則"""


def condition(text, name):
  if text in ("每天", "每日"):
    return Condition("days", 1, anchor=name)
  if m := re.fullmatch(r"每(\d{1,8})公里", text):
    return Condition("delta", int(m[1]), "里程")
  if m := re.fullmatch(r"每(\d{1,4})(個月|天)", text):
    return Condition("months" if m[2] == "個月" else "days", int(m[1]), anchor=name)
  calendar = re.sub(r"月(?=[,，、])", "", text)
  if m := re.fullmatch(r"每年(\d{1,2}(?:[,，、]\d{1,2})*)月(?:(\d{1,2})日)?", calendar):
    months = tuple(sorted(set(map(int, re.split("[,，、]", m[1])))))
    return Condition("calendar", months=months, day=int(m[2] or 1))
  if m := re.fullmatch(r"(\d{1,4})天未更新提醒", text):
    return Condition("idle", int(m[1]), name)
  if m := re.fullmatch(r"(.+?)低於(\d{1,8})(?:包|瓶|件|個)?", text):
    return Condition("below", int(m[2]), m[1])
  if m := re.fullmatch(r"(.+?)後提醒", text):
    return Condition("event", anchor=m[1])
  raise ValueError("無法辨識條件。請用「每5000公里」「每6個月」或「每年5,11月」等格式。")


def parse(text, name, old=None):
  if len(text) > 120:
    raise ValueError("條件過長。")
  if old:
    if old.daily and (text.endswith("催辦") or text.endswith("提醒") and text.startswith("提前")):
      raise ValueError("每日規則每天提醒一次，無須設定提前或催辦。")
    if m := re.fullmatch(r"每(\d{1,4})天催辦", text):
      return replace(old, repeat_days=int(m[1]))
    if m := re.fullmatch(r"提前(\d{1,8})(公里|天)提醒", text):
      field = "early_km" if m[2] == "公里" else "early_days"
      allowed = {"delta"} if field == "early_km" else {"months", "days", "calendar"}
      if not any(c.kind in allowed for c in old.conditions):
        raise ValueError("提前提醒的單位與規則條件不符。")
      return replace(old, **{field: int(m[1])})
    if text == "取消重設":
      return replace(old, resets=())
  parts = text.split("或")
  conditions = tuple(condition(part, name) for part in parts)
  return replace(old, conditions=conditions, mode="any") if old else Rule(conditions)


def describe(rule):
  if rule.daily:
    return "每天一次｜當天完成後停止提醒"
  parts = []
  for c in rule.conditions:
    if c.kind == "calendar":
      parts.append("每年" + "、".join(map(str, c.months)) + f"月{c.day}日")
    elif c.kind in ("days", "months"):
      unit = "天" if c.kind == "days" else "個月"
      parts.append(f"{c.anchor}後{c.amount}{unit}")
    elif c.kind == "event":
      parts.append(f"{c.anchor}後提醒")
    elif c.kind == "idle":
      parts.append(f"{c.field}連續{c.amount}天未更新")
    elif c.kind == "below":
      parts.append(f"{c.field}低於{c.amount}")
    else:
      parts.append(f"每{c.amount}公里")
  summary = (" 或 " if rule.mode == "any" else " 且 ").join(parts)
  if rule.resets:
    summary += "｜重設事件 " + "、".join(rule.resets)
  kinds = {c.kind for c in rule.conditions}
  if "delta" in kinds:
    summary += f"｜提前{rule.early_km}公里"
  if kinds & {"calendar", "days", "months"}:
    summary += f"｜提前{rule.early_days}天"
  return summary + f"｜每{rule.repeat_days}天催辦"


def preview(db, row, rule, now):
  today = now.date()
  events = history(db, row["subject"], today)
  result = evaluate(rule, row["name"], date.fromisoformat(row["starts"]), events, today)
  if rule.daily:
    if not result.due:
      label = "今天已完成" if result.progress[0].source else "尚未開始"
      return f"{label}｜下次 {result.progress[0].target}"
    if not row["enabled"]:
      return "今天尚未完成。"
    notice = db.execute("SELECT * FROM life_notice WHERE rule_id=? ORDER BY id DESC LIMIT 1",
                        (row["id"],)).fetchone()
    delivery = "下次掃描會在 #提醒 通知你。"
    if notice and notice["snooze"] and notice["snooze"] > now.timestamp():
      until = datetime.fromtimestamp(notice["snooze"], now.tzinfo)
      delivery = f"已延後至 {until:%m/%d %H:%M}。"
    elif notice and datetime.fromtimestamp(notice["claimed"], now.tzinfo).date() == today:
      if notice["state"] == "sent":
        delivery = "今天已送出提醒。"
      elif notice["state"] in ("unknown", "sending"):
        delivery = "發送狀態待確認，請查看「核對生活提醒」。"
      elif notice["state"] == "failed":
        delivery = "發送失敗，稍後重試。"
    return (f"今天尚未完成。{delivery}\n"
            f"可在 #生活 輸入「{row['subject']} {row['name']}完成」，或按 #提醒 的「完成」。")
  details = []
  for p in result.progress:
    if p.missing:
      details.append("缺少起算資料")
    elif p.target is not None:
      details.append(f"目標 {p.target}" + (f"／目前 {p.current}" if p.current is not None else ""))
  return "｜".join(["已達條件" if result.due else "未達條件", *details])


class RuleAdmin:
  """由 RecordClient 在管理頻道權限檢查及操作鎖內呼叫。"""

  def __init__(self, path, source):
    self.path = path
    self.source = source
    self.starts = None
    self.pending = None

  def command(self, source, text, now):
    if source != self.source:
      return "無法操作。"
    try:
      with closing(open_database(self.path)) as db, db:
        db.row_factory = sqlite3.Row
        words = text.split()
        if not words:
          return HELP
        write = words[0] in ("確認規則", "暫停規則", "啟用規則")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        return self.run(db, words, now)
    except ValueError as error:
      return str(error)
    except sqlite3.Error:
      return "規則操作失敗，請核對資料庫版本與狀態後重試。"

  def propose(self, now, subject, name, rule, row=None):
    code = secrets.token_hex(3)
    self.pending = (code, now, subject, name, rule, row)
    summary = describe(rule) if rule else "刪除規則，保留事件原文"
    previous = ""
    if row:
      previous = f"#{row['id']:03} 原設定 {describe(decode_rule(row['definition']))}\n"
    return (f"{subject}／{name}\n{previous}預計套用 {summary}\n"
            f"請在 10 分鐘內輸入「確認規則 {code}」或「取消規則」。")

  def confirm(self, db, code, now):
    if not self.pending or self.pending[0] != code:
      return "確認碼無效，請核對最近一次預覽。"
    _, created, subject, name, rule, row = self.pending
    self.pending = None
    if not 0 <= (now-created).total_seconds() < 600:
      return "預覽已過期，請重新輸入。"
    current = db.execute("SELECT * FROM life_rule WHERE subject=? AND name=?", (subject, name)).fetchone()
    if current != row:
      return "設定已變更，請重新預覽。"
    if not row:
      key = add_rule(db, subject, name, self.starts or now.date(), rule)
      answer = f"已新增規則 #{key:03} {subject}／{name}"
      if rule.daily:
        row = db.execute("SELECT * FROM life_rule WHERE id=?", (key,)).fetchone()
        answer += "\n每天一次，今天開始。\n" + preview(db, row, rule, now)
      return answer
    key = row["id"]
    if not rule:
      db.execute("DELETE FROM life_rule WHERE id=?", (key,))
      return f"已刪除規則 #{key:03}，原始記錄保留。"
    db.execute("UPDATE life_rule SET definition=? WHERE id=?", (json.dumps(asdict(rule)), key))
    return f"已修改規則 #{key:03} {subject}／{name}"

  def run(self, db, words, now):
    command, *args = words
    if command == "確認規則" and len(args) == 1:
      return self.confirm(db, args[0], now)
    if command == "取消規則" and not args:
      self.pending = None
      return "已取消預覽，已儲存的規則不變。"
    if command == "查看規則" and len(args) <= 1:
      rows = db.execute("SELECT * FROM life_rule WHERE (? IS NULL OR subject=?) ORDER BY id",
                        (args[0] if args else None,) * 2)
      return "\n".join(
        f"#{r['id']:03} {r['subject']}／{r['name']}｜{'啟用' if r['enabled'] else '暫停'}｜"
        + describe(decode_rule(r["definition"])) for r in rows) or "尚無相符規則。"
    if command == "新增規則" and len(args) in (2, 3):
      if len(args) == 2 and "低於" in args[1]:
        args.insert(1, "補貨")
      if len(args) != 3 or any(len(x) > 40 for x in args[:2]):
        return HELP
      subject, name, text = args
      target = text.removeprefix("重設") if text.startswith("重設") else name
      row = db.execute("SELECT * FROM life_rule WHERE subject=? AND name=?", (subject, target)).fetchone()
      if text.startswith("重設"):
        if not row or target == name:
          return "請先建立同一對象的目標規則，且不可重設自身。"
        rule = decode_rule(row["definition"])
        if name in rule.resets:
          return "已設定此重設事件。"
        return self.propose(now, subject, target, replace(rule, resets=rule.resets+(name,)), row)
      if row:
        return f"已有規則 #{row['id']:03}，請使用修改規則。"
      return self.propose(now, subject, name, parse(text, name))
    if not args or not re.fullmatch(r"\d{1,18}", args[0]):
      return HELP
    row = db.execute("SELECT * FROM life_rule WHERE id=?", (int(args[0]),)).fetchone()
    if not row:
      return "查無此規則。"
    rule = decode_rule(row["definition"])
    subject, name = row["subject"], row["name"]
    if command == "修改規則" and len(args) == 2:
      return self.propose(now, subject, name, parse(args[1], name, rule), row)
    if len(args) != 1:
      return HELP
    if command == "刪除規則":
      return self.propose(now, subject, name, None, row)
    if command == "測試規則":
      state = "僅預覽" if row["enabled"] else "已暫停，不發送提醒"
      return f"{state} {subject}／{name}｜{describe(rule)}\n" + preview(db, row, rule, now)
    if command in ("啟用規則", "暫停規則"):
      enabled = command == "啟用規則"
      db.execute("UPDATE life_rule SET enabled=? WHERE id=?", (enabled, row["id"]))
      row = db.execute("SELECT * FROM life_rule WHERE id=?", (row["id"],)).fetchone()
      result = preview(db, row, rule, now) if enabled else "保留事件與進度"
      return f"已{command} #{row['id']:03}｜{result}"
    return HELP
