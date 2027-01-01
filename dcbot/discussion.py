"""私人討論串。只在明確確認後引用指定記錄。"""
from datetime import UTC, datetime
import json
from hashlib import blake2s
import re

from .knowledge import Invalid, response, similar
from .routing import Purpose
from .ai_queue import CHANNELS, eligible


def title(number, content, ordinal=1, answer=None):
  """只用已保存文字。預覽、建立及舊討論列表共用。"""
  heading = re.search(r"(?m)^(?:#{1,4}\s+|(?:標題|主題)[：:]\s*)(.{4,60})$",answer or "")
  text = heading[1] if heading else content or ""
  clean = re.sub(r"(?i)https?://\S+|<[^>]+>|\S*@\S+"," ",text)
  clean = re.sub(r"(?is)(?:密碼|金鑰|token|secret|password|api[_ -]?key|私鑰).*","",clean)
  clean = re.sub(r"[A-Za-z0-9_-]{20,}|\d{8,}","",clean)
  parts = []
  for part in re.split(r"[。！？!?\n]",clean):
    part = re.sub(r"^(?:你好|您好|請問|請幫我|我想知道|想請教|請解釋|如何)[，, ]*",""," ".join(part.split()))
    if part.strip(" #*-"):
      parts.append(part.strip(" #*-"))
  topic = next((p for p in parts if len(p)>=4),parts[0] if parts else "私人討論")[:24]
  suffix = f" · {ordinal}" if ordinal>1 else ""
  return f"#{number} {topic}{suffix}"


def next_title(records,source,job):
  with records._session(source) as (db,route):
    row = response(db,source,job)
    check(db,CHANNELS[route.name])
    n = db.execute("""SELECT count(*) FROM discussion d JOIN llm_response a
      ON d.response_id=a.id WHERE a.record_id=?""",(row["record_id"],)).fetchone()[0]
    return title(row["record_id"],row["content"],n+1,row["answer"])


def check(db, key):
  if not db.execute("SELECT 1 FROM llm_setting WHERE channel=? AND enabled=1", (key,)).fetchone():
    raise Invalid("請先在 #管理 啟用該來源的 AI。")


def begin(records, source, job, thread, other=0):
  with records._session(source, write=True) as (db, route):
    row = response(db, source, job)
    check(db, CHANNELS[route.name])
    if other:
      matches = similar(db, row["record_id"], source.user_id, records.router.by_id)
      if other not in [x[1] for x in matches[:3]]:
        raise Invalid("合併來源已失效。")
      related = db.execute("SELECT content,channel_id FROM record WHERE id=?", (other,)).fetchone()
      related_route = records.router.by_id[int(related[1])]
      if related_route.name in CHANNELS:
        check(db,CHANNELS[related_route.name])
      if not eligible(related[0]) or db.execute("""SELECT 1 FROM llm_response
          WHERE record_id=? AND error_code='optout'""",(other,)).fetchone():
        raise Invalid("該來源已略過 AI。")
    n = db.execute("INSERT INTO discussion(response_id,thread_id) VALUES(?,?)",
                   (job,str(thread))).lastrowid
    if other:
      # 僅保存參照，不複製另一筆私人原文。
      db.execute("""INSERT INTO discussion_message(discussion_id,message_id,role,content)
        VALUES(?,?,'user','')""", (n,f"ref:{n}:{other}"))


