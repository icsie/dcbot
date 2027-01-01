"""有界地端分析。只有短暫的狀態轉換持有 SQLite 交易。"""

import asyncio
from .environment import setting

from . import analysis, llm


CHANNELS = {"想法": "ideas", "學習": "study"}


def eligible(text):
  text = text.strip()
  return bool(text) and not text.startswith(("!", "/", "AI重試 ", "回顧 ", "複習 "))


class AnalysisQueue:
  def __init__(self, records, admin, health, *, workers=1, waiting=5):
    if workers < 1 or waiting < 0:
      raise ValueError("無效的佇列容量")
    self.records = records
    self.admin = admin
    self.health = health
    self.capacity = workers + waiting
    self.slots = asyncio.Semaphore(workers)
    self.tasks = set()
    self.lock = asyncio.Lock()
    self.closed = False

  def recover(self):
    with self.records._session(self.admin, write=True) as (db, _):
      return db.execute("""UPDATE llm_response SET state='failed',error_code='interrupted',
        finished_utc=CURRENT_TIMESTAMP WHERE state IN ('queued','running')
        OR (state='ready' AND error_code='publishing')""").rowcount

  def _delivery(self, source, job, failed=False):
    with self.records._session(source, write=True) as (db, _):
      if failed:
        db.execute("""UPDATE llm_response SET state='failed',error_code='delivery',
          finished_utc=CURRENT_TIMESTAMP WHERE id=? AND (state IN ('queued','running')
          OR (state='ready' AND error_code='publishing'))""", (job,))
      else:
        db.execute("""UPDATE llm_response SET error_code=NULL
          WHERE id=? AND state='ready' AND error_code='publishing'""", (job,))

  def _reserve(self, source, number, retry, busy):
    with self.records._session(source, write=True) as (db, route):
      key = CHANNELS.get(route.name)
      row = db.execute("""SELECT content,edited_utc FROM record WHERE id=? AND space_id=1
        AND author_id=? AND channel_id=? AND source_state!='pending' AND kind='RECORD'""",
        (number, str(source.user_id), str(source.channel_id))).fetchone()
      if not row:
        return f"本頻道找不到可分析的記錄 #{number}，請用 /list {number} 核對來源。"
      if not eligible(row["content"]) or db.execute(
          "SELECT 1 FROM llm_response WHERE record_id=? AND error_code='optout'",(number,)).fetchone():
        return f"#{number} 已略過 AI 或沒有可分析的文字。"
      if not db.execute("SELECT 1 FROM llm_setting WHERE channel=? AND enabled=1",(key,)).fetchone():
        return f"#{route.name} 尚未啟用 AI。請在 #管理 輸入「啟用AI {route.name}」。"
      last = db.execute("""SELECT version,state,source_edited_utc,message_id FROM llm_response
        WHERE record_id=? ORDER BY version DESC LIMIT 1""", (number,)).fetchone()
      same = last and last["source_edited_utc"] == row["edited_utc"]
      if isinstance(retry, tuple):
        if not same or last["state"] != "ready" or last["version"] != retry[0]:
          return None
      elif same:
        if last["state"]=="ready":
          link = (f"https://discord.com/channels/{source.guild_id}/{source.channel_id}/{last['message_id']}"
                  if last["message_id"] else "")
          return f"#{number} 已分析，請到原回答選取標籤或按「重新生成」。{link}"
        if last["state"] in ("running","queued"):
          return f"#{number} 正在排隊或分析中，無需重複送出。"
        if not retry or last["state"] not in ("failed","cancelled","stale"):
          return None
      version = last["version"] + 1 if last else 1
      return db.execute("""INSERT INTO llm_response(record_id,version,source_edited_utc,
        model,state,error_code,finished_utc) VALUES(?,?,?,?,?,?,CASE WHEN ? THEN CURRENT_TIMESTAMP END)""",
        (number, version, row["edited_utc"], setting("LLM_MODEL", "chat-default"),
         "failed" if busy else "queued", "busy" if busy else None, busy)).lastrowid

  def _transition(self, source, job, state, *, result=None, error=None, message=None):
    with self.records._session(source, write=True) as (db, route):
      key = CHANNELS[route.name]
      row = db.execute("""SELECT r.id,r.content,r.edited_utc,r.source_state,a.source_edited_utc,
        s.enabled, a.version=(SELECT max(version) FROM llm_response WHERE record_id=r.id) AS latest
        FROM llm_response a JOIN record r ON r.id=a.record_id JOIN llm_setting s ON s.channel=?
        WHERE a.id=? AND a.state IN ('queued','running') AND r.channel_id=? AND r.author_id=?""",
        (key, job, str(source.channel_id), str(source.user_id))).fetchone()
      if not row:
        return None
      if not row["enabled"] or row["source_state"] == "pending" or not eligible(row["content"]):
        state = "cancelled"
      elif not row["latest"] or row["edited_utc"] != row["source_edited_utc"]:
        state = "stale"
      if state in ("cancelled", "stale"):
        result = None
        error = None
      elif state == "ready":
        error = "publishing"
      db.execute("""UPDATE llm_response SET state=?,answer=?,error_code=?,
        message_id=coalesce(?,message_id),finished_utc=CASE WHEN ?!='running' THEN CURRENT_TIMESTAMP END
        WHERE id=?""", (state, result.answer if result else None, error, message, state, job))
      if state == "ready":
        from .knowledge import rerank
        for rank, word in enumerate(rerank(db, row["id"], result.keywords), 1):
          db.execute("INSERT INTO tag(name) VALUES(?) ON CONFLICT(name) DO NOTHING", (word,))
          db.execute("""INSERT INTO llm_keyword(response_id,tag_id,rank)
            SELECT ?,id,? FROM tag WHERE name=?""", (job, rank, word))
      if state not in ("cancelled", "stale"):
        return key, row["content"]

  async def submit(self, source, number, notify, authorized, *, retry=False, quiet=False):
    if not authorized():
      return
    async with self.lock:
      if self.closed:
        return
      busy = len(self.tasks) >= self.capacity
      job = await asyncio.to_thread(self._reserve, source, number, retry, busy)
      if isinstance(job,int) and not busy:
        task = asyncio.create_task(self._run(source, number, job, notify, authorized))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return f"#{number} 已排入 AI 分析。"
    if isinstance(job,str):
      if retry and not quiet:
        await notify(job)
      return job
    if job:
      text = f"AI 佇列已滿，原文已保存。稍後輸入 AI {number}"
      await notify(text)
      return text
    elif retry:
      await notify("此版本已失效，請查看最新回答。")

  async def _run(self, source, number, job, notify, authorized):
    retry = f"輸入 AI {number}"
    try:
      prompt = await notify(f"#{number} AI 分析中。若服務中斷，{retry}")
      async with self.slots:
        if not prompt or not authorized():
          await asyncio.to_thread(self._transition, source, job, "cancelled")
          return
        work = await asyncio.to_thread(self._transition, source, job, "running", message=str(prompt.id))
        if not work:
          await notify(f"#{number} AI 分析已取消。", prompt)
          return
        result = None
        try:
          result = await analysis.analyze(*work)
          error = "format" if result.needs_retry else None
          text = result.answer
          if error:
            text += "\n關鍵字格式錯誤。"
        except llm.LLMError as exc:
          error, text = "llm", str(exc)
        except Exception as exc:
          error, text = "internal", "AI 分析失敗。"
          await asyncio.to_thread(self.health.error, "AI", type(exc).__name__)
        saved = await asyncio.to_thread(self._transition, source, job,
          "failed" if error else "ready", result=result, error=error)
      if not saved:
        text = "AI 分析已取消。"
      elif error:
        text += "\n" + retry
      await notify(f"#{number} {text}", prompt, job if saved and not error else None)
      if saved and not error:
        await asyncio.to_thread(self._delivery, source, job)
    except Exception as exc:
      await asyncio.to_thread(self._delivery, source, job, True)
      await asyncio.to_thread(self.health.error, "AI", type(exc).__name__)

  async def close(self):
    async with self.lock:
      self.closed = True
      pending = list(self.tasks)
      for task in pending:
        task.cancel()
      if pending:
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.to_thread(self.recover)
