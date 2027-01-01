"""管理應用程式的啟動流程。"""


import argparse
import asyncio
import sqlite3
from time import perf_counter
from pathlib import Path

from .config import ConfigError, load_settings
from .storage import StorageError, initialize_database
from .backup import BackupError, restore
from .health import Health


def main() -> None:
  parser = argparse.ArgumentParser(description="Discord 個人記錄助理")
  modes = parser.add_mutually_exclusive_group()
  modes.add_argument("--check-llm", action="store_true", help="離線檢查地端 AI 設定與憑證")
  modes.add_argument("--test-llm", action="store_true", help="僅向地端 AI 傳送合成測試問題")
  modes.add_argument("--check-config", nargs="?", const=Path("config.toml"),
                     type=Path, metavar="FILE", help="離線檢查設定，預設讀取 config.toml")
  modes.add_argument("--connect", action="store_true", help="讀取 config.toml 並連線 Discord")
  modes.add_argument("--init-db", action="store_true", help="離線建立或檢查私人資料庫")
  modes.add_argument("--backup", action="store_true", help="離線建立完整備份")
  modes.add_argument("--restore-test", type=Path, metavar="BATCH", help="隔離還原指定備份批次")
  args = parser.parse_args()
  if args.check_llm or args.test_llm:
    from . import llm
    try:
      if args.check_llm:
        llm.settings()
        print("地端 LLM 設定格式與 CA 憑證載入成功，尚未連線。")
      else:
        print(asyncio.run(llm.probe()))
    except llm.LLMError as error:
      raise SystemExit(str(error)) from None
    return
  if args.backup or args.restore_test:
    try:
      settings = load_settings(Path("config.toml"), require_token=False)
      if args.backup:
        result = Health(settings).backup()
        if "備份失敗" in result:
          raise SystemExit(result)
        print(result)
      else:
        folder, counts = restore(settings, args.restore_test, Path("restore-tests"))
        print(f"隔離還原成功 {folder}\n{counts}")
    except (ConfigError, BackupError) as error:
      raise SystemExit(str(error)) from None
    except (OSError, sqlite3.Error) as error:
      raise SystemExit(f"操作失敗（{type(error).__name__}），請核對路徑、權限與空間。") from None
    return
  if args.connect or args.init_db or args.check_config is not None:
    try:
      settings = load_settings(args.check_config or Path("config.toml"), require_token=not args.init_db)
    except ConfigError as error:
      raise SystemExit(f"設定錯誤：{error}") from None
    if args.init_db or args.connect:
      try:
        initialize_database(settings.data_dir, settings.owner_id, settings.guild_id)
      except StorageError as error:
        raise SystemExit(f"資料庫錯誤：{error}") from None
      print("SQLite v10 私人空間已就緒。")
    if args.connect:
      started = perf_counter()
      from .discord_adapter import connect
      print(f"Discord 模組載入 {perf_counter()-started:.2f} 秒，正在登入。", flush=True)
      try:
        asyncio.run(connect(settings))
      except KeyboardInterrupt:
        print("已停止 Discord 連線。")
      return
    print("設定格式檢查通過，尚未連線 Discord。")
    return
  print("dcbot 離線啟動成功，尚未連線 Discord。")
