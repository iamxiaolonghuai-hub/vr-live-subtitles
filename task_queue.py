from dataclasses import dataclass
from functools import partial
from pathlib import Path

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


class TranscriptionQueue(QObject):
    added = Signal(object)
    changed = Signal(object)
    completed = Signal(object, object)
    idle = Signal()

    def __init__(self, parent=None, concurrency=2):
        super().__init__(parent)
        self.concurrency = concurrency
        self.tasks = []
        self.stopping = False

    def enqueue(self, paths, bilingual, language=None):
        queued = []
        pending = {task.path for task in self.tasks if task.status not in FINISHED}
        for path in paths:
            if not self.stopping and path not in pending:
                task = TranscriptionTask(path, bilingual, language)
                self.tasks.append(task)
                pending.add(path)
                queued.append(task)
                self.added.emit(task)
        self.schedule()
        return queued

    def schedule(self):
        slots = self.concurrency - sum(task.worker is not None for task in self.tasks)
        if self.stopping or slots <= 0:
            return
        for task in [item for item in self.tasks if item.status == "waiting"][:slots]:
            worker = task.worker = FileWorker(task.path, task.bilingual, task.language, self)
            task.status = "running"
            queued = Qt.ConnectionType.QueuedConnection
            worker.progress.connect(partial(self._progress, task), queued)
            worker.result.connect(partial(self._result, task), queued)
            worker.failed.connect(partial(self._failure, task), queued)
            worker.paused.connect(partial(self._paused, task), queued)
            worker.finished.connect(partial(self._finished, task), queued)
            self.changed.emit(task)
            worker.start()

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
        self.changed.emit(task)
        self.completed.emit(task, timeline)

    def _failure(self, task, detail):
        if task.status != "cancelling":
            task.status, task.detail = "failed", detail
            self.changed.emit(task)

    def _finished(self, task):
        task.worker.deleteLater()
        task.worker = None
        if task.status not in FINISHED:
            task.status = "cancelled" if task.status == "cancelling" else "failed"
        self.changed.emit(task)
        self.schedule()
        if not self.has_active_workers():
            self.idle.emit()
