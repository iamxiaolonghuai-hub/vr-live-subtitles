from threading import Event

from PySide6.QtCore import QThread, Signal

from live import capture_and_translate
from offline import OFFLINE_PROFILES, PROFILE_LANGUAGES, OfflineEngine, detect_media_language, load_whisper, offline_profile
from subtitles import Timeline


class LanguageProbe(QThread):
    detected = Signal(object, object)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path
        self.cancel = Event()

    def run(self):
        try:
            model = load_whisper()
            code = detect_media_language(model, self.path, lambda: not self.cancel.is_set())
        except Exception:
            code = None
        if not self.cancel.is_set():
            self.detected.emit(self.path, code)


class FileWorker(QThread):
    progress = Signal(str, int)
    result = Signal(object, object, str)
    failed = Signal(str)
    paused = Signal()
    language_detected = Signal(str)
    profile_used = Signal(str)

    def __init__(self, path, bilingual: bool, language, parent=None, *, profile="standard", detected=None):
        super().__init__(parent)
        self.path = path
        self.bilingual = bilingual
        self.language = language
        self.profile = profile
        self.detected = detected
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
            language = self.language or self.detected
            whisper = None
            if self.profile == "auto" and language is None:
                whisper = load_whisper()
                language = detect_media_language(whisper, self.path, self.checkpoint)
                if language:
                    self.report_language(language)
            profile = offline_profile(self.profile, language)
            expected = PROFILE_LANGUAGES.get(profile)
            if expected and self.language and self.language != expected:
                raise ValueError(f"{OFFLINE_PROFILES[profile]}与手动指定的音轨语言不匹配。")
            if not self.checkpoint():
                return
            self.profile_used.emit(profile)
            self.progress.emit(f"正在加载 · {OFFLINE_PROFILES[profile]}", 0)
            engine = OfflineEngine(profile=profile, whisper=whisper, active=self.checkpoint, bilingual=self.bilingual)
            try:
                if not self.checkpoint():
                    return
                self.progress.emit("正在解码音轨", 0)
                cues = engine.transcribe(
                    self.path, self.cancel, self.report, self.checkpoint,
                    language=expected or self.language, bilingual=self.bilingual,
                    report_language=self.report_language,
                )
            finally:
                engine.close()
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

    def report_language(self, code):
        if self.detected is None:
            self.detected = code
            self.language_detected.emit(code)


class LiveWorker(QThread):
    status = Signal(str)
    subtitle = Signal(str, str, float)
    level = Signal(float)
    failed = Signal(str)

    def __init__(self, device, config, parent=None, *, language=None):
        super().__init__(parent)
        self.device = device
        self.config = config
        self.language = language
        self.cancel = Event()

    def run(self):
        try:
            capture_and_translate(
                self.device, self.config, self.cancel,
                self.status.emit, self.subtitle.emit, self.level.emit, lambda: self.language,
            )
        except Exception as exc:
            if not self.cancel.is_set():
                self.failed.emit(str(exc))
