"""使用隔離目錄與假憑證檢查本機設定。"""

from datetime import time
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dcbot.config import ConfigError, load_settings


class ConfigTests(unittest.TestCase):
  def setUp(self):
    self.path = Path(self.enterContext(TemporaryDirectory())) / "config.toml"
    template = Path(__file__).resolve().parents[1] / "config.example.toml"
    self.example = template.read_text(encoding="utf-8")
    self.enterContext(patch.dict(os.environ, DISCORD_TOKEN="fake-test-only"))

  def test_H01_E01_F05_example(self):
    self.path.write_text(self.example, encoding="utf-8")
    settings = load_settings(self.path)
    self.assertEqual(len(settings.channels), 11)
    self.assertEqual(settings.timezone.key, "Asia/Taipei")
    self.assertEqual(settings.reminder_time, time(8))
    self.assertEqual(settings.backup_time, time(3))
    self.assertEqual(settings.data_dir, self.path.parent.resolve() / "data")
    self.assertEqual(settings.token, "fake-test-only")
    self.assertNotIn(settings.token, repr(settings))

  def test_H01_invalid_fields(self):
    for old, new in [
      ("owner_id = 101", "owner_id = true"),
      ("guild_id = 102", "guild_id = 0"),
      ("inbox = 201", ""),
      ("inbox = 201", "inbox = 202"),
      ("inbox = 201", "inbox = -1"),
      ("Asia/Taipei", "Unknown/Zone"),
      ("08:00:00", '"08:00"'),
      ('"backups"', '"data/backup"'),
    ]:
      with self.subTest(value=new):
        self.path.write_text(self.example.replace(old, new), encoding="utf-8")
        with self.assertRaises(ConfigError):
          load_settings(self.path)

  def test_H05_bad_file_and_retry(self):
    with self.assertRaisesRegex(ConfigError, "找不到"):
      load_settings(self.path)
    for prefix in ['token = "fake-test-only"', "token = fake-test-only"]:
      self.path.write_text(prefix + "\n" + self.example, encoding="utf-8")
      with self.assertRaises(ConfigError) as caught:
        load_settings(self.path)
      self.assertNotIn("fake-test-only", str(caught.exception))
    self.path.write_text(self.example, encoding="utf-8")
    self.assertEqual(load_settings(self.path).owner_id, 101)

  def test_D03_missing_token(self):
    self.path.write_text(self.example, encoding="utf-8")
    os.environ["DISCORD_TOKEN"] = ""
    with self.assertRaisesRegex(ConfigError, "DISCORD_TOKEN"):
      load_settings(self.path)
