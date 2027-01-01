"""先提交原文與清單，再逐檔下載。"""

import asyncio
from contextlib import closing, contextmanager
from datetime import UTC
import hashlib
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .routing import Purpose, Router, Source
from .storage import StorageError, open_database


class Records:
  def __init__(self, data_dir: Path, router: Router):
    self.root = data_dir
    self.router = router
    self.lock = asyncio.Lock()

  @contextmanager
  def _session(self, source, *, write=False):
    route = self.router.resolve(source)
    if route is None:
      raise StorageError("來源未授權。")
    with closing(open_database(self.root / "dcbot.sqlite3")) as db, db:
      db.row_factory = sqlite3.Row
      db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
      space = db.execute(
        "SELECT id FROM space WHERE id=1 AND owner_id=? AND guild_id=?",
        (str(source.user_id), str(source.guild_id)),
      ).fetchone()
      if not space:
        raise StorageError("私人空間歸屬不符。")
      yield db, route

  def _register(self, source, message_id, created, content, files):
    with self._session(source, write=True) as (db, route):
      if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION):
        raise StorageError("此頻道不收存記錄。")
      if db.execute("SELECT 1 FROM deleted_source WHERE message_id=?", (str(message_id),)).fetchone():
        return None, []
      result = db.execute("""
        INSERT INTO record(space_id, author_id, channel_id, message_id, created_utc,
                           kind, category, content)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(space_id, message_id) DO NOTHING
      """, (str(source.user_id), str(source.channel_id), str(message_id),
            created.astimezone(UTC).isoformat(), route.purpose.name, route.category, content))
      record = db.execute("""
        SELECT id FROM record WHERE space_id=1 AND message_id=? AND author_id=? AND channel_id=?
      """, (str(message_id), str(source.user_id), str(source.channel_id))).fetchone()
      if not record:
        raise StorageError("來源不一致。")
      number = record["id"]
      if result.rowcount:
        if route.name in ("學習","想法") and content.lstrip().lower().startswith("!noai"):
          from .ai_admin import mark_skip
          mark_skip(db,number)
        for position, file in enumerate(files, 1):
          db.execute("""
            INSERT INTO attachment(record_id, source_id, position, filename, media_type, size)
            VALUES (?, ?, ?, ?, ?, ?)
          """, (number, str(file.id), position, file.filename, file.content_type, file.size))
      pending = db.execute("""
        SELECT * FROM attachment WHERE record_id=? AND status!='saved' ORDER BY position
      """, (number,)).fetchall()
      return number, pending

  def _path(self, item):
    return self.root / "attachments" / str(item["id"])

  def _write(self, item, data):
    if len(data) != item["size"]:
      raise StorageError("附件大小不符。")
    path = self._path(item)
    path.parent.mkdir(exist_ok=True)
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
      with temp:
        temp.write(data)
      Path(temp.name).replace(path)
    finally:
      Path(temp.name).unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()

  def _finish(self, source, item, digest):
    with self._session(source, write=True) as (db, _):
      db.execute("UPDATE attachment SET status=?, sha256=? WHERE id=? AND record_id=?",
                 ("saved" if digest else "failed", digest, item["id"], item["record_id"]))

  async def save(self, source, message_id, created, content, files):
    async with self.lock:
      number, pending = await asyncio.to_thread(
        self._register, source, message_id, created, content, files,
      )
      by_id = {str(file.id): file for file in files}
      failures = []
      for item in pending:
        digest = None
        try:
          data = await by_id[item["source_id"]].read()
          digest = await asyncio.to_thread(self._write, item, data)
        except Exception:
          # 單一下載失敗不影響其他附件，不輸出可能包含私人網址的例外。
          failures.append(item["position"])
        await asyncio.to_thread(self._finish, source, item, digest)
      return number, failures

  def get(self, source: Source, number: int):
    with self._session(source) as (db, route):
      if route.purpose != Purpose.SEARCH:
        raise StorageError("請從查詢頻道查閱。")
      record = db.execute("""
        SELECT * FROM record WHERE id=? AND space_id=1 AND author_id=?
      """, (number, str(source.user_id))).fetchone()
      if not record:
        return None
      items = db.execute("SELECT * FROM attachment WHERE record_id=? ORDER BY position",
                         (number,)).fetchall()
      return dict(record), [dict(item) for item in items]

  def read_file(self, source, number, position):
    result = self.get(source, number)
    if not result or not 1 <= position <= len(result[1]):
      raise StorageError("找不到附件。")
    item = result[1][position - 1]
    if item["status"] != "saved":
      raise StorageError("附件尚未存妥。")
    data = self._path(item).read_bytes()
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
      raise StorageError("附件檢核失敗。")
    return data
