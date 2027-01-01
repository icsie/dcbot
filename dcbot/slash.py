"""只在設定的伺服器註冊指令，沿用原有服務與私人頻道限制。"""

import asyncio
import aiohttp
import discord
from discord import app_commands

from . import navigation, list_ui


def create_tree(client):
  guild = discord.Object(id=client.admin_source.guild_id)
  tree = app_commands.CommandTree(client, fallback_to_global=False)

  async def run(interaction, action, value=None):
    source = client.interaction_source(interaction)
    if not source:
      return await navigation.reply(interaction, "無法操作此頻道。")
    if action == "list":
      return await list_ui.show(client,source,interaction.channel,value,interaction)
    if action == "help":
      return await navigation.navigate(interaction, source, "topic", value)
    if action == "search":
      if source != client.search_source:
        return await navigation.reply(interaction, "請在私人 #查詢 使用 /search。")
      # 關鍵字永遠只查詢，不執行分類、標籤等寫入指令。
      key = value.strip()
      if not key:
        return await navigation.reply(interaction, "請輸入關鍵字。")
      text = key if key.endswith("狀態") and not any(c.isspace() for c in key) else "搜尋 " + key
      answer = await asyncio.to_thread(client.search.query, source, text)
      return await navigation.reply(interaction, answer)
    if action == "rules" and value:
      if source != client.admin_source:
        return await navigation.reply(interaction, "請在私人 #管理 使用 /rules。")
      answer = await client.manage_records(source, "查看規則 " + value)
      return await navigation.reply(interaction, answer)
    return await navigation.navigate(interaction, source, action, value)

  @tree.command(name="help", guild=guild, description="查看本頻道操作說明或查找指令")
  @app_commands.describe(topic="例如刪除、健身、提醒")
  async def help_command(interaction: discord.Interaction, topic: str = ""):
    await run(interaction, "help", topic)

  @tree.command(name="list", guild=guild, description="列出最近 10 筆及操作按鈕，管理頻道請用操作面板")
  @app_commands.describe(page="頁碼，預設為第 1 頁")
  async def list_command(interaction: discord.Interaction, page: app_commands.Range[int, 1, 999999] = 1):
    await run(interaction, "list", page)

  @tree.command(name="status", guild=guild, description="在管理頻道查看系統狀態")
  async def system(interaction: discord.Interaction):
    await run(interaction, "status")

  @tree.command(name="rules", guild=guild, description="在管理頻道查看生活規則")
  @app_commands.describe(subject="選填，例如健身、汽車")
  async def rules(interaction: discord.Interaction, subject: str = ""):
    await run(interaction, "rules", subject)

  @tree.command(name="search", guild=guild, description="在查詢頻道查找原文或追蹤狀態")
  @app_commands.describe(keyword="例如輪胎、健身狀態")
  async def search(interaction: discord.Interaction, keyword: str):
    await run(interaction, "search", keyword)

  @tree.command(name="delete", guild=guild, description="在管理頻道核對待刪除的記錄，須另外確認")
  @app_commands.describe(record="待確認的記錄編號，留空列出清單")
  async def delete(interaction: discord.Interaction, record: app_commands.Range[int, 1] = None):
    await run(interaction, "detail" if record else "pending", record)

  @tree.command(name="report", guild=guild, description="在管理頻道預覽報表")
  @app_commands.describe(period="選擇報表期間")
  @app_commands.choices(period=[app_commands.Choice(name=label, value=key)
                                for key, label in (("today", "每日總覽"), ("week", "週報"), ("month", "月報"))])
  async def report(interaction: discord.Interaction, period: str = "today"):
    if period in ("today", "week", "month"):
      await run(interaction, period)

  return tree


async def register(client):
  guild = discord.Object(id=client.admin_source.guild_id)
  for command in client.tree.get_commands(guild=guild):
    try:
      # 逐一登錄，避免批次同步移除其他已註冊的指令。
      await client.http.upsert_guild_command(client.application_id, guild.id, command.to_dict(client.tree))
    except (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError) as error:
      await asyncio.to_thread(client.health.error, "斜線指令", f"/{command.name} {type(error).__name__}")
      print("斜線指令註冊未完成，仍可使用文字 help。")
      break
