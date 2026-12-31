"""T26 / K02 使用實際 SDK 和模擬傳輸，禁止對外連線。"""

import asyncio
import json
import os
import ssl
import unittest
from unittest.mock import patch

import httpx2

from dcbot import llm
from dcbot.analysis import Analysis, analyze, parse_analysis


class LLMTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
    self.enterContext(patch.dict(os.environ, {
      "LLM_API_KEY": "fake-test-only", "LLM_MODEL": "synthetic",
      "LLM_BASE_URL": "https://local.invalid/v1", "LLM_CA_FILE": "fake-ca.crt",
    }, clear=True))
    self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    self.ca = self.enterContext(patch.object(llm.ssl, "create_default_context", return_value=self.context))
    self.requests = []
    self.result = {"choices": [{"message": {"role": "assistant", "content": "測試回答"}}]}
    self.code = 200
    self.failure = None

    async def handle(request):
      self.requests.append(request)
      if self.failure:
        raise self.failure
      return httpx2.Response(self.code, json=self.result)

    def transport(**options):
      self.assertIs(options["verify"], self.context)
      self.assertFalse(options["trust_env"])
      self.assertFalse(options["follow_redirects"])
      return httpx2.AsyncClient(transport=httpx2.MockTransport(handle), **options)
    self.enterContext(patch.object(llm, "DefaultAsyncHttpxClient", side_effect=transport))

  async def test_K04_channels(self):
    for channel, focus in (("ideas", ("可行性", "盲點", "下一步")),
                           ("study", ("原理", "差異", "常見誤解", "練習"))):
      self.result["choices"][0]["message"]["content"] = json.dumps(
        {"answer": focus[0], "keywords": ["Python"]})
      result = await analyze(channel, "Python 協程")
      self.assertEqual(result, Analysis(focus[0], ("Python",)))
      system, user = json.loads(self.requests[-1].content)["messages"]
      self.assertEqual(user, {"role": "user", "content": "Python 協程"})
      for term in (*focus, "繁體中文", "answer", "keywords"):
        self.assertIn(term, system["content"])
    self.assertEqual(len(self.requests), 2)

  async def test_K04_no_request(self):
    for channel, text in (("ideas", " "), ("life", "合成文字")):
      with self.assertRaises(llm.LLMError):
        await analyze(channel, text)
    self.assertFalse(self.requests)

  def test_K04_ranking(self):
    words = [" ", "x"*33, " Raspberry  Pi ", "raspberry pi", "C++", "C#"]
    words += [str(i) for i in range(12)]
    raw = json.dumps({"answer": " OK ", "keywords": words})
    self.assertEqual(parse_analysis("```json\n" + raw + "\n```"),
                     Analysis("OK", ("Raspberry Pi", "C++", "C#", *map(str, range(7)))))
    self.assertEqual(parse_analysis('{"answer":"OK","keywords":[]}'), Analysis("OK"))

  def test_K04_retry(self):
    for raw in ("保留", '{"answer":"保留"}', '{"answer":"保留","keywords":[1,"x"]}',
                '{"answer":"保留","keywords":"x"}', '{"answer":"保留","keywords":null}'):
      self.assertEqual(parse_analysis(raw), Analysis("保留", needs_retry=True))

  def test_K04_invalid(self):
    for raw in ("", "null", "{bad", "[]", '{"answer":null}', '{"answer":" "}',
                '{"error":"private","answer":"error","keywords":["x"]}'):
      with self.assertRaises(llm.LLMError) as error:
        parse_analysis(raw)
      self.assertNotIn("private", str(error.exception))

  async def test_K02_success_and_probe(self):
    self.assertEqual(await llm.ask("合成問題"), "測試回答")
    request = self.requests[0]
    self.assertEqual(str(request.url), "https://local.invalid/v1/chat/completions")
    payload = json.loads(request.content)
    self.assertEqual(payload["model"], "synthetic")
    self.assertEqual(payload["messages"][-1]["content"], "合成問題")
    self.assertIn("繁體中文", payload["messages"][0]["content"])
    self.assertIn("非空白", await llm.probe())
    self.assertNotIn("合成問題", self.requests[1].content.decode())

  async def test_K02_configuration(self):
    with patch.dict(os.environ, LLM_API_KEY=""):
      self.assertIn("LLM_API_KEY", await llm.ask("test"))
    for url in ("", "http://example.invalid", "https://key@local.invalid", "https://host:99999"):
      with patch.dict(os.environ, LLM_BASE_URL=url):
        self.assertIn("LLM_BASE_URL", await llm.ask("test"))
    self.ca.side_effect = FileNotFoundError
    self.assertIn("LLM_CA_FILE", await llm.ask("test"))
    self.assertFalse(self.requests)

  async def test_K02_error_redaction(self):
    self.result = {"error": {"message": "private-text"}}
    for self.code, hint in ((413, "太長"), (429, "太多人"), (500, "錯誤"), (401, "LLM_API_KEY")):
      answer = await llm.ask("test")
      self.assertIn(hint, answer)
      self.assertNotIn("private-text", answer)
    self.assertEqual(len(self.requests), 4)

  async def test_K02_timeout_offline_cancel(self):
    self.failure = httpx2.ReadTimeout("timeout")
    self.assertIn("逾時", await llm.ask("test"))
    self.failure = httpx2.ConnectError("offline")
    self.assertIn("連不上", await llm.ask("test"))
    self.failure = asyncio.CancelledError()
    with self.assertRaises(asyncio.CancelledError):
      await llm.ask("test")

  async def test_K02_invalid_reply(self):
    for self.result in ({"choices": []}, {"choices": [{"message": {"content": ""}}]}):
      with self.assertRaises(llm.LLMError):
        await llm.complete("test")
