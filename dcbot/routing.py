"""依來源決定訊息用途，不讀取原文、不依賴 Discord SDK。"""

from dataclasses import dataclass
from enum import Enum


class Purpose(Enum):
  RECORD = "一般記錄"
  TODO = "待辦管理"
  REMINDER = "提醒操作"
  SEARCH = "歷史查詢"
  DISCUSSION = "討論記錄（AI 未啟用）"
  ADMIN = "系統管理"


@dataclass(frozen=True)
class Route:
  name: str
  purpose: Purpose
  category: str | None = None


ROUTES = {
  "inbox": Route("inbox", Purpose.RECORD),
  "work": Route("工作", Purpose.RECORD, "工作"),
  "life": Route("生活", Purpose.RECORD, "生活"),
  "study": Route("學習", Purpose.RECORD, "學習"),
  "ideas": Route("想法", Purpose.RECORD, "想法"),
  "favorites": Route("收藏", Purpose.RECORD, "收藏"),
  "todos": Route("待辦", Purpose.TODO),
  "reminders": Route("提醒", Purpose.REMINDER),
  "search": Route("查詢", Purpose.SEARCH),
  "ai": Route("ai討論", Purpose.DISCUSSION),
  "admin": Route("管理", Purpose.ADMIN),
}


@dataclass(frozen=True)
class Source:
  user_id: int
  guild_id: int | None
  channel_id: int
  is_bot: bool
  is_webhook: bool


class Router:
  def __init__(self, owner_id: int, guild_id: int, channels: dict[str, int]):
    self.owner_id = owner_id
    self.guild_id = guild_id
    self.by_id = {channel_id: ROUTES[key] for key, channel_id in channels.items()}

  def resolve(self, source: Source) -> Route | None:
    if source.is_bot or source.is_webhook:
      return None
    if source.user_id != self.owner_id or source.guild_id != self.guild_id:
      return None
    return self.by_id.get(source.channel_id)
