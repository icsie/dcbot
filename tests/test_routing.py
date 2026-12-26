"""H01：使用合成來源驗證本人限定與頻道分工。"""

from dataclasses import replace
import unittest

from dcbot.routing import Purpose, Router, Source


class RoutingTests(unittest.TestCase):
  def setUp(self):
    self.expected = {
      "inbox": (Purpose.RECORD, None),
      "work": (Purpose.RECORD, "工作"),
      "life": (Purpose.RECORD, "生活"),
      "study": (Purpose.RECORD, "學習"),
      "ideas": (Purpose.RECORD, "想法"),
      "favorites": (Purpose.RECORD, "收藏"),
      "todos": (Purpose.TODO, None),
      "reminders": (Purpose.REMINDER, None),
      "search": (Purpose.SEARCH, None),
      "ai": (Purpose.DISCUSSION, None),
      "admin": (Purpose.ADMIN, None),
    }
    self.channels = {key: 900 - i for i, key in enumerate(self.expected)}
    self.router = Router(11, 22, self.channels)

  def test_H01_all_routes_and_repeated_lookup(self):
    for key, channel_id in self.channels.items():
      with self.subTest(channel=key):
        source = Source(11, 22, channel_id, False, False)
        route = self.router.resolve(source)
        self.assertEqual((route.purpose, route.category), self.expected[key])
        self.assertEqual(self.router.resolve(source), route)

  def test_H01_reject_untrusted_sources_on_every_route(self):
    for key, channel_id in self.channels.items():
      source = Source(11, 22, channel_id, False, False)
      for change in [
        {"user_id": 12}, {"guild_id": 23}, {"guild_id": None},
        {"channel_id": 999}, {"is_bot": True}, {"is_webhook": True},
      ]:
        with self.subTest(channel=key, change=change):
          self.assertIsNone(self.router.resolve(replace(source, **change)))
