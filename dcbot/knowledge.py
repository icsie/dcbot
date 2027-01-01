"""知識庫的交易與本機排序。"""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
import re
import uuid

from .ai_queue import CHANNELS


class Invalid(ValueError):
  pass


def normalize(word):
  name = " ".join(word.split())
  if not name or len(name) > 32 or not name.isprintable():
    raise Invalid("標籤須為 1 到 32 個可顯示字元。")
  return name


def change_tags(db, number, names, mode, event=None, now=None):
  event = str(event or uuid.uuid4())
  if db.execute("SELECT 1 FROM tag_event WHERE event_id=?", (event,)).fetchone():
    return "已處理過這次操作。"
  old = {t[0].casefold(): t[0] for t in db.execute(
    "SELECT tag FROM record_tag WHERE record_id=?", (number,))}
  new = {} if mode == "replace" else old.copy()
  skipped = 0
  for word in names:
    name = normalize(word)
    key = name.casefold()
    if mode == "toggle" and key in new:
      del new[key]
    elif key not in new:
      if len(new) == 10:
        skipped += 1
      else:
        new[key] = name
  # 沒有異動時也記下請求，避免稍後重送又把已移除的詞加回。
  receipt = f"tag:{number}:{event}"
  if not db.execute("INSERT OR IGNORE INTO todo_event(message) VALUES(?)", (receipt,)).rowcount:
    return "已處理過這次操作。"
  stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
  for action, labels in (("remove", old), ("add", new)):
    for key, label in labels.items():
      if key in old and key in new:
        continue
      if action == "remove":
        db.execute("DELETE FROM record_tag WHERE record_id=? AND tag=?", (number, label))
      else:
        db.execute("INSERT INTO record_tag VALUES(?,?)", (number, label))
      db.execute("""INSERT INTO tag_event(event_id,tag_id,record_id,action,created_utc)
        SELECT ?,id,?,?,? FROM tag WHERE name=?""", (event, number, action, stamp, label))
  return f"已選 {len(new)}/10，略過 {skipped} 個。"


def rerank(db, number, words):
  if not words:
    return words
  history = {}
  for name in words:
    r = db.execute("""SELECT click_count, max(0,30-(julianday('now')-julianday(last_used_at))),
      (SELECT count(DISTINCT x.record_id) FROM record_tag x JOIN record_tag y USING(record_id)
       WHERE x.tag=t.name AND y.tag IN (SELECT tag FROM record_tag WHERE record_id=?)
       AND x.tag!=y.tag) FROM tag t WHERE name=?""", (number, name)).fetchone()
    history[name] = tuple(v or 0 for v in r) if r else (0, 0, 0)
  peaks = [max(column) or 1 for column in zip(*history.values())]
  def score(pair):
    i, word = pair
    return .6 * (1-i/len(words)) + sum(w*v/m for w, v, m in
      zip((.2, .1, .1), history[word], peaks))
  return [word for _, word in sorted(enumerate(words), key=score, reverse=True)]


def response(db, source, job, message=None):
  row = db.execute("""SELECT a.*,r.content,r.channel_id,r.category FROM llm_response a
    JOIN record r ON r.id=a.record_id WHERE a.id=? AND r.space_id=1 AND r.author_id=?
    AND r.channel_id=? AND r.source_state!='pending' AND a.source_edited_utc IS r.edited_utc
    AND a.state='ready' AND NOT EXISTS (SELECT 1 FROM llm_response b
    WHERE b.record_id=r.id AND b.version>a.version)""",
    (job, str(source.user_id), str(source.channel_id))).fetchone()
  if not row or (message and row["message_id"] != str(message)):
    raise Invalid("來源或回答已失效，請查看最新版本。")
  return row


def similar(db, number, owner, channels):
  allowed = {str(n) for n in channels}
  rows = {r[0]: r[1] for r in db.execute("""SELECT id,content,channel_id FROM record
    WHERE space_id=1 AND author_id=? AND kind='RECORD' AND source_state!='pending'""",
    (str(owner),)) if r[2] in allowed}
  if number not in rows:
    return []
  labels = defaultdict(set)
  for n, tag in db.execute("""SELECT record_id,tag FROM record_tag UNION
    SELECT a.record_id,t.name FROM llm_response a JOIN llm_keyword k ON k.response_id=a.id
    JOIN tag t ON t.id=k.tag_id JOIN record r ON r.id=a.record_id WHERE a.state='ready'
    AND a.source_edited_utc IS r.edited_utc AND a.version=(SELECT max(version)
    FROM llm_response WHERE record_id=r.id)"""):
    labels[n].add(tag.casefold())
  relations = {a+b-number: state for a,b,state in db.execute(
    "SELECT record_id,related_id,state FROM record_relation WHERE record_id=? OR related_id=?",
    (number, number))}
  def terms(text):
    parts = re.findall(r"[a-z0-9+#]+|[\u3400-\u9fff]+", text.casefold())
    return {p[i:i+2] for p in parts if p[0] >= "\u3400" for i in range(len(p)-1)} | set(parts)
  base = terms(rows[number])
  results = []
  for n, content in rows.items():
    if n == number or relations.get(n) == "ignored":
      continue
    common = labels[n] & labels[number]
    shared = base & terms(content)
    score = 5*(n in relations) + 3*len(common) + min(4, len(shared))
    if score:
      words = sorted(common) + sorted(shared-common, key=lambda w: (-len(w), w))
      results.append((score, n, "、".join(words[:4])[:80] or "已關聯", content))
  return sorted(results, reverse=True)


