import json
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, Signal

from subtitles import Timeline
from workers import FileWorker


FINISHED = {"completed", "failed", "cancelled"}
STATUS_LABELS = {
    "waiting": "排队中", "running": "转写中", "pausing": "正在暂停", "paused": "已暂停",
    "cancelling": "正在取消", "cancelled": "已取消", "completed": "已完成", "failed": "失败",
}


@dataclass(eq=False)
class TranscriptionTask:
    path: Path
    bilingual: bool
    language: str | None = None
    status: str = "waiting"
    progress: int = 0
    detail: str = ""
    worker: FileWorker | None = None
    saved_path: Path | None = None
    unsaved_timeline: Timeline | None = None
    detected_language: str | None = None
    record_id: str = field(default_factory=lambda: f"{time.time_ns()}-{uuid4().hex}")
    profile: str = "standard"
    used_profile: str | None = None


class TranscriptionQueue(QObject):
    added = Signal(object)
    removed = Signal(object)
    changed = Signal(object)
    completed = Signal(object, object)
    idle = Signal()

    def __init__(self, parent=None, concurrency=2, settings=None):
        super().__init__(parent)
        self.concurrency = concurrency
        self.settings = settings
        self.tasks = self.load_history()
        self.stopping = False

    def load_history(self):
        tasks = []
        if self.settings is None:
            return tasks
        self.settings.beginGroup("taskHistory")
        try:
            for record_id in sorted(self.settings.childKeys()):
                try:
                    data = json.loads(self.settings.value(record_id, "", type=str))
                    if data["status"] not in FINISHED:
                        continue
                    tasks.append(TranscriptionTask(
                        path=Path(data["path"]), bilingual=data["bilingual"], language=data.get("language"),
                        status=data["status"], progress=data["progress"], detail=data["detail"],
                        saved_path=Path(data["saved_path"]) if data.get("saved_path") else None,
                        detected_language=data.get("detected_language"), record_id=record_id,
                        profile=data.get("profile", "standard"), used_profile=data.get("used_profile"),
                    ))
                except (ValueError, KeyError, TypeError):
                    continue
        finally:
            self.settings.endGroup()
        return tasks

    def remember(self, task):
        if self.settings is None or task.status not in FINISHED:
            return
        detail = "自动保存失败，重新生成可重试。" if task.unsaved_timeline else task.detail
        self.settings.setValue(f"taskHistory/{task.record_id}", json.dumps({
            "path": str(task.path), "bilingual": task.bilingual, "language": task.language,
            "status": task.status, "progress": task.progress, "detail": detail,
            "saved_path": str(task.saved_path) if task.saved_path else None,
            "detected_language": task.detected_language,
            "profile": task.profile, "used_profile": task.used_profile,
        }, ensure_ascii=False))
        self.settings.sync()

    def enqueue(self, paths, bilingual, language=None, *, choices=None, detected=None, profile="standard"):
        choices = choices or {}
        detected = detected or {}
        queued = []
        pending = {task.path for task in self.tasks if task.status not in FINISHED}
        for path in paths:
            if not self.stopping and path not in pending:
                task = TranscriptionTask(
                    path, bilingual, choices.get(path, language), detected_language=detected.get(path), profile=profile,
                )
                self.tasks.append(task)
                pending.add(path)
                queued.append(task)
                self.added.emit(task)
        self.schedule()
        return queued

    def remove(self, task):
        if task not in self.tasks or task.status not in FINISHED or task.worker is not None:
            return False
        self.tasks.remove(task)
        if self.settings is not None:
            self.settings.remove(f"taskHistory/{task.record_id}")
            self.settings.sync()
        self.removed.emit(task)
        return True

    def set_language(self, task, language):
        if task.worker is None and task.status in {"waiting", "paused"}:
            task.language = language
            self.changed.emit(task)

    def regenerate(self, task, language, profile=None):
        if task.status not in FINISHED or task.worker is not None or not task.path.is_file():
            return []
        return self.enqueue(
            [task.path], task.bilingual, language, detected={task.path: task.detected_language}, profile=profile or task.profile,
        )

    def schedule(self):
        active = [task for task in self.tasks if task.worker is not None]
        slots = self.concurrency - len(active)
        if self.stopping or slots <= 0 or any(task.profile != "standard" for task in active):
            return
        for task in [item for item in self.tasks if item.status == "waiting"][:slots]:
            if task.profile != "standard" and active:
                break
            worker = task.worker = FileWorker(
                task.path, task.bilingual, task.language, self, profile=task.profile, detected=task.detected_language,
            )
            task.status = "running"
            queued = Qt.ConnectionType.QueuedConnection
            worker.progress.connect(partial(self._progress, task), queued)
            worker.result.connect(partial(self._result, task), queued)
            worker.failed.connect(partial(self._failure, task), queued)
            worker.language_detected.connect(partial(self._language_detected, task), queued)
            worker.profile_used.connect(partial(self._profile_used, task), queued)
            worker.paused.connect(partial(self._paused, task), queued)
            worker.finished.connect(partial(self._finished, task), queued)
            self.changed.emit(task)
            worker.start()
            active.append(task)
            if task.profile != "standard":
                break

    def pause(self, task):
        if task.status == "waiting":
            task.status = "paused"
        elif task.status == "running":
            task.status = "pausing"
            task.worker.pause()
        else:
            return
        self.changed.emit(task)

    def resume(self, task):
        if task.status not in {"paused", "pausing"}:
            return
        if task.worker:
            task.status = "running"
            task.worker.resume()
        else:
            task.status = "waiting"
        self.changed.emit(task)
        self.schedule()

    def cancel(self, task):
        if task.status in FINISHED or task.status == "cancelling":
            return
        if task.worker:
            task.status = "cancelling"
            task.worker.request_cancel()
        else:
            task.status = "cancelled"
            self.remember(task)
        self.changed.emit(task)

    def shutdown(self):
        self.stopping = True
        for task in self.tasks:
            self.cancel(task)

    def has_active_workers(self):
        return any(task.worker is not None for task in self.tasks)

    def _progress(self, task, detail, progress):
        if task.status in {"running", "pausing"}:
            task.progress, task.detail = progress, detail
            self.changed.emit(task)

    def _paused(self, task):
        if task.status == "pausing":
            task.status = "paused"
            self.changed.emit(task)

    def _language_detected(self, task, language):
        if task.status == "running" and task.detected_language is None:
            task.detected_language = language
            self.changed.emit(task)

    def _profile_used(self, task, profile):
        task.used_profile = profile
        self.changed.emit(task)

    def _result(self, task, timeline, saved_path, error):
        if task.status == "cancelling" and saved_path is None:
            return
        task.status = "completed"
        task.progress = 100
        task.saved_path = saved_path
        if saved_path:
            task.detail = f"已保存 {saved_path.name}"
        elif timeline.cues:
            task.unsaved_timeline = timeline
            task.detail = f"自动保存失败，可打开媒体手动导出。{error}"
        else:
            task.detail = "未检测到可转录的语音。"
        self.remember(task)
        self.changed.emit(task)
        self.completed.emit(task, timeline)

    def _failure(self, task, detail):
        if task.status != "cancelling":
            task.status, task.detail = "failed", detail
            self.remember(task)
            self.changed.emit(task)

    def _finished(self, task):
        task.worker.deleteLater()
        task.worker = None
        if task.status not in FINISHED:
            task.status = "cancelled" if task.status == "cancelling" else "failed"
            self.remember(task)
        self.changed.emit(task)
        self.schedule()
        if not self.has_active_workers():
            self.idle.emit()
