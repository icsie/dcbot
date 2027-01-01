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
      page,record = value
      if record is not None and page is not None:
        return await navigation.reply(interaction,"請選記錄編號或頁碼其中一項。")
      return await list_ui.show(client,source,interaction.channel,page or 1,interaction,record)
    if action == "help":
      return await navigation.navigate(interaction, source, "topic", value)
    if action == "search":
      # 關鍵字永遠只查詢，不執行分類、標籤等寫入指令。
      key = value.strip()
      if not key:
        return await navigation.reply(interaction, "請輸入關鍵字。")
      text = key if key.endswith("狀態") and not any(c.isspace() for c in key) else "搜尋 " + key
      return await list_ui.query(client,source,interaction.channel,text,interaction)
    if action in ("rules","status","today","week","month"):
      command = navigation.ADMIN[action]
      if action=="rules" and value:
        command += " " + value
      return await navigation.reply(interaction,await client.manage_records(client.admin_source,command))
    return await navigation.navigate(interaction, source, action, value)

  @tree.command(name="help", guild=guild, description="查看本頻道操作說明或查找指令")
  @app_commands.describe(topic="例如刪除、健身、提醒")
  async def help_command(interaction: discord.Interaction, topic: str = ""):
    await run(interaction, "help", topic)

  @tree.command(name="list", guild=guild, description="列出最近 10 筆並直接操作，管理頻道列出生活規則")
  @app_commands.describe(record="記錄編號，例如 33",page="翻頁時才填")
  async def list_command(interaction: discord.Interaction, record: app_commands.Range[int, 1] = None,
                         page: app_commands.Range[int, 1, 999999] = None):
    await run(interaction, "list", (page,record))

  @tree.command(name="status", guild=guild, description="查看系統狀態")
  async def system(interaction: discord.Interaction):
    await run(interaction, "status")

  @tree.command(name="rules", guild=guild, description="查看生活規則")
  @app_commands.describe(subject="選填，例如健身、汽車")
  async def rules(interaction: discord.Interaction, subject: str = ""):
    await run(interaction, "rules", subject)

  @tree.command(name="search", guild=guild, description="跨頻道搜尋記錄並修改、刪除，或查看追蹤狀態")
  @app_commands.describe(keyword="例如輪胎、健身狀態")
  async def search(interaction: discord.Interaction, keyword: str):
    await run(interaction, "search", keyword)

  @tree.command(name="report", guild=guild, description="預覽報表")
  @app_commands.describe(period="選擇報表期間")
  @app_commands.choices(period=[app_commands.Choice(name=label, value=key)
                                for key, label in (("today", "每日總覽"), ("week", "週報"), ("month", "月報"))])
  async def report(interaction: discord.Interaction, period: str = "today"):
    if period in ("today", "week", "month"):
      await run(interaction, period)

  return tree


def signature(command):
  # Discord 可能省略預設值，或附加 id、version 等伺服器欄位。
  def option(item):
    return (item["name"],item["type"],item.get("description",""),bool(item.get("required")),
            item.get("min_value"),item.get("max_value"),bool(item.get("autocomplete")),
            [(c["name"],c["value"]) for c in item.get("choices",[])])
  return (command["description"],bool(command.get("nsfw")),
          [option(item) for item in command.get("options",[])])


async def register(client):
  guild = discord.Object(id=client.admin_source.guild_id)
  stage = "讀取清單"
  changes = 0
  try:
    commands = await client.http.get_guild_commands(client.application_id,guild.id)
    remote = {c["name"]: c for c in commands if c["type"]==1}
    for command in client.tree.get_commands(guild=guild):
      body = command.to_dict(client.tree)
      current = remote.get(command.name)
      if current and signature(current)==signature(body):
        continue
      stage = "/" + command.name
      await client.http.upsert_guild_command(client.application_id,guild.id,body)
      changes += 1
    for legacy in commands:
      if (legacy["type"] != 1 or legacy["name"] != "delete" or
          legacy["description"] != "在管理頻道核對待刪除的記錄，須另外確認"):
        continue
      stage = "移除舊 /delete"
      await client.http.delete_guild_command(client.application_id,guild.id,int(legacy["id"]))
      changes += 1
    return changes
  except (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError) as error:
    await asyncio.to_thread(client.health.error,"斜線指令",f"{stage} {type(error).__name__}")
    print("斜線指令同步未完成，仍可使用文字 help。")
