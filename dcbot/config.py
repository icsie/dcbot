"""讀取本機設定，不連線 Discord。"""

from dataclasses import dataclass, field
from datetime import time
from .environment import setting
from pathlib import Path
import tomllib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


from .routing import ROUTES


class ConfigError(ValueError):
  """可直接顯示給使用者的設定錯誤。"""


@dataclass(frozen=True)
class Settings:
  owner_id: int
  guild_id: int
  channels: dict[str, int]
  timezone: ZoneInfo
  reminder_time: time
  backup_time: time
  data_dir: Path
  backup_dir: Path
  token: str = field(repr=False)


def read_id(values: dict, key: str) -> int:
  value = values.get(key)
  if type(value) is not int or not 0 < value < 2**64:
    raise ConfigError(f"{key} 必須是正整數 ID。")
  return value


def load_settings(path: Path, *, require_token: bool = True) -> Settings:
  try:
    config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
  except FileNotFoundError:
    raise ConfigError(
      "找不到設定檔。若要自動建立頻道，請先執行 python -m dcbot.setup_channels，"
      "成功後會產生 config.toml。若要手動設定，請複製 config.example.toml 並替換所有 ID。"
    ) from None
  except (OSError, ValueError):
    raise ConfigError("無法讀取設定檔，請檢查權限、UTF-8 編碼與 TOML 格式。") from None

  if config.keys() - {
    "owner_id", "guild_id", "channels", "timezone", "reminder_time",
    "backup_time", "data_dir", "backup_dir",
  }:
    raise ConfigError("設定檔含未知欄位。Token 只能透過 DISCORD_TOKEN 提供。")
  owner = read_id(config, "owner_id")
  guild = read_id(config, "guild_id")
  channels = config.get("channels")
  if not isinstance(channels, dict) or channels.keys() != ROUTES.keys():
    raise ConfigError("請依範例設定 [channels] 的 11 個頻道。")
  ids = [read_id(channels, key) for key in channels]
  if len(set(ids)) != len(ids):
    raise ConfigError("頻道 ID 不可重複。")

  try:
    timezone = ZoneInfo(config.get("timezone", ""))
  except (TypeError, ValueError, ZoneInfoNotFoundError):
    raise ConfigError("timezone 無效，請檢查時區名稱與 tzdata。") from None
  for key in ("reminder_time", "backup_time"):
    if not isinstance(config.get(key), time):
      raise ConfigError(f"{key} 請使用不加引號的 HH:MM:SS。")

  def directory(key: str) -> Path:
    value = config.get(key)
    if not isinstance(value, str) or not value.strip():
      raise ConfigError(f"{key} 必須是非空白路徑。")
    try:
      return (path.parent / value).resolve()
    except (OSError, ValueError):
      raise ConfigError(f"{key} 路徑無效。") from None

  data = directory("data_dir")
  backup = directory("backup_dir")
  if data.is_relative_to(backup) or backup.is_relative_to(data):
    raise ConfigError("資料與備份目錄不可相同或互相包含。")
  token = setting("DISCORD_TOKEN") if require_token else ""
  if require_token and not token:
    raise ConfigError("請在專案根目錄 .env 或環境變數設定 DISCORD_TOKEN。")
  return Settings(owner, guild, channels, timezone, config["reminder_time"],
                  config["backup_time"], data, backup, token)
