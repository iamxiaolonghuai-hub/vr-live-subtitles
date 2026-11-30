import tempfile
import unittest
from pathlib import Path

from subtitles import Cue, Timeline


class SubRipImportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "captions.srt"

    def test_loads_the_apps_bilingual_export_without_losing_either_line(self):
        Timeline([Cue(750, 2200, "Turn left.", "向左转。")]).write_srt(self.path, bilingual=True)
        timeline = Timeline.read_srt(self.path)
        self.assertIsNone(timeline.at(749))
        self.assertEqual(timeline.at(750).translated, "向左转。\nTurn left.")
        self.assertIsNone(timeline.at(2200))

    def test_loads_windows_chinese_and_utf16_subtitles(self):
        content = "1\r\n00:00:01,125 --> 00:00:02,600\r\n<i>蓝色钥匙</i>\r\n"
        for encoding in ("gb18030", "utf-16"):
            with self.subTest(encoding=encoding):
                self.path.write_bytes(content.encode(encoding))
                cue = Timeline.read_srt(self.path).at(1150)
                self.assertEqual((cue.start_ms, cue.end_ms, cue.translated), (1125, 2600, "蓝色钥匙"))

    def test_seeking_back_into_a_longer_overlapping_cue(self):
        self.path.write_text(
            "1\n00:00:00,000 --> 00:00:10,000\nlong\n\n2\n00:00:02,000 --> 00:00:03,000\nshort",
            encoding="utf-8",
        )
        timeline = Timeline.read_srt(self.path)
        self.assertEqual(timeline.at(2500).translated, "short")
        self.assertEqual(timeline.at(3000).translated, "long")

    def test_rejects_invalid_cue_time(self):
        self.path.write_text("1\n00:00:02,000 --> 00:00:01,000\nBad cue", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "结束时间"):
            Timeline.read_srt(self.path)

    def test_auto_save_names_subtitles_after_the_media_and_reuses_equal_content(self):
        media = self.path.parent / "video.180.mp4"
        media.write_bytes(b"video")
        timeline = Timeline([Cue(750, 2200, "Turn left.", "向左转。")])
        output = timeline.save_beside(media, bilingual=True)
        self.assertEqual(output, self.path.parent / "video.180.srt")
        self.assertEqual(Timeline.read_srt(output).at(750).translated, "向左转。\nTurn left.")
        self.assertEqual(timeline.save_beside(media, bilingual=True), output)
        self.assertEqual(media.read_bytes(), b"video")

    def test_auto_save_preserves_existing_subtitles_and_uses_a_distinct_name(self):
        media = self.path.parent / "video.mp4"
        for name in ("video.srt", "video.zh.srt"):
            (media.parent / name).write_text(name, encoding="utf-8")
        timeline = Timeline([Cue(100, 200, "", "你好。")])
        self.assertEqual(timeline.save_beside(media, bilingual=False).name, "video.zh.2.srt")
        self.assertEqual((media.parent / "video.srt").read_text(encoding="utf-8"), "video.srt")
        self.assertEqual((media.parent / "video.zh.srt").read_text(encoding="utf-8"), "video.zh.srt")
