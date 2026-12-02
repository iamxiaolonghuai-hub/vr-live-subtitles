import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from offline import OfflineEngine, cue_parts, fit_cue_times, lift_quiet_audio
from subtitles import Cue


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

    def test_japanese_fragments_share_translation_context_until_sentence_end(self):
        first = segment("青い鍵を")
        second = SimpleNamespace(start=2.6, end=3.5, text="探して。", words=None)
        third = SimpleNamespace(start=3.6, end=4.5, text="急いで。", words=None)
        self.engine.whisper.transcribe.return_value = ([first, second, third], SimpleNamespace(language="ja"))
        parts = list(self.engine.recognize_window(None, "ja", True, lambda: True))
        self.assertEqual([part[:3] for part in parts], [(0.1, 3.5, "青い鍵を探して。"), (3.6, 4.5, "急いで。")])

    def test_quiet_gain_preserves_silence_loud_audio_and_length(self):
        audio = np.repeat(np.array([0, 0.001, 0.5], dtype=np.float32), 8000)
        result = lift_quiet_audio(audio)
        self.assertEqual(result.shape, audio.shape)
        self.assertEqual(result.dtype, audio.dtype)
        self.assertEqual(result[4000], 0)
        self.assertGreater(result[12000], 0.01)
        self.assertEqual(result[22000], audio[22000])
        self.assertLessEqual(np.abs(result).max(), 1)

    def test_word_timing_splits_at_a_pause_and_caps_continuous_speech(self):
        words = [SimpleNamespace(start=start, end=end, word=text) for start, end, text in (
            (1.1, 1.4, "短い"), (1.43, 1.6, "句"), (2.25, 2.8, "次の"),
            (2.85, 4.5, "文"), (4.55, 5.8, "です"),
        )]
        self.assertEqual(list(cue_parts(SimpleNamespace(words=words), max_seconds=3)), [
            (1.1, 1.6, "短い句"), (2.25, 4.5, "次の文"), (4.55, 5.8, "です"),
        ])

    def test_short_cue_extension_respects_next_voice_and_audio_end(self):
        cues = [Cue(1000, 1200, "", "甲"), Cue(1400, 2100, "", "乙"), Cue(3000, 3120, "", "丙")]
        self.assertEqual([(cue.start_ms, cue.end_ms) for cue in fit_cue_times(cues, 3300)], [
            (1000, 1400), (1400, 2300), (3000, 3300),
        ])
