"""一致性快照、附件核對與隔離還原。所有入口都不發送 Discord 訊息。"""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from .knowledge_schema import TABLES as KNOWLEDGE_TABLES


class BackupError(Exception):
  pass


def digest(path):
  with path.open("rb") as stream:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def readonly(path):
  return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def inventory(path, settings):
  with closing(readonly(path)) as db:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
        "PRAGMA foreign_key_check").fetchone():
      raise BackupError("資料庫完整性檢查失敗")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 5 <= version <= 10:
      raise BackupError("資料庫版本不符，請先執行 --init-db")
    if db.execute("SELECT owner_id,guild_id FROM space WHERE id=1").fetchone() != (
        str(settings.owner_id), str(settings.guild_id)):
      raise BackupError("備份歸屬不符")
    files = []
    for key, record, size, checksum, status in db.execute(
        "SELECT id,record_id,size,sha256,status FROM attachment ORDER BY id"):
      if status != "saved" or not checksum:
        raise BackupError(f"記錄 #{record} 附件 #{key} 尚未存妥")
      files.append(dict(id=key, record=record, size=size, sha256=checksum))
    counts = {}
    tables = ("record", "record_tag", "todo", "occurrence", "delivery", "attachment")
    if version >= 6:
      tables += ("life_rule", "life_event")
    if version >= 7:
      tables += ("life_notice",)
    if version >= 8:
      tables += ("report_schedule", "report_delivery")
    if version >= 9:
      tables += ("channel_rule", "channel_item")
    if version >= 10:
      tables += KNOWLEDGE_TABLES
    for table in tables:
      counts[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
  return {"database": digest(path), "counts": counts, "files": files}


def attachment(root, item):
  path = root / "attachments" / str(item["id"])
  try:
    if (path.resolve() == root.resolve() / "attachments" / path.name
        and path.is_file() and path.stat().st_size == item["size"]
        and digest(path) == item["sha256"]):
      return path
  except OSError:
    pass
  raise BackupError(f"記錄 #{item['record']} 附件 #{item['id']} 缺失或檢查值不符")


def verify(root, settings):
  try:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
  except (OSError, ValueError):
    raise BackupError("缺少完整備份清單或清單格式錯誤") from None
  if manifest != inventory(root / "dcbot.sqlite3", settings):
    raise BackupError("資料庫與備份清單不符")
  for item in manifest["files"]:
    attachment(root, item)
  return manifest


def copy_files(source, target, manifest):
  folder = target / "attachments"
  folder.mkdir()
  for item in manifest["files"]:
    path = attachment(source, item)
    shutil.copyfile(path, folder / path.name)


def create_backup(settings, now):
  root = settings.backup_dir
  root.mkdir(parents=True, exist_ok=True)
  target = root / (now.strftime("%Y%m%d-%H%M%S-") + uuid4().hex)
  with TemporaryDirectory(dir=root, prefix=".building-") as temp:
    batch = Path(temp) / "batch"
    batch.mkdir()
    database = batch / "dcbot.sqlite3"
    with closing(readonly(settings.data_dir / database.name)) as source, closing(
        sqlite3.connect(database)) as snapshot:
      source.backup(snapshot)
    manifest = inventory(database, settings)
    copy_files(settings.data_dir, batch, manifest)
    (batch / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    verify(batch, settings)
    batch.rename(target)
  return target, len(manifest["files"])


def restore(settings, batch, parent):
  batch = batch.resolve()
  parent = parent.resolve()
  if any(parent.is_relative_to(root.resolve()) for root in
         (settings.data_dir, settings.backup_dir, batch)):
    raise BackupError("還原演練目錄不可位於正式資料或備份目錄內")
  manifest = verify(batch, settings)
  parent.mkdir(parents=True, exist_ok=True)
  destination = parent / uuid4().hex
  with TemporaryDirectory(dir=parent) as temp:
    stage = Path(temp) / "restore"
    stage.mkdir()
    for name in ("dcbot.sqlite3", "manifest.json"):
      shutil.copyfile(batch / name, stage / name)
    copy_files(batch, stage, manifest)
    verify(stage, settings)
    stage.rename(destination)
  return destination, manifest["counts"]
