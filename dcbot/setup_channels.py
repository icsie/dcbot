"""互動式建立私人頻道。只在明確確認後寫入 Discord。"""

import asyncio
import getpass
import os
from pathlib import Path
import sys

import aiohttp
import discord

from .config import ConfigError, read_id


NAMES = {
  "inbox": "inbox", "work": "工作", "life": "生活", "study": "學習",
  "ideas": "想法", "favorites": "收藏", "todos": "待辦", "reminders": "提醒",
  "search": "查詢", "ai": "ai討論", "admin": "管理",
}


def ask_id(label):
  value = input(f"請貼上{label} ID：").strip()
  if not value.isascii() or not value.isdecimal() or len(value) > 20:
    raise ConfigError("ID 只能輸入數字。")
  return read_id({label: int(value)}, label)


def find_private(channels, name, kind, expected):
  matches = [c for c in channels if c.name == name]
  if not matches:
    return None
  if len(matches) != 1 or matches[0].type != kind:
    raise ConfigError(f"「{name}」名稱重複或類型不同，請先檢查。")
  channel = matches[0]
  visibility = {target.id: rule.view_channel for target, rule in channel.overwrites.items()}
  if visibility != expected:
    raise ConfigError(f"「{name}」的可見權限不符，已停止，請手動檢查。")
  return channel


async def provision(guild, owner, bot, path):
  if path.exists():
    raise ConfigError("config.toml 已存在，請先檢查並另行備份，避免覆寫。")
  if owner.bot:
    raise ConfigError("請使用本人的使用者 ID，不能使用 Bot ID。")
  rules = {
    guild.default_role: discord.PermissionOverwrite(view_channel=False),
    owner: discord.PermissionOverwrite(view_channel=True),
    bot: discord.PermissionOverwrite(view_channel=True),
  }
  expected = {target.id: rule.view_channel for target, rule in rules.items()}
  channels = await guild.fetch_channels()
  category = find_private(
    [c for c in channels if c.type == discord.ChannelType.category],
    "dcbot", discord.ChannelType.category, expected,
  )
  children = [c for c in channels if category and c.category_id == category.id]
  existing = {}
  print(f"伺服器 {guild.name} ({guild.id})，本人 {owner} ({owner.id})，Bot {bot}")
  print("分類 dcbot：" + ("沿用" if category else "新增"))
  for key, name in NAMES.items():
    channel = find_private(children, name, discord.ChannelType.text, expected)
    if channel:
      existing[key] = channel.id
    print(f"#{name}：" + ("沿用" if channel else "新增"))
  print("請確認伺服器及本人身分。伺服器擁有者與管理員仍可查看。")
  if input("再次輸入伺服器 ID 才會執行，直接按 Enter 取消：").strip() != str(guild.id):
    print("已取消，未寫入任何變更。")
    return
  if category is None:
    category = await guild.create_category("dcbot", overwrites=rules)
  for key, name in NAMES.items():
    if key not in existing:
      channel = await guild.create_text_channel(name, category=category, overwrites=rules)
      existing[key] = channel.id
      print(f"已建立 #{name}")
  with path.open("x", encoding="utf-8") as file:
    file.write(f'owner_id = {owner.id}\nguild_id = {guild.id}\n')
    file.write('timezone = "Asia/Taipei"\nreminder_time = 08:00:00\nbackup_time = 03:00:00\n')
    file.write('data_dir = "data"\nbackup_dir = "backups"\n\n[channels]\n')
    for key in NAMES:
      file.write(f"{key} = {existing[key]}\n")
  print("已建立 config.toml，未保存 Token。")


async def choose_guild(client):
  print(f"已登入 Bot：{client.user} ({client.user.id})")
  guilds = {g.id: g.name async for g in client.fetch_guilds(limit=None, with_counts=False)}
  if not guilds:
    raise ConfigError("這個 Bot 尚未加入任何伺服器。請先使用 Guild Install 加入私人伺服器。")
  print("此 Bot 已加入的伺服器：")
  for guild_id, name in guilds.items():
    print(f"{name!r} ({guild_id})")
  selected = ask_id("清單中的伺服器")
  if selected not in guilds:
    raise ConfigError("輸入的 ID 不在清單中。請確認目標伺服器已安裝此 Bot。")
  return selected


async def resolve_members(client, guild_id, owner_id):
  try:
    guild = await client.fetch_guild(guild_id)
  except (discord.NotFound, discord.Forbidden) as error:
    raise ConfigError(
      f"無法存取伺服器（Discord {error.code}）。請從伺服器圖示複製 ID，"
      "並確認上方 Bot 已透過 Guild Install 加入該伺服器。"
    ) from None
  print(f"已找到伺服器：{guild.name} ({guild.id})")
  try:
    owner = await guild.fetch_member(owner_id)
  except discord.NotFound as error:
    raise ConfigError(
      f"此伺服器找不到指定使用者（Discord {error.code}）。"
      "請從該伺服器成員列表複製自己的使用者 ID。"
    ) from None
  try:
    bot = await guild.fetch_member(client.user.id)
  except discord.NotFound as error:
    raise ConfigError(
      f"此伺服器找不到已登入的 Bot（Discord {error.code}），請確認 Bot 安裝狀態。"
    ) from None
  return guild, owner, bot


async def setup():
  token = os.getenv("DISCORD_TOKEN", "").strip()
  if not token:
    if not sys.stdin.isatty():
      raise ConfigError("請使用互動式終端機或設定 DISCORD_TOKEN。")
    token = getpass.getpass("Bot Token（隱藏輸入）：").strip()
  if not token:
    raise ConfigError("Token 不可空白。")
  async with discord.Client(intents=discord.Intents.none()) as client:
    await client.login(token)
    guild_id = await choose_guild(client)
    owner_id = ask_id("本人使用者")
    guild, owner, bot = await resolve_members(client, guild_id, owner_id)
    await provision(guild, owner, bot, Path("config.toml"))


if __name__ == "__main__":
  try:
    asyncio.run(setup())
  except ConfigError as error:
    raise SystemExit(str(error)) from None
  except discord.LoginFailure:
    raise SystemExit("登入失敗，請確認使用 Bot Token。") from None
  except discord.Forbidden:
    raise SystemExit("權限不足，請確認 Bot 已加入且可查看、管理頻道。") from None
  except discord.NotFound as error:
    raise SystemExit(f"Discord 找不到指定資源（Discord {error.code}），請重新檢查頻道與分類。") from None
  except (discord.DiscordException, aiohttp.ClientError, OSError, KeyboardInterrupt, EOFError):
    raise SystemExit("初始化中斷，請檢查連線、頻道與本機檔案後重試。") from None
