"""依明確的頻道及訊息前綴追蹤單筆記錄，不建立生活事件或手動待辦。"""

from datetime import datetime, timedelta
import re

from .routing import Purpose


CHANNELS = {
  "工作": ("等待回覆", 3),
  "學習": ("複習", 1),
  "想法": ("回顧", 7),
  "收藏": ("未讀", 7),
  "待辦": ("逾期彙整", 0),
}
COMMANDS = ("啟用追蹤", "停用追蹤", "查看追蹤", "完成追蹤", "重試追蹤")


def matches(channel, text):
  prefix = CHANNELS[channel][0]
  return re.fullmatch(prefix + r"(?:\s+|[：:]\s*)\S.*", text.strip(), re.S)


def command(records, source, text, now):
  words = text.split()
  with records._session(source, write=words[0] != "查看追蹤") as (db, route):
    if route.purpose != Purpose.ADMIN:
      return "無法操作。"
    if words == ["查看追蹤"]:
      rules = {r["channel"]: r for r in db.execute("SELECT * FROM channel_rule")}
      lines = []
      for channel, (prefix, _) in CHANNELS.items():
        row = rules.get(channel)
        state = "停用"
        if row and row["enabled"]:
          state = f"啟用，{row['days']} 天後提醒" if row["days"] else "啟用，列入每日總覽"
        lines.append(f"#{channel}｜{prefix}｜{state}")
      for item in db.execute("""SELECT i.*,r.content FROM channel_item i JOIN record r
          ON r.id=i.record_id JOIN channel_rule c ON c.channel=i.channel
          WHERE c.enabled=1 AND i.state!='done' AND r.source_state!='pending'
          ORDER BY i.due,i.record_id"""):
        due = datetime.fromtimestamp(item["due"], now.tzinfo)
        state = {"pending": f"{due:%Y-%m-%d %H:%M}", "sent": "已提醒"}.get(item["state"], "待核對")
        lines.append(f"#{item['record_id']} {item['channel']}｜{state}｜{item['content'][:70]}")
      return "\n".join(lines)
    if len(words) == 2 and words[0] in ("完成追蹤", "重試追蹤") and re.fullmatch(r"[0-9]{1,18}", words[1]):
      if words[0] == "完成追蹤":
        changed = db.execute("UPDATE channel_item SET state='done' WHERE record_id=? AND state!='done'",
                             (words[1],))
        return "追蹤已完成，原文保留。" if changed.rowcount else "查無未完成的追蹤。"
      changed = db.execute("""UPDATE channel_item SET state='pending' WHERE record_id=?
                              AND state IN ('sending','unknown')""", (words[1],))
      return "已安排重試。" if changed.rowcount else "查無待核對的追蹤。"
    if len(words) in (2, 3) and words[1].lstrip("#") in CHANNELS:
      channel = words[1].lstrip("#")
      prefix, days = CHANNELS[channel]
      if words[0] == "停用追蹤" and len(words) == 2:
        db.execute("UPDATE channel_rule SET enabled=0 WHERE channel=?", (channel,))
        return f"已停用 #{channel} 追蹤。"
      if words[0] == "啟用追蹤":
        if len(words) == 3:
          if channel == "待辦" or not re.fullmatch(r"[0-9]{1,4}天", words[2]):
            return "請使用「啟用追蹤 工作 3天」或「啟用追蹤 待辦」。"
          days = int(words[2][:-1])
        db.execute("""INSERT INTO channel_rule(channel,enabled,days,after_id)
          VALUES(?,1,?,(SELECT coalesce(max(id),0) FROM record))
          ON CONFLICT(channel) DO UPDATE SET enabled=1,days=excluded.days,after_id=excluded.after_id""",
                   (channel, days))
        if channel == "待辦":
          return "已啟用 #待辦 逾期彙整，將列入每日總覽。"
        return f"已啟用 #{channel}。新訊息請以「{prefix} 內容」開頭，{days} 天後提醒。"
    return "請輸入「查看追蹤」「啟用追蹤 工作 3天」「停用追蹤 工作」或「完成追蹤 記錄編號」。"