def operate(records, source, job, message, action="show", value=None, event=None):
  with records._session(source, write=action!="show") as (db, route):
    row = response(db, source, job, message)
    number = row["record_id"]
    def options():
      return [dict(t) for t in db.execute("""SELECT t.id,t.name,t.click_count,k.rank,
        EXISTS(SELECT 1 FROM record_tag WHERE record_id=? AND tag=t.name) AS selected
        FROM llm_keyword k JOIN tag t ON t.id=k.tag_id WHERE response_id=? ORDER BY rank""",
        (number, job))]
    info = ""
    if action in ("toggle", "all", "custom"):
      names = [value] if action == "custom" else [
        t["name"] for t in options() if action == "all" or t["id"] == value]
      info = change_tags(db, number, names, action, event)
    matches = similar(db, number, source.user_id, records.router.by_id)
    if action in ("link", "ignore", "read", "merge"):
      target = next((m for m in matches[:3] if m[1] == value), None)
      if not target:
        raise Invalid("相關記錄已失效。")
      if action == "read":
        return target[3]
      if action == "merge":
        return target
      db.execute("""INSERT INTO record_relation(record_id,related_id,state) VALUES(?,?,?)
        ON CONFLICT(record_id,related_id) DO UPDATE SET state=excluded.state""",
        (*sorted((number, value)), "linked" if action=="link" else "ignored"))
      return "已建立關聯。" if action=="link" else "已忽略。"
    count = db.execute("SELECT count(*) FROM record_tag WHERE record_id=?", (number,)).fetchone()[0]
    return dict(row), options(), matches[:3], count, info, CHANNELS[route.name]


def window(now, args):
  start = now.date()
  if "本週" in args:
    start -= timedelta(days=start.weekday())
  elif "本月" in args:
    start = start.replace(day=1)
  elif "今年" in args:
    start = start.replace(month=1, day=1)
  else:
    return ""
  return datetime.combine(start, datetime.min.time(), now.tzinfo).astimezone(UTC).isoformat()


def stats(db, text, now, router):
  cmd, _, arg = text.partition(" ")
  if cmd == "標籤" and arg and not re.match(r"^\d+(\s|$)", arg):
    tag = db.execute("SELECT * FROM tag WHERE name=?", (" ".join(arg.split()),)).fetchone()
    if not tag:
      return "尚無此標籤。"
    common = db.execute("""SELECT y.tag,count(*) FROM record_tag x JOIN record_tag y USING(record_id)
      WHERE x.tag=? AND x.tag!=y.tag GROUP BY y.tag ORDER BY 2 DESC LIMIT 6""", (tag["name"],))
    sources = db.execute("""SELECT r.id,r.category FROM record_tag x JOIN record r ON r.id=x.record_id
      WHERE x.tag=? AND r.source_state!='pending' ORDER BY r.id DESC LIMIT 15""", (tag["name"],))
    return (f"{tag['name']}｜選取 {tag['click_count']}｜關聯 {tag['usage_count']}｜建議 {tag['suggestion_count']}"
            f"\n首次 {tag['first_used_at'] or '無'}｜最近 {tag['last_used_at'] or '無'} UTC\n共同詞 " +
            ("、".join(f"{t}({n})" for t,n in common) or "無") + "\n來源 " +
            ("、".join(f"#{n} {c or '未分類'}" for n,c in sources) or "無"))
  if cmd not in ("熱門標籤", "最近標籤"):
    return
  args = arg.split()
  channel = next((str(n) for n,r in router.by_id.items() if r.name in args), None)
  rows = db.execute("""SELECT t.name,count(*) AS hits,max(e.rowid) AS last FROM tag_event e
    JOIN tag t ON e.tag_id=t.id JOIN record r ON e.record_id=r.id WHERE e.action='add'
    AND julianday(e.created_utc)>=coalesce(julianday(?),0) AND julianday(e.created_utc)<=julianday(?)
    AND (? IS NULL OR r.channel_id=?) GROUP BY t.id ORDER BY CASE WHEN ?='熱門標籤' THEN hits END DESC,
    last DESC LIMIT 20""", (window(now,args), now.isoformat(), channel, channel, cmd))
  return text + "\n" + ("\n".join(f"{i}. {name} · {count}" for i,(name,count,_) in enumerate(rows,1)) or "尚無採用記錄。")
