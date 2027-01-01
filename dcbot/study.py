"""學習卡以台北當地日期排程，時間戳以秒保存。"""
from datetime import datetime, timedelta

from .knowledge import Invalid, response
from .routing import Purpose


def due(now, days):
  return int(datetime.combine(now.date()+timedelta(days=days), datetime.min.time(), now.tzinfo).timestamp())


VALID = """ FROM study_card c JOIN llm_response a ON c.response_id=a.id
  JOIN record r ON a.record_id=r.id WHERE r.source_state!='pending'
  AND a.source_edited_utc IS r.edited_utc AND a.state='ready' """


def cards(records, source, now, action, key=0, period=0, message=None):
  with records._session(source, write=True) as (db, route):
    if route.name == "學習" and action in ("create","practice","quiz"):
      row = response(db, source, key, message)
      if action == "practice":
        return "練習題｜請設計一個反例，並說明以下概念的適用條件。\n" + row["content"][:500]
      question = "請用自己的話解釋並舉例：" + row["content"][:500]
      existing = db.execute("SELECT id FROM study_card WHERE response_id=?", (key,)).fetchone()
      if not existing:
        key = db.execute("""INSERT INTO study_card(response_id,question,answer,next_due)
          VALUES(?,?,?,?)""", (key, question, row["answer"], due(now,0))).lastrowid
      else:
        key = existing[0]
      action = "question"
    elif route.purpose not in (Purpose.SEARCH, Purpose.REMINDER) and route.name != "學習":
      raise Invalid("請在學習、提醒或查詢頻道操作。")
    if action == "學習狀態":
      total, pending, good, weak = db.execute("""SELECT count(*),sum(c.next_due<=?),
        sum(c.streak>0),sum(EXISTS(SELECT 1 FROM study_review v WHERE v.card_id=c.id AND
        v.rating='forgot' AND v.due=(SELECT max(due) FROM study_review WHERE card_id=c.id
        AND rating IS NOT NULL)))""" + VALID, (now.timestamp(),)).fetchone()
      return f"學習卡 {total}｜今日待複習 {pending or 0}｜熟悉 {good or 0}｜弱項 {weak or 0}"
    sql = "SELECT c.*" + VALID
    args = ()
    if action in ("claim","開始複習"):
      sql += " AND c.next_due<=?"
      args = (now.timestamp(),)
      if action == "claim":
        sql += """ AND NOT EXISTS(SELECT 1 FROM study_review v WHERE v.card_id=c.id
          AND v.due=c.next_due)"""
      sql += " ORDER BY c.next_due,c.id"
    elif action == "隨機測驗":
      sql += " ORDER BY random()"
    elif action == "查看弱項":
      sql += """ AND (SELECT rating FROM study_review WHERE card_id=c.id AND rating IS NOT NULL
        ORDER BY due DESC LIMIT 1)='forgot' ORDER BY c.next_due"""
    else:
      sql += " AND c.id=?"
      args = (key,)
    card = db.execute(sql+" LIMIT 1", args).fetchone()
    if not card:
      return None if action=="claim" else "沒有符合條件的學習卡。"
    n, stamp = card["id"], card["next_due"]
    if period and period != stamp:
      raise Invalid("這一期已完成。")
    if action=="claim":
      db.execute("INSERT INTO study_review(card_id,due) VALUES(?,?)", (n,stamp))
    if action=="answer":
      return card["answer"], n, stamp, True
    if action in ("forgot","normal","familiar"):
      streak = card["streak"]+1 if action=="familiar" else 0
      days = [7,14,30,60][min(streak-1,3)] if streak else (1 if action=="forgot" else 3)
      # 提前測驗若新日期恰好等於舊期別，保留不同的秒數作為按鈕版本。
      target = due(now, days)
      while target==stamp or db.execute("SELECT 1 FROM study_review WHERE card_id=? AND due=?",
                                        (n,target)).fetchone():
        target += 1
      db.execute("""INSERT INTO study_review(card_id,due,rating,reviewed_at) VALUES(?,?,?,?)
        ON CONFLICT(card_id,due) DO UPDATE SET rating=excluded.rating,reviewed_at=excluded.reviewed_at""",
        (n,stamp,action,int(now.timestamp())))
      db.execute("UPDATE study_card SET next_due=?,streak=? WHERE id=?", (target,streak,n))
      return f"已評分，{days} 天後複習。"
    return f"學習卡 #{n}｜{card['question']}", n, stamp, False


def settle(records, source, n, stamp, message):
  with records._session(source, write=True) as (db, route):
    if route.purpose != Purpose.REMINDER:
      raise Invalid("提醒來源錯誤。")
    if message:
      db.execute("UPDATE study_review SET message_id=? WHERE card_id=? AND due=?",
                 (str(message),n,stamp))
    else:
      db.execute("DELETE FROM study_review WHERE card_id=? AND due=? AND rating IS NULL", (n,stamp))
