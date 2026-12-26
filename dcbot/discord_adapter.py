"""Discord 事件入口。此階段僅在本機顯示連線與收訊狀態。"""

import aiohttp
import discord

from .config import Settings
from .routing import Router, Source


class RecordClient(discord.Client):
  def __init__(self, settings: Settings):
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.message_content = True
    super().__init__(intents=intents, max_messages=None)
    self.router = Router(settings.owner_id, settings.guild_id, settings.channels)

  async def on_ready(self):
    print("Discord 已連線，等待指定頻道的訊息。")

  async def on_message(self, message: discord.Message):
    source = Source(
      user_id=message.author.id,
      guild_id=message.guild.id if message.guild else None,
      channel_id=message.channel.id,
      is_bot=message.author.bot,
      is_webhook=message.webhook_id is not None,
    )
    route = self.router.resolve(source)
    if route is None:
      return
    print(f"已收到本人訊息：#{route.name} → {route.purpose.value}")

  async def on_error(self, event_method, *args, **kwargs):
    print("Discord 事件處理失敗，請檢查本機設定與連線。")


async def connect(settings: Settings):
  try:
    async with RecordClient(settings) as client:
      await client.start(settings.token)
  except discord.LoginFailure:
    raise SystemExit("Discord 登入失敗，請檢查 DISCORD_TOKEN。") from None
  except discord.PrivilegedIntentsRequired:
    raise SystemExit("請在 Discord Bot 設定中啟用 Message Content Intent。") from None
  except (discord.DiscordException, aiohttp.ClientError, OSError):
    raise SystemExit("Discord 連線失敗，請檢查網路與 Bot 設定。") from None
