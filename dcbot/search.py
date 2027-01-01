"""私人空間內的字面搜尋、分類與關聯提示。"""

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from .tracking import tracking_query
from .routing import Purpose, ROUTES
from .storage import StorageError
from . import knowledge, recent


@dataclass(frozen=True)
class Results:
  keyword: str
  index: int
  total: int
  rows: list
  info: str = ''


CATEGORIES = {route.category for route in ROUTES.values() if route.category}
PAGE_SIZE = 5


def candidates(text):
  words = re.findall(r"[a-zA-Z][a-zA-Z0-9+#.-]*|[\u3400-\u9fff]+", text)
  return list(dict.fromkeys(w for w in words if 2 <= len(w) <= 16))


def terms(row):
  result = {tag.casefold() for tag in row["tags"]}
  for word in candidates(row["content"]):
    if "\u3400" <= word[0] <= "\u9fff":
      result.update(word[i:i+2] for i in range(len(word)-1))
    else:
      result.add(word.casefold())
  return result - {"今天", "明天", "昨天", "這個", "一個", "我們", "已經"}


def related(rows, current):
  keys = terms(current)
  return [r for r in rows if r["id"] != current["id"] and keys & terms(r)]


def suggestions(rows, current):
  known = sorted({t for r in rows for t in r["tags"]})
  used = [t for t in known if t.casefold() in current["content"].casefold()]
  pairs = {}
  for row in rows:
    if set(used).intersection(row["tags"]):
      for tag in row["tags"]:
        pairs[tag] = pairs.get(tag, 0) + 1
  common = sorted((t for t in pairs if pairs[t] >= 2), key=pairs.get, reverse=True)
  return list(dict.fromkeys(used + candidates(current["content"]) + common))[:5]


