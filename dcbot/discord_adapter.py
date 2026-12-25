"""Discord 事件入口。此階段僅在本機顯示連線與收訊狀態。"""

import aiohttp
import discord

from .config import Settings


class RecordClient(discord.Client):
  def __init__(self, settings: Settings):
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.message_content = True
    super().__init__(intents=intents, max_messages=None)
    self.owner_id = settings.owner_id
    self.guild_id = settings.guild_id
    self.channel_ids = frozenset(settings.channels.values())

  async def on_ready(self):
    print("Discord 已連線，等待指定頻道的訊息。")

  async def on_message(self, message: discord.Message):
    if message.author.bot or message.webhook_id is not None:
      return
    if message.guild is None or message.guild.id != self.guild_id:
      return
    if message.author.id != self.owner_id or message.channel.id not in self.channel_ids:
      return
    print("已收到本人訊息，尚未儲存或回覆。")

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
