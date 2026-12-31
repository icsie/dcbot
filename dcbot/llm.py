"""自建 LLM 服務。匯入時不讀取憑證、不連線。"""

import asyncio
import os
from pathlib import Path
import ssl
from urllib.parse import urlsplit

import openai
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

DEFAULT_URL = "https://10.20.20.104:8443/v1"
TIMEOUT = 190
ROOT = Path(__file__).resolve().parents[1]
SYSTEM = "你是 Discord 助理，請用繁體中文簡短回答。"


class LLMError(Exception):
  """可直接顯示的錯誤，不含伺服器回應本文與連線資訊。"""


def settings():
  url = os.getenv("LLM_BASE_URL", DEFAULT_URL).strip()
  key = os.getenv("LLM_API_KEY", "").strip()
  model = os.getenv("LLM_MODEL", "chat-default").strip()
  ca = ROOT / os.getenv("LLM_CA_FILE", "llmapi-ca.crt")
  try:
    parts = urlsplit(url)
    valid = (parts.scheme == "https" and parts.hostname and parts.username is None
             and not parts.query and not parts.fragment and parts.port != 0
             and not any(c.isspace() for c in url))
  except ValueError:
    valid = False
  if not valid:
    raise LLMError("LLM_BASE_URL 必須是有效的 HTTPS 服務位址。")
  if not model:
    raise LLMError("請設定 LLM_MODEL。")
  if not key or not key.isascii() or not key.isprintable():
    raise LLMError("請設定有效的 LLM_API_KEY。")
  try:
    context = ssl.create_default_context(cafile=str(ca))
  except (OSError, ValueError):
    raise LLMError("無法載入 CA 憑證，請檢查 LLM_CA_FILE 或專案根目錄的 llmapi-ca.crt。") from None
  return url, key, model, context


async def complete(question: str, *, system: str = SYSTEM) -> str:
  """供後續佇列使用。失敗時拋出 LLMError，避免把錯誤當成回答。"""
  if not question.strip():
    raise LLMError("請輸入問題。")
  url, key, model, context = await asyncio.to_thread(settings)
  try:
    async with asyncio.timeout(TIMEOUT):
      async with AsyncOpenAI(
        base_url=url, api_key=key, timeout=TIMEOUT, max_retries=0,
        http_client=DefaultAsyncHttpxClient(verify=context, trust_env=False, follow_redirects=False),
      ) as client:
        reply = await client.chat.completions.create(
          model=model,
          messages=[{"role": "system", "content": system}, {"role": "user", "content": question}],
        )
  except (TimeoutError, openai.APITimeoutError):
    raise LLMError("AI 服務回應逾時，請稍後再試。") from None
  except openai.RateLimitError:
    raise LLMError("現在太多人使用，請稍後再試。") from None
  except openai.APIStatusError as error:
    messages = {401: "請檢查 LLM_API_KEY。", 403: "請檢查 AI 服務存取權限。",
                413: "問題太長了，請縮短。"}
    raise LLMError(messages.get(error.status_code, "AI 服務發生錯誤。")) from None
  except openai.APIConnectionError:
    raise LLMError("目前連不上 AI 服務。") from None
  except (openai.APIError, ValueError):
    raise LLMError("AI 服務回應格式錯誤。") from None
  try:
    content = reply.choices[0].message.content
  except (AttributeError, IndexError, TypeError, KeyError):
    raise LLMError("AI 服務回應格式錯誤。") from None
  if not isinstance(content, str) or not content.strip():
    raise LLMError("（沒有回答）")
  return content


async def ask(question: str) -> str:
  try:
    return await complete(question)
  except LLMError as error:
    return str(error)


async def probe():
  await complete("這是合成連線測試，請只回覆 OK。")
  return "地端 LLM 已回傳非空白回答。"
