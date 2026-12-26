"""管理應用程式的啟動流程。"""


import argparse
import asyncio
from pathlib import Path

from .config import ConfigError, load_settings
from .storage import StorageError, initialize_database


def main() -> None:
  parser = argparse.ArgumentParser(description="Discord 個人記錄助理")
  modes = parser.add_mutually_exclusive_group()
  modes.add_argument("--check-config", nargs="?", const=Path("config.toml"),
                     type=Path, metavar="FILE", help="離線檢查設定，預設讀取 config.toml")
  modes.add_argument("--connect", action="store_true", help="讀取 config.toml 並連線 Discord")
  modes.add_argument("--init-db", action="store_true", help="離線建立或檢查私人資料庫")
  args = parser.parse_args()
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
      print("SQLite v4 私人空間已就緒。")
    if args.connect:
      from .discord_adapter import connect

      try:
        asyncio.run(connect(settings))
      except KeyboardInterrupt:
        print("已停止 Discord 連線。")
      return
    print("設定格式檢查通過，尚未連線 Discord。")
    return
  print("dcbot 離線啟動成功，尚未連線 Discord。")
