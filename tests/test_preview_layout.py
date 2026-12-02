import unittest
from itertools import product
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QRectF, QSettings, QSize
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QApplication

from app import MAX_HORIZONTAL_CM, MAX_VERTICAL_CM, Preview, Window
from overlay import CaptionPosition, caption_image


class PreviewLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen"}):
            cls.qt = QApplication.instance() or QApplication([])

    def test_preview_keeps_caption_inside_at_slider_limits(self):
        preview = Preview()
        preview.image = caption_image("测试字幕", "Test caption")
        for width, height in ((277, 154), (392, 220)):
            panel = QRectF(1, 1, width - 2, height - 2)
            for horizontal, vertical, distance in product(
                (-MAX_HORIZONTAL_CM / 100, MAX_HORIZONTAL_CM / 100),
                (-MAX_VERTICAL_CM / 100, MAX_VERTICAL_CM / 100),
                (1, 1.55, 3),
            ):
                with self.subTest(width=width, horizontal=horizontal, vertical=vertical, distance=distance):
                    preview.placement = CaptionPosition(horizontal, vertical, distance)
                    target = preview.caption_rect(panel)
                    self.assertTrue(panel.adjusted(9, 9, -9, -9).contains(target))
                    self.assertAlmostEqual(target.width() / target.height(), 4)
                    self.assertGreater((target.center().x() - panel.center().x()) * horizontal, 0)
                    self.assertLess((target.center().y() - panel.center().y()) * vertical, 0)

    def test_media_preview_and_transport_do_not_overlap(self):
        with TemporaryDirectory() as directory:
            class PreviewSettings(QSettings):
                def __init__(self, fmt, *_):
                    super().__init__(f"{directory}/desktop.ini", fmt)

            class FullSizeVideo(QVideoWidget):
                def sizeHint(self):
                    return QSize(1920, 1080)

            with (
                patch("app.QSettings", PreviewSettings),
                patch("app.playback_devices", return_value=[(1, "Test playback")]),
                patch("app.read_key", return_value=""),
                patch("app.QVideoWidget", FullSizeVideo),
            ):
                window = Window()
            try:
                window.show()
                window.media_preview.setCurrentWidget(window.video)
                parent = window.centralWidget()
                for width, height in ((875, 665), (1010, 700), (1440, 900)):
                    with self.subTest(width=width, height=height):
                        window.resize(width, height)
                        self.qt.processEvents()
                        media_bottom = window.media_preview.mapTo(parent, window.media_preview.rect().bottomLeft()).y()
                        playback_top = window.play_button.mapTo(parent, window.play_button.rect().topLeft()).y()
                        self.assertLess(media_bottom, playback_top)
                        page = window.tabs.currentWidget()
                        self.assertEqual(page.horizontalScrollBar().maximum(), 0)
                        self.assertTrue(page.viewport().rect().contains(
                            window.start_file.mapTo(page.viewport(), window.start_file.rect().bottomRight())
                        ))
                        self.assertEqual(
                            window.preview.parentWidget().y(),
                            window.tabs.y() + window.tabs.tabBar().height(),
                        )
            finally:
                window.close()
