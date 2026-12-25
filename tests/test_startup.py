"""D03 的啟動檢查。"""

import os
from pathlib import Path
import subprocess
import sys
import unittest


class StartupTests(unittest.TestCase):
  def run_python(self, *args):
    return subprocess.run(
      [sys.executable, "-X", "utf8", *args],
      cwd=Path(__file__).resolve().parents[1],
      env={key: os.environ[key] for key in ("SystemRoot", "PATH") if key in os.environ},
      capture_output=True,
      encoding="utf-8",
      timeout=10,
    )

  def test_D03_start_without_credentials(self):
    result = self.run_python("-m", "dcbot")
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(result.stdout.strip(), "dcbot 離線啟動成功，尚未連線 Discord。")

  def test_D03_import_does_not_start_app(self):
    result = self.run_python("-c", "import dcbot.app")
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(result.stdout, "")