def page(rows, index):
  if not rows:
    return "找到 0 筆記錄。"
  pages = (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE
  if not 1 <= index <= pages:
    return f"請選擇第 1 至 {pages} 頁。"
  lines = [f"共 {len(rows)} 筆，第 {index}/{pages} 頁"]
  for row in rows[(index-1)*PAGE_SIZE:index*PAGE_SIZE]:
    snippet = (row["content"] or row["files"]).replace("\n", " ")[:80]
    lines.append(f"#{row['id']} {row['created_utc'][:10]} UTC <#{row['channel_id']}> {snippet}")
  return "\n".join(lines)


class Search:
  def __init__(self, records, clock=None):
    self.records = records
    self.clock = clock or (lambda: datetime.now(ZoneInfo("Asia/Taipei")))

  def _rows(self, db, source):
    rows = db.execute("""
      SELECT r.*, (SELECT group_concat(filename, char(10)) FROM attachment
                    WHERE record_id=r.id) AS files
      FROM record r WHERE space_id=1 AND author_id=?
      ORDER BY created_utc DESC, id DESC
    """, (str(source.user_id),))
    result = {r["id"]: dict(r, tags=[], files=r["files"] or "") for r in rows}
    for item in db.execute("""
      SELECT record_id, tag FROM record_tag JOIN record ON record.id=record_id
      WHERE space_id=1 AND author_id=? ORDER BY tag
    """, (str(source.user_id),)):
      result[item["record_id"]]["tags"].append(item["tag"])
    return result

  def hint(self, source, number):
    with self.records._session(source, write=True) as (db, route):
      if route.purpose not in (Purpose.RECORD, Purpose.DISCUSSION):
        raise StorageError("來源未授權。")
      changed = db.execute("""
        UPDATE record SET notified=1 WHERE id=? AND space_id=1 AND author_id=?
        AND channel_id=? AND notified=0
      """, (number, str(source.user_id), str(source.channel_id)))
      if not changed.rowcount:
        return None
      data = self._rows(db, source)
      row = data[number]
      tags = "、".join(suggestions(data.values(), row)) or "無"
      count = len(related(data.values(), row))
      return (f"#{number} {row['category'] or '未分類'}｜建議標籤：{tags}｜相關 {count} 筆。"
              f"在查詢頻道輸入「相關 {number}」或「標籤 {number} 詞一 詞二」。")

  def query(self, source, text, event=None, *, interactive=False, page_number=None, filters=None):
    editing = text.lstrip().startswith(("標籤", "分類"))
    with self.records._session(source, write=editing) as (db, route):
      if route.purpose != Purpose.SEARCH:
        raise StorageError("請從查詢頻道操作。")
      text = text.strip()
      if not text:
        return "請輸入關鍵字。"
      answer = knowledge.stats(db, text, self.clock(), self.records.router)
      if interactive and answer and text.startswith("標籤 "):
        tag = " ".join(text[3:].split()).casefold()
        found = [r for r in self._rows(db,source).values() if tag in (t.casefold() for t in r["tags"])]
        if found:
          return self.results(db,source,found,text,page_number or 1,filters,answer)
      if answer is not None:
        return answer
      if not text.startswith(("搜尋 ", "標籤 ", "分類 ", "相關 ", "原文 ")):
        answer = tracking_query(db, text, self.clock())
        if answer is not None:
          return answer
      data = self._rows(db, source)
      action = re.fullmatch(r"(原文|相關|標籤|分類)\s+([0-9]{1,19})(?:\s+(.+))?", text)
      if action:
        command, number, arg = action.groups()
        row = data.get(int(number))
        if not row:
          return "找不到記錄。"
        if command == "相關":
          index = int(arg) if arg and arg.isdecimal() and len(arg) < 10 else 1
          found = related(data.values(),row)
          if interactive:
            return self.results(db,source,found,text,page_number or index,filters)
          return page(found,index)
        if command == "原文":
          tags = "、".join(row["tags"]) or "無"
          return (f"#{number} <#{row['channel_id']}> {row['created_utc']} "
                  f"{row['category'] or '未分類'}｜標籤：{tags}\n"
                  f"{row['content']}\n{row['files']}")
        if command == "分類":
          if arg not in CATEGORIES:
            return "請選擇工作、生活、學習、想法或收藏。"
          db.execute("UPDATE record SET category=? WHERE id=? AND space_id=1 AND author_id=?",
                     (arg, row["id"], str(source.user_id)))
          return f"#{number} 分類已更新為{arg}。"
        tags = (arg or "").split()
        if not 1 <= len(tags) <= 10 or any(len(t) > 32 for t in tags):
          return "請用空格分隔 1 到 10 個標籤，每個最多 32 字。"
        if row["source_state"] == "pending":
          return "待確認刪除，暫停修改。"
        try:
          knowledge.change_tags(db, row["id"], tags, "replace", event, self.clock())
        except knowledge.Invalid as error:
          return str(error)
        return f"#{number} 標籤已更新，相關 {len(related(data.values(), dict(row, tags=tags)))} 筆。"
      match = re.fullmatch(r"第([0-9]{1,9})頁\s+(.+)", text)
      index, key = (int(match[1]), match[2]) if match else (1, text.removeprefix("搜尋 "))
      found = [r for r in data.values() if any(
        key.casefold() in value.casefold() for value in
        [r["content"], r["files"], r["category"] or "", *r["tags"]]
      )]
      if not interactive:
        return page(found, index)
      return self.results(db,source,found,key,page_number or index,filters)

  def results(self,db,source,found,key,index,filters,info=""):
    if filters:
      channel,start,end,tag = filters
      def matches(r):
        day = datetime.fromisoformat(r["created_utc"]).astimezone(self.clock().tzinfo).date()
        return ((not channel or str(channel)==r["channel_id"]) and
                (not start or day>=start) and (not end or day<=end) and
                (not tag or tag.casefold() in (v.casefold() for v in r["tags"])))
      found = [r for r in found if matches(r)]
    if not found:
      return "找到 0 筆記錄。"
    found = [r for r in found if r["source_state"] != "pending"]
    if not found:
      return "符合的記錄都在待確認清單，請到 #管理 輸入「待確認」。"
    size = recent.PAGE_SIZE
    pages = (len(found)+size-1)//size
    if not 1 <= index <= pages:
      return f"請選擇第 1 至 {pages} 頁。"
    offset = (index-1)*size
    rows = [recent.record_item(db, dict(r,filename=r["files"]), source, self.records)
            for r in found[offset:offset+size+1]]
    return Results(key,index,len(found),rows,info)
