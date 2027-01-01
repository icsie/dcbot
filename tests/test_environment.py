"""D03 / K02 共用設定，使用隔離的合成金鑰。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dcbot import environment, llm
from dcbot.config import load_settings


class EnvironmentTests(unittest.TestCase):
  def setUp(self):
    self.path = Path(self.enterContext(TemporaryDirectory())) / ".env"
    self.enterContext(patch.object(environment, "ENV_FILE", self.path))
    self.enterContext(patch.dict(os.environ, clear=True))
    self.addCleanup(environment.local_values.cache_clear)

  def test_D03_K02_file(self):
    self.path.write_text("DISCORD_TOKEN='test#token'\nLLM_API_KEY=test${KEY}\n"
                         "LLM_MODEL=demo\nLLM_BASE_URL=https://test.invalid/v1\n"
                         "LLM_CA_FILE=dcbot/test.crt\n", encoding="utf-8-sig")
    self.assertEqual(load_settings(environment.ROOT / "config.example.toml").token, "test#token")
    with patch.object(llm.ssl, "create_default_context") as mock:
      self.assertEqual(llm.settings()[:3], ("https://test.invalid/v1","test${KEY}","demo"))
      mock.assert_called_once_with(cafile=str(environment.ROOT / "dcbot/test.crt"))
    self.assertNotIn("LLM_API_KEY", os.environ)

  def test_D03_override(self):
    self.path.write_text("DISCORD_TOKEN=local\n",encoding="utf-8")
    os.environ["DISCORD_TOKEN"] = "override"
    self.assertEqual(environment.setting("DISCORD_TOKEN"),"override")
    os.environ["DISCORD_TOKEN"] = ""
    self.assertEqual(environment.setting("DISCORD_TOKEN"),"")

  def test_K02_missing_file(self):
    self.assertEqual(environment.setting("LLM_MODEL","chat-default"),"chat-default")
    with self.assertRaisesRegex(llm.LLMError, "LLM_API_KEY"):
      llm.settings()

  def test_K02_legacy_ca(self):
    root = self.path.parent
    legacy = root / "llmapi-ca.crt"
    self.path.write_text("LLM_CA_FILE=dcbot/llmapi-ca.crt\n", encoding="utf-8")
    with patch.object(environment, "ROOT", root):
      for value in ("", "llmapi-ca.crt", str(legacy)):
        os.environ["LLM_CA_FILE"] = value
        self.assertEqual(environment.llm_ca(llm.DEFAULT_URL)[0], root / "dcbot/llmapi-ca.crt")
      with patch.dict(os.environ, LLM_BASE_URL="https://other.invalid/v1"):
        self.assertEqual(environment.llm_ca(llm.DEFAULT_URL)[0], legacy)
      legacy.touch()
      self.assertEqual(environment.llm_ca(llm.DEFAULT_URL)[0], legacy)
      os.environ["LLM_CA_FILE"] = "custom.crt"
      self.assertEqual(environment.llm_ca(llm.DEFAULT_URL)[0], root / "custom.crt")

  def test_K02_stale_shell_key(self):
    self.path.write_text("LLM_API_KEY=file-only\n", encoding="utf-8")
    with patch.object(llm.ssl, "create_default_context"):
      for value in ("", "  ", "你的地端金鑰", "bad\nkey", "Bearer placeholder"):
        with patch.dict(os.environ, LLM_API_KEY=value):
          self.assertEqual(llm.settings()[1], "file-only")
          self.assertIn(".env", environment.llm_key(llm.DEFAULT_URL)[1])
      with patch.dict(os.environ, LLM_API_KEY="shell-only"):
        self.assertEqual(llm.settings()[1], "shell-only")
      with patch.dict(os.environ, LLM_BASE_URL="https://other.invalid/v1"):
        with self.assertRaisesRegex(llm.LLMError, "端點不同"):
          llm.settings()
