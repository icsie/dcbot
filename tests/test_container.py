from dataclasses import replace
from datetime import datetime
from pathlib import Path
import os
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from dcbot import container,insights
from dcbot.backup import create_backup
from dcbot.config import load_settings,ConfigError
from dcbot.storage import initialize_database
from package_release import ROOT,package


class Deployment(unittest.TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
    self.s = replace(load_settings(ROOT/"config.example.toml",require_token=False),
      data_dir=self.root/"data",backup_dir=self.root/"backups")
    for folder in (self.s.data_dir,self.s.backup_dir):
      folder.mkdir()

  def test_T58_source_only(self):
    path = self.root/"release.tar.gz"
    package(path)
    with tarfile.open(path) as files:
      self.assertIn("dcbot/container.py",files.getnames())
      for item in files:
        self.assertTrue(item.isfile())
        self.assertRegex(item.name,r"^(Dockerfile|\.dockerignore|requirements\.txt|compose\.yaml|dcbot/\w+\.py)$")

  def test_T60_noto(self):
    with patch("PIL.ImageFont.truetype",side_effect=[OSError(),1,2]) as font:
      self.assertEqual(insights.graph_fonts(),(1,2))
      self.assertEqual(font.call_args.kwargs["index"],3)

  def test_T61_restore_and_fail_closed(self):
    old = replace(self.s,data_dir=self.root/"old")
    initialize_database(old.data_dir,old.owner_id,old.guild_id)
    batch,_ = create_backup(old,datetime.now())
    with self.assertRaises(ConfigError):
      container.preflight(self.s,self.root)
    with self.assertRaises(ConfigError):
      container.import_batch(self.s,self.root,"..")
    container.import_batch(self.s,self.root,batch.name)
    container.preflight(self.s,self.root)
    with self.assertRaises(ConfigError):
      container.import_batch(self.s,self.root,batch.name)
    with self.assertRaises(ConfigError):
      container.preflight(replace(self.s,owner_id=99),self.root)

  def test_T64_stale(self):
    path = self.root/"heartbeat"
    self.assertFalse(container.healthy(path))
    path.touch()
    self.assertTrue(container.healthy(path))
    os.utime(path,(1,1))
    self.assertFalse(container.healthy(path))
