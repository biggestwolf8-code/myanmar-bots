"""Tests for YouTube bot-check handling in bot.py.

Run: BOT_TOKEN=dummy python3 test_youtube.py
Needs yt_dlp importable (PYTHONPATH to the installed package).
No network except the real-construction test, which builds a real
YoutubeDL with the bot's exact options but downloads nothing.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOT_TOKEN", "dummy-test-token")

import bot  # noqa: E402

CURLY_ERR = ("DownloadError('ERROR: [youtube] 9SuP4581LTA: Sign in to "
             "confirm you\u2019re not a bot. Use --cookies-from-browser "
             "or --cookies for the authentication.')")
STRAIGHT_ERR = CURLY_ERR.replace("\u2019", "'")
OTHER_ERR = ("DownloadError('ERROR: [youtube] X: This video is "
             "unavailable.')")


class BotCheckMessageTest(unittest.TestCase):
    def run_media(self, err):
        with mock.patch.object(bot, "_download_with_clients",
                               return_value=(None, err)), \
                mock.patch.object(bot, "_youtube_cookies_file",
                                  return_value="/tmp/fake-cookies.txt"):
            with tempfile.TemporaryDirectory() as tmpdir:
                return bot.download_youtube_media(
                    "https://youtu.be/9SuP4581LTA", tmpdir)

    def test_curly_apostrophe(self):
        # yt-dlp's real message uses a curly apostrophe (you’re).
        # Before the 2026-11-28 fix this fell through to the generic
        # "may be unavailable" line.
        src, msg = self.run_media(CURLY_ERR)
        self.assertIsNone(src)
        self.assertIn("flagged the bot", msg)

    def test_straight_apostrophe(self):
        src, msg = self.run_media(STRAIGHT_ERR)
        self.assertIsNone(src)
        self.assertIn("flagged the bot", msg)

    def test_other_error_stays_generic(self):
        src, msg = self.run_media(OTHER_ERR)
        self.assertIsNone(src)
        self.assertIn("may be unavailable", msg)


class ImpersonateTest(unittest.TestCase):
    def test_impersonate_chrome_target(self):
        # Must be an ImpersonateTarget object, not the bare string
        # "chrome" — the string works on the yt-dlp CLI only; via the
        # Python API it raised a bare AssertionError at construction.
        with mock.patch.object(bot, "ffmpeg_exe",
                               return_value="/tmp/ffmpeg"):
            with tempfile.TemporaryDirectory() as tmpdir:
                opts, _ = bot._build_ydl_opts(tmpdir, ["android"], None)
        target = opts.get("impersonate")
        self.assertIsNotNone(target)
        self.assertEqual(target.client, "chrome")


class RealConstructionTest(unittest.TestCase):
    def test_real_youtubedl_accepts_bot_opts(self):
        # Regression test for 2026-11-29: the first impersonation fix
        # passed the bare string "chrome", which made YoutubeDL raise
        # a bare AssertionError at construction — every pass failed
        # before reaching YouTube, and the Railway logs showed only
        # "AssertionError()". Building a real YoutubeDL with the
        # bot's exact options must not raise. (Construction does no
        # network; the mocked ffmpeg path is only for the option.)
        with mock.patch.object(bot, "ffmpeg_exe",
                               return_value="/tmp/ffmpeg"):
            with tempfile.TemporaryDirectory() as tmpdir:
                opts, _ = bot._build_ydl_opts(tmpdir, ["android"], None)
                ydl = bot.yt_dlp.YoutubeDL(opts)
                ydl.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
