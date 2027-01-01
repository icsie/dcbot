"""Linux 容器專用啟動、離線檢查與 Discord 心跳。"""
import asyncio
from contextlib import closing
from pathlib import Path
import signal
import shutil
import sqlite3
import sys
import tempfile
import time

from .config import load_settings, ConfigError
from .storage import initialize_database, open_database, StorageError

HEARTBEAT = Path("/tmp/dcbot-ready")


def healthy(path=HEARTBEAT):
  try:
    return 0 <= time.time()-path.stat().st_mtime < 100
  except OSError:
    return False


def smoke():
  from .discord_adapter import RecordClient
  from .insights import graph_fonts
  from .llm import _sdk
  _sdk()
  graph_fonts()
  with tempfile.TemporaryDirectory() as folder:
    initialize_database(Path(folder),1,2)
  print(f"{RecordClient.__name__}、LLM SDK、中文字型及隔離 SQLite 測試成功。")


def check_paths(settings,root):
  for directory,name in ((settings.data_dir,"data"),(settings.backup_dir,"backups")):
    if directory!=root/name:
      raise ConfigError(f"容器設定的 {name} 路徑應為 {root/name}")
    with tempfile.TemporaryFile(dir=directory):
      pass


def import_batch(settings,root,batch):
  """僅接受單一已驗證備份，最後才放入資料庫作為啟動條件。"""
  from .backup import copy_files,verify,BackupError
  check_paths(settings,root)
  if not batch or Path(batch).name!=batch or batch in (".",".."):
    raise ConfigError("請指定備份批次名稱。")
  source = settings.backup_dir/batch
  if source.is_symlink() or any(settings.data_dir.iterdir()):
    raise ConfigError("請用一般備份目錄，且 data 必須是空目錄。")
  try:
    manifest = verify(source,settings)
    with tempfile.TemporaryDirectory(dir=settings.data_dir) as folder:
      staging = Path(folder)
      for name in ("manifest.json","dcbot.sqlite3"):
        shutil.copyfile(source/name,staging/name)
      copy_files(source,staging,manifest)
      verify(staging,settings)
      (staging/"attachments").rename(settings.data_dir/"attachments")
      (staging/"dcbot.sqlite3").rename(settings.data_dir/"dcbot.sqlite3")
  except BackupError as error:
    raise ConfigError(str(error)) from None
  print("已核對並匯入備份。")


def preflight(settings,root):
  check_paths(settings,root)
  db_path = settings.data_dir/"dcbot.sqlite3"
  if not db_path.is_file() or db_path.stat().st_size==0:
    raise ConfigError("找不到既有資料庫，請核對掛載與還原結果。全新空間才可執行 --init-db。")
  with closing(open_database(db_path)) as db:
    if db.execute("PRAGMA user_version").fetchone()[0]!=10:
      raise ConfigError("請先在隔離目錄確認 SQLite v10 遷移。")
    owner = db.execute("SELECT owner_id,guild_id FROM space WHERE id=1").fetchone()
    if owner!=(str(settings.owner_id),str(settings.guild_id)):
      raise ConfigError("資料庫歸屬不符。")
  print("設定、目錄寫入、SQLite v10 及歸屬檢查成功。")


async def monitor(client,path=HEARTBEAT):
  while True:
    if client.is_ready() and client.scan.is_running():
      path.touch()
    else:
      path.unlink(missing_ok=True)
    await asyncio.sleep(30)


async def serve(settings):
  from .discord_adapter import connect
  loop = asyncio.get_running_loop()
  task = asyncio.current_task()
  HEARTBEAT.unlink(missing_ok=True)
  loop.add_signal_handler(signal.SIGTERM,task.cancel)
  try:
    await connect(settings,monitor=monitor)
  except asyncio.CancelledError:
    print("收到停止要求，Discord 連線已關閉。")
  finally:
    loop.remove_signal_handler(signal.SIGTERM)
    HEARTBEAT.unlink(missing_ok=True)


def main(args):
  if args==["--health"]:
    return 0 if healthy() else 1
  if args==["--smoke"]:
    smoke()
    return 0
  importing = len(args)==2 and args[0]=="--import-batch"
  if not importing and args not in ([],["--preflight"]):
    raise SystemExit("支援 --smoke、--preflight、--import-batch NAME 或 --health")
  try:
    settings = load_settings(Path("config.toml"))
    if importing:
      import_batch(settings,Path("/app"),args[1])
    preflight(settings,Path("/app"))
    if not args:
      asyncio.run(serve(settings))
  except (ConfigError,StorageError,OSError,sqlite3.Error) as error:
    raise SystemExit(str(error)) from None
  return 0


if __name__=="__main__":
  sys.exit(main(sys.argv[1:]))
