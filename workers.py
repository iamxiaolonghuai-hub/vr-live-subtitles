from threading import Event

from PySide6.QtCore import QThread, Signal

from live import capture_and_translate
from offline import OfflineEngine


class FileWorker(QThread):
    progress = Signal(str, int)
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path
        self.cancel = Event()

    def run(self):
        try:
            self.progress.emit("正在加载离线模型", 0)
            engine = OfflineEngine()
            if self.cancel.is_set():
                return
            self.progress.emit("正在解码音轨", 0)
            cues = engine.transcribe(self.path, self.cancel, self.report)
            if not self.cancel.is_set():
                self.result.emit(cues)
        except Exception as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))

    def report(self, percent, elapsed):
        if not self.cancel.is_set():
            self.progress.emit(f"正在识别与翻译 · {elapsed:.0f} 秒", percent)


class LiveWorker(QThread):
    status = Signal(str)
    subtitle = Signal(str, str, float)
    level = Signal(float)
    failed = Signal(str)

    def __init__(self, device, config, parent=None):
        super().__init__(parent)
        self.device = device
        self.config = config
        self.cancel = Event()

    def run(self):
        try:
            capture_and_translate(
                self.device, self.config, self.cancel,
                self.status.emit, self.subtitle.emit, self.level.emit,
            )
        except Exception as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))
