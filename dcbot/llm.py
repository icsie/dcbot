import os
import ssl

import openai
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

client = AsyncOpenAI(
    base_url="https://10.20.20.104:8443/v1",
    api_key=os.environ["LLM_API_KEY"],
    timeout=190,  # 最多排隊 60 秒，加上生成 120 秒
    http_client=DefaultAsyncHttpxClient(
        verify=ssl.create_default_context(cafile="llmapi-ca.crt")
    ),
)


async def ask(question: str) -> str:
    try:
        reply = await client.chat.completions.create(
            model="chat-default",
            messages=[
                {"role": "system", "content": "你是 Discord 助理，請用繁體中文簡短回答。"},
                {"role": "user", "content": question},
            ],
        )
    except openai.RateLimitError:
        return "現在太多人使用，請稍後再試。"
    except openai.APIStatusError as error:
        print("LLM error:", error.status_code, error.message)
        return "問題太長了，請縮短。" if error.status_code == 413 else "AI 服務發生錯誤。"
    except openai.APIConnectionError as error:
        print("LLM connection error:", repr(error.__cause__))
        return "目前連不上 AI 服務。"
    return reply.choices[0].message.content or "（沒有回答）"