def context(records, source, thread, *, question=None, event=None, answer=None,
            summary=False, close=False, export=None, version=None, channels=None, validate_only=False):
  with records._session(source, write=not validate_only) as (db, route):
    if route.purpose != Purpose.DISCUSSION:
      raise Invalid("請在原討論串操作。")
    row = db.execute("""SELECT d.*,a.answer,r.content,r.id AS number,r.channel_id
      FROM discussion d JOIN llm_response a ON a.id=d.response_id JOIN record r ON r.id=a.record_id
      WHERE d.thread_id=? AND d.closed_utc IS NULL AND r.author_id=? AND r.source_state!='pending'
      AND a.state='ready' AND a.source_edited_utc IS r.edited_utc AND
      a.version=(SELECT max(version) FROM llm_response WHERE record_id=r.id)""",
      (str(thread), str(source.user_id))).fetchone()
    if not row:
      raise Invalid("討論已結束或來源已失效。")
    n = row["id"]
    if close:
      db.execute("UPDATE discussion SET closed_utc=CURRENT_TIMESTAMP WHERE id=?", (n,))
      return "討論已結束。"
    key = next((k for k in ("ideas","study") if str(channels[k])==row["channel_id"]), None)
    check(db,key)
    ref = db.execute("""SELECT message_id FROM discussion_message WHERE discussion_id=?
      AND message_id LIKE 'ref:%'""", (n,)).fetchone()
    extra = ""
    if ref:
      more = db.execute("""SELECT content,channel_id FROM record WHERE id=? AND source_state!='pending'
        AND author_id=?""", (ref[0].split(":")[-1],str(source.user_id))).fetchone()
      if not more or not eligible(more[0]):
        raise Invalid("另一筆來源已失效。")
      for k in ("ideas","study"):
        if str(channels[k])==more[1]:
          check(db,k)
      extra = more[0]
    if validate_only:
      return
    if export:
      draft = row["summary"]
      if not draft:
        raise Invalid("請先輸入「整理摘要」。")
      latest = db.execute("SELECT max(id) FROM discussion_message WHERE discussion_id=?", (n,)).fetchone()[0]
      # 手動編輯摘要不會新增對話，確認按鈕也必須綁定預覽文字。
      snapshot = f"{n}:{latest}:{draft}".encode("utf-8")
      current = int.from_bytes(blake2s(snapshot,digest_size=12).digest(),"big")
      if version is None:
        return draft, current
      if version!=current:
        raise Invalid("討論已更新，請重新預覽。")
      token = f"discussion:{n}:{export}"
      if db.execute("SELECT 1 FROM deleted_source WHERE message_id=?", (token,)).fetchone():
        return "已轉存過。"
      todo = export=="todos"
      cur = db.execute("""INSERT INTO record(space_id,author_id,channel_id,message_id,created_utc,
        kind,category,content) VALUES(1,?,?,?,?,?,?,?) ON CONFLICT(space_id,message_id) DO NOTHING""",
        (str(source.user_id),str(channels[export]),token,datetime.now(UTC).isoformat(),
         "TODO" if todo else "RECORD",None if todo else "學習",draft))
      if not cur.rowcount:
        return "已轉存過。"
      if todo:
        task = db.execute("INSERT INTO todo(record_id) VALUES(?)", (cur.lastrowid,)).lastrowid
        return f"已建立待辦 #{task}，可到 #待辦 輸入「排程 {task} 3」。"
      return f"已轉存學習記錄 #{cur.lastrowid}。"
    if answer is not None:
      db.execute("""INSERT INTO discussion_message(discussion_id,message_id,role,content)
        VALUES(?,?,'assistant',?)""",(n,f"reply:{event}",answer))
      if summary:
        db.execute("UPDATE discussion SET summary=? WHERE id=?", (answer,n))
      return answer
    if not db.execute("""INSERT OR IGNORE INTO discussion_message(discussion_id,message_id,role,content)
      VALUES(?,?,'user',?)""", (n,str(event),question)).rowcount:
      return
    history = db.execute("""SELECT role,substr(content,1,1200) FROM discussion_message
      WHERE discussion_id=? AND message_id NOT LIKE 'ref:%' ORDER BY id DESC LIMIT 7""",(n,)).fetchall()
    tags = [t[0] for t in db.execute("SELECT tag FROM record_tag WHERE record_id=?", (row["number"],))]
    return json.dumps({"原文":row["content"],"回答":row["answer"][:3000],"標籤":tags,
                       "合併原文":extra,"對話":[tuple(x) for x in reversed(history)]},ensure_ascii=False)
