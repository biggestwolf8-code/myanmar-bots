"""Stub tests for the Whisper listen fix (forced Thai + lesson prompt).

No network: requests.post is stubbed; only the request payload and the
lesson hint logic are asserted.
"""
import unittest
from unittest import mock

import bot


class FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class ListenHintTests(unittest.TestCase):
    def setUp(self):
        bot.modes = {}
        bot.last_lesson = {}

    def test_lesson_mode_forces_thai_with_phrase_and_words(self):
        bot.last_lesson[7] = {
            "words": [{"thai": "ขาย", "translit": "khaai", "meaning": "to sell"},
                      {"thai": "ไก่", "translit": "kai", "meaning": "chicken"}],
            "phrase": "ฉันขายไก่"}
        lang, prompt = bot.lesson_listen_hint(7)
        self.assertEqual(lang, "th")
        self.assertIn("ขาย", prompt)
        self.assertIn("ฉันขายไก่", prompt)

    def test_lesson_mode_without_a_lesson_still_forces_thai(self):
        lang, prompt = bot.lesson_listen_hint(7)
        self.assertEqual(lang, "th")
        self.assertIsNone(prompt)

    def test_chat_mode_leaves_auto_detect(self):
        bot.modes[7] = "chat"
        bot.last_lesson[7] = {"words": [{"thai": "ขาย"}],
                              "phrase": "ฉันขายไก่"}
        self.assertEqual(bot.lesson_listen_hint(7), (None, None))


class WhisperCallTests(unittest.TestCase):
    def test_language_and_prompt_reach_the_api(self):
        with mock.patch.object(bot.requests, "post",
                               return_value=FakeResp(
                                   {"text": "ขาย", "language": "th"})) as post:
            text, lang = bot._whisper(b"audio", language="th",
                                      prompt="ขาย ไก่")
            self.assertEqual((text, lang), ("ขาย", "th"))
        _, kwargs = post.call_args
        self.assertEqual(kwargs["data"]["language"], "th")
        self.assertEqual(kwargs["data"]["prompt"], "ขาย ไก่")
        self.assertEqual(kwargs["data"]["model"], "whisper-1")

    def test_no_language_no_prompt_means_auto_detect(self):
        with mock.patch.object(bot.requests, "post",
                               return_value=FakeResp(
                                   {"text": "hello", "language": "en"})) as post:
            bot._whisper(b"audio")
        _, kwargs = post.call_args
        self.assertNotIn("language", kwargs["data"])
        self.assertNotIn("prompt", kwargs["data"])


if __name__ == "__main__":
    unittest.main()
