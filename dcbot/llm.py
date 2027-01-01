"""自建 LLM 服務。匯入時不讀取憑證、不連線。"""

import asyncio
from ipaddress import IPv4Address
import ssl
from urllib.parse import urlsplit

from .environment import llm_ca, llm_key, setting

DEFAULT_URL = "https://10.20.20.104:8443/v1"
TIMEOUT = 190
LANGUAGE = ("一律使用台灣繁體中文（zh-TW），遵循台灣慣用詞與標點，避免簡體字和中國大陸用語。"
            "例如使用「軟體、程式碼、網路、資料庫、執行緒、影片」，保留英文專有名詞和程式碼原文。")
SYSTEM = LANGUAGE + "請簡短回答。"


class LLMError(Exception):
  """可直接顯示的錯誤，不含伺服器回應本文與連線資訊。"""


def settings():
  url = setting("LLM_BASE_URL", DEFAULT_URL)
  key, source = llm_key(DEFAULT_URL)
  model = setting("LLM_MODEL", "chat-default")
  ca, ca_source = llm_ca(DEFAULT_URL)
  local = setting("LLM_LOCAL_ADDRESS")
  if local:
    try:
      address = IPv4Address(local)
      if address.is_unspecified or address.is_multicast or address.is_reserved:
        raise ValueError
    except ValueError:
      raise LLMError("LLM_LOCAL_ADDRESS 必須是本機網卡的 IPv4 位址。") from None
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
  if not key:
    raise LLMError(source + "。")
  try:
    context = ssl.create_default_context(cafile=str(ca))
  except (OSError, ValueError) as exc:
    reason = ("找不到檔案" if isinstance(exc, FileNotFoundError) else
              "無讀取權限" if isinstance(exc, PermissionError) else "憑證格式錯誤或無法讀取")
    raise LLMError(f"CA 憑證{reason}，請檢查 LLM_CA_FILE（{ca_source}）。") from None
  return url, key, model, context, local or None


def _sdk():
  # 首次 AI 請求才在背景執行緒載入，避免阻塞 Discord 啟動與心跳。
  import httpx2
  import openai
  return openai, httpx2


async def complete(question: str, *, system: str = SYSTEM, parts: int = 1, before_continue=None) -> str:
  """討論限定續答。只有服務回報長度截斷才追加請求。"""
  messages = [{"role":"system","content":system},{"role":"user","content":question}]
  chunks = []
  for index in range(parts):
    if index and before_continue:
      await before_continue()
    try:
      content,reason = await _part(messages)
    except LLMError as error:
      if not chunks:
        raise
      return "".join(chunks)+f"\n（續答失敗，已保留前段。{error}）"
    chunks.append(content)
    if reason!="length":
      break
    messages.extend([{"role":"assistant","content":content},
                     {"role":"user","content":"從剛才截斷處直接接續回答，請勿重述前文。"}])
  return "".join(chunks)


async def _part(messages):
  """供後續佇列使用。失敗時拋出 LLMError，避免把錯誤當成回答。"""
  if not messages[-1]['content'].strip():
    raise LLMError("請輸入問題。")
  url, key, model, context, local = await asyncio.to_thread(settings)
  openai, httpx2 = await asyncio.to_thread(_sdk)
  try:
    async with asyncio.timeout(TIMEOUT):
      async with openai.AsyncOpenAI(
        base_url=url, api_key=key, timeout=TIMEOUT, max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(
          transport=httpx2.AsyncHTTPTransport(verify=context, trust_env=False, local_address=local),
          trust_env=False, follow_redirects=False,
        ),
      ) as client:
        reply = await client.chat.completions.create(
          model=model,
          messages=messages,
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
    if local:
      raise LLMError("連不上 AI 服務，請檢查 LLM_LOCAL_ADDRESS、網卡及服務狀態。") from None
    raise LLMError("目前連不上 AI 服務。") from None
  except (openai.APIError, ValueError):
    raise LLMError("AI 服務回應格式錯誤。") from None
  try:
    content = reply.choices[0].message.content
  except (AttributeError, IndexError, TypeError, KeyError):
    raise LLMError("AI 服務回應格式錯誤。") from None
  if not isinstance(content, str) or not content.strip():
    raise LLMError("（沒有回答）")
  return content,getattr(reply.choices[0],'finish_reason',None)


async def ask(question: str) -> str:
  try:
    return await complete(question)
  except LLMError as error:
    return str(error)


async def probe():
  await complete("這是合成連線測試，請只回覆 OK。")
  return "地端 LLM 已回傳非空白回答。"
