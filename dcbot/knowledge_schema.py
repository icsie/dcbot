"""SQLite v10。由 initialize_database 在既有交易內執行，不能用 executescript。"""

import sqlite3


TABLES = ("llm_setting", "llm_response", "tag", "llm_keyword", "tag_event",
          "record_relation", "discussion", "discussion_message", "study_card", "study_review")


def create_v10(db: sqlite3.Connection) -> None:
  db.execute("""CREATE TABLE llm_setting (
    channel TEXT PRIMARY KEY NOT NULL CHECK(channel IN ('ideas','study')),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1))
  )""")
  db.executemany("INSERT INTO llm_setting(channel) VALUES(?)", [("ideas",), ("study",)])
  db.execute("""CREATE TABLE llm_response (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK(version>0),
    source_edited_utc TEXT, model TEXT NOT NULL, answer TEXT,
    state TEXT NOT NULL DEFAULT 'queued'
      CHECK(state IN ('queued','running','ready','failed','stale','cancelled')),
    message_id TEXT UNIQUE, error_code TEXT,
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_utc TEXT,
    UNIQUE(record_id,version)
  )""")
  db.execute("CREATE INDEX llm_queue ON llm_response(state,id)")
  db.execute("""CREATE TABLE tag (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT COLLATE NOCASE NOT NULL UNIQUE,
    click_count INTEGER NOT NULL DEFAULT 0 CHECK(click_count>=0),
    usage_count INTEGER NOT NULL DEFAULT 0 CHECK(usage_count>=0),
    suggestion_count INTEGER NOT NULL DEFAULT 0 CHECK(suggestion_count>=0),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    first_used_at TEXT, last_used_at TEXT
  )""")
  # v9 的 NOCASE 主鍵保證同筆記錄不重複。保留原有文字及關聯，無從推算選取時間。
  db.execute("""INSERT INTO tag(name,usage_count)
    SELECT tag,count(*) FROM record_tag GROUP BY tag COLLATE NOCASE""")
  db.execute("""CREATE TRIGGER record_tag_added AFTER INSERT ON record_tag BEGIN
    INSERT INTO tag(name,usage_count) VALUES(NEW.tag,1)
    ON CONFLICT(name) DO UPDATE SET usage_count=usage_count+1;
  END""")
  db.execute("""CREATE TRIGGER record_tag_removed AFTER DELETE ON record_tag BEGIN
    UPDATE tag SET usage_count=usage_count-1 WHERE name=OLD.tag;
  END""")
  db.execute("""CREATE TRIGGER record_tag_changed AFTER UPDATE OF tag ON record_tag
    WHEN OLD.tag!=NEW.tag BEGIN
    UPDATE tag SET usage_count=usage_count-1 WHERE name=OLD.tag;
    INSERT INTO tag(name,usage_count) VALUES(NEW.tag,1)
    ON CONFLICT(name) DO UPDATE SET usage_count=usage_count+1;
  END""")
  db.execute("""CREATE TABLE llm_keyword (
    response_id INTEGER NOT NULL REFERENCES llm_response(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id),
    rank INTEGER NOT NULL CHECK(rank BETWEEN 1 AND 10),
    PRIMARY KEY(response_id,tag_id), UNIQUE(response_id,rank)
  )""")
  db.execute("""CREATE TRIGGER keyword_count AFTER INSERT ON llm_keyword BEGIN
    UPDATE tag SET suggestion_count=suggestion_count+1 WHERE id=NEW.tag_id;
  END""")
  db.execute("""CREATE TABLE tag_event (
    event_id TEXT NOT NULL, tag_id INTEGER NOT NULL REFERENCES tag(id),
    record_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action IN ('add','remove')),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(event_id,tag_id)
  )""")
  db.execute("CREATE INDEX tag_event_source ON tag_event(record_id)")
  db.execute("CREATE INDEX tag_event_period ON tag_event(created_utc,tag_id)")
  db.execute("""CREATE TRIGGER tag_selected AFTER INSERT ON tag_event
    WHEN NEW.action='add' BEGIN
    UPDATE tag SET click_count=click_count+1,
      first_used_at=coalesce(first_used_at,NEW.created_utc),last_used_at=NEW.created_utc
    WHERE id=NEW.tag_id;
  END""")
  db.execute("""CREATE TABLE record_relation (
    record_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
    related_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK(state IN ('linked','ignored')),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(record_id,related_id), CHECK(record_id<related_id)
  )""")
  db.execute("CREATE INDEX relation_reverse ON record_relation(related_id)")
  db.execute("""CREATE TABLE discussion (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    response_id INTEGER NOT NULL REFERENCES llm_response(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL UNIQUE, summary TEXT,
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, closed_utc TEXT
  )""")
  db.execute("""CREATE TABLE discussion_message (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    discussion_id INTEGER NOT NULL REFERENCES discussion(id) ON DELETE CASCADE,
    message_id TEXT UNIQUE, role TEXT NOT NULL CHECK(role IN ('user','assistant')),
    content TEXT NOT NULL, created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  )""")
  db.execute("CREATE INDEX discussion_history ON discussion_message(discussion_id,id)")
  db.execute("""CREATE TABLE study_card (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    response_id INTEGER NOT NULL REFERENCES llm_response(id) ON DELETE CASCADE,
    question TEXT NOT NULL, answer TEXT NOT NULL, next_due INTEGER NOT NULL,
    streak INTEGER NOT NULL DEFAULT 0 CHECK(streak>=0),
    created_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  )""")
  db.execute("CREATE INDEX card_schedule ON study_card(next_due)")
  db.execute("""CREATE TABLE study_review (
    card_id INTEGER NOT NULL REFERENCES study_card(id) ON DELETE CASCADE,
    due INTEGER NOT NULL, message_id TEXT UNIQUE,
    rating TEXT CHECK(rating IN ('forgot','normal','familiar')),
    reviewed_at INTEGER, PRIMARY KEY(card_id,due)
  )""")
  if db.execute("PRAGMA foreign_key_check").fetchone():
    raise sqlite3.IntegrityError("關聯檢查失敗")
  db.execute("PRAGMA user_version = 10")
