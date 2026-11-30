import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from offline import OfflineEngine


def segment(text):
    return SimpleNamespace(start=0.1, end=2.5, text=text, words=None)


class OfflineLanguageTests(unittest.TestCase):
    def setUp(self):
        self.engine = OfflineEngine.__new__(OfflineEngine)
        self.engine.whisper = Mock()
        self.engine.translate = Mock(return_value="找到蓝钥匙。")
        self.engine.translate_japanese = Mock(return_value="找到蓝钥匙。")

    def test_auto_detected_japanese_keeps_japanese_when_bilingual(self):
        self.engine.whisper.transcribe.return_value = (
            [segment("青い鍵を探して。")], SimpleNamespace(language="ja"),
        )
        self.assertEqual(
            list(self.engine.recognize_window(None, None, True, lambda: True)),
            [(0.1, 2.5, "青い鍵を探して。", "找到蓝钥匙。")],
        )
        self.assertEqual(
            [(call.kwargs["language"], call.kwargs["task"])
             for call in self.engine.whisper.transcribe.call_args_list],
            [(None, "transcribe")],
        )
        self.engine.translate_japanese.assert_called_once_with("青い鍵を探して。")

    def test_explicit_japanese_only_runs_one_pass_when_no_original_is_needed(self):
        self.engine.whisper.transcribe.return_value = (
            [segment("青い鍵を探して。")], SimpleNamespace(language="ja"),
        )
        self.assertEqual(
            list(self.engine.recognize_window(None, "ja", False, lambda: True)),
            [(0.1, 2.5, "青い鍵を探して。", "找到蓝钥匙。")],
        )
        self.engine.whisper.transcribe.assert_called_once()
        self.assertEqual(self.engine.whisper.transcribe.call_args.kwargs["task"], "transcribe")

    def test_chinese_audio_does_not_pass_through_a_translation_model(self):
        self.engine.whisper.transcribe.return_value = (
            [segment("找到蓝钥匙。")], SimpleNamespace(language="zh"),
        )
        self.assertEqual(
            list(self.engine.recognize_window(None, None, False, lambda: True)),
            [(0.1, 2.5, "", "找到蓝钥匙。")],
        )
        self.engine.translate.assert_not_called()
