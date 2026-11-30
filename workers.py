from threading import Event

from PySide6.QtCore import QThread, Signal

from live import capture_and_translate
from offline import OfflineEngine
from subtitles import Timeline


class FileWorker(QThread):
    progress = Signal(str, int)
    result = Signal(object, object, str)
    failed = Signal(str)
    paused = Signal()

    def __init__(self, path, bilingual: bool, language, parent=None):
        super().__init__(parent)
        self.path = path
        self.bilingual = bilingual
        self.language = language
        self.cancel = Event()
        self.run_gate = Event()
        self.run_gate.set()

    def pause(self):
        self.run_gate.clear()

    def resume(self):
        self.run_gate.set()

    def request_cancel(self):
        self.cancel.set()
        self.run_gate.set()

    def checkpoint(self):
        if not self.run_gate.is_set():
            self.paused.emit()
            self.run_gate.wait()
        return not self.cancel.is_set()

    def run(self):
        try:
            if not self.checkpoint():
                return
            self.progress.emit("正在加载离线模型", 0)
            engine = OfflineEngine()
            if not self.checkpoint():
                return
            self.progress.emit("正在解码音轨", 0)
            cues = engine.transcribe(
                self.path, self.cancel, self.report, self.checkpoint,
                language=self.language, bilingual=self.bilingual,
            )
            if not self.checkpoint():
                return
            timeline = Timeline(cues)
            saved_path = None
            save_error = ""
            if cues:
                self.progress.emit("正在保存同名字幕", 100)
                try:
                    saved_path = timeline.save_beside(self.path, self.bilingual)
                except OSError as exc:
                    save_error = str(exc)
            self.result.emit(timeline, saved_path, save_error)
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