def capture(records, source, number, timezone):
  with records._session(source, write=True) as (db, route):
    if route.purpose != Purpose.RECORD or route.name not in CHANNELS:
      return
    row = db.execute("""SELECT r.created_utc,r.content,c.days FROM record r JOIN channel_rule c
      ON c.channel=? WHERE r.id=? AND r.channel_id=? AND r.author_id=? AND r.source_state='active'
      AND c.enabled=1 AND r.id>c.after_id""",
      (route.name, number, str(source.channel_id), str(source.user_id))).fetchone()
    if not row or not matches(route.name, row["content"]):
      return
    due = datetime.fromisoformat(row["created_utc"]).astimezone(timezone) + timedelta(days=row["days"])
    changed = db.execute("""INSERT INTO channel_item(record_id,channel,due,state)
      VALUES(?,?,?,'pending') ON CONFLICT(record_id) DO NOTHING""", (number, route.name, int(due.timestamp())))
    if changed.rowcount:
      return f"已追蹤 #{number}，預計 {due:%Y-%m-%d %H:%M} 提醒。可在 #管理 輸入「完成追蹤 {number}」。"


def claim(records, source, now):
  with records._session(source, write=True) as (db, route):
    if route.purpose != Purpose.REMINDER:
      return
    for row in db.execute("""SELECT i.*,r.content,r.channel_id FROM channel_item i
        JOIN channel_rule c ON c.channel=i.channel JOIN record r ON r.id=i.record_id
        WHERE i.state='pending' AND c.enabled=1 AND i.due<=? AND r.source_state!='pending'
        AND r.author_id=? ORDER BY i.due,i.record_id""", (int(now.timestamp()), str(source.user_id))):
      original = records.router.by_id.get(int(row["channel_id"]))
      if not original or original.name != row["channel"] or not matches(row["channel"], row["content"]):
        continue
      key = row["record_id"]
      db.execute("UPDATE channel_item SET state='sending' WHERE record_id=?", (key,))
      return key, f"#{row['channel']} 追蹤｜記錄 #{key}\n{row['content'][:800]}\n在 #查詢 輸入「原文 {key}」查看來源。"


def settle(records, source, key, message):
  with records._session(source, write=True) as (db, route):
    if route.purpose == Purpose.REMINDER:
      db.execute("""UPDATE channel_item SET state=?,message=?
                    WHERE record_id=? AND state='sending'""",
                 ("sent" if message else "unknown", str(message) if message else None, key))


def act(records, source, message, now, later):
  with records._session(source, write=True) as (db, route):
    if route.purpose != Purpose.REMINDER:
      return "無法操作。"
    changed = db.execute("""UPDATE channel_item SET state=?,due=?,message=NULL
      WHERE state='sent' AND message=? AND channel IN (SELECT channel FROM channel_rule WHERE enabled=1)
      AND record_id IN (SELECT id FROM record WHERE source_state!='pending')""",
      ("pending" if later else "done", int(now.timestamp()) + 86400, str(message)))
    if not changed.rowcount:
      return "此追蹤已失效。"
    return "已延後 24 小時。" if later else "追蹤已完成，原文保留。"


def overdue(db, now):
  if not db.execute("SELECT 1 FROM channel_rule WHERE channel='待辦' AND enabled=1").fetchone():
    return []
  stamp = int(now.timestamp())
  rows = db.execute("""SELECT t.id,r.content FROM todo t JOIN record r ON r.id=t.record_id
      WHERE r.source_state!='pending' AND (t.next_period<? OR EXISTS(
        SELECT 1 FROM occurrence o WHERE o.task=t.id AND o.finished IS NULL AND o.due<?))
      ORDER BY t.id""", (stamp, stamp))
  return [f"待辦 #{key}｜{content[:80]}" for key, content in rows]
