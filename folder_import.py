import os
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import av
from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from languages import language_name, language_picker
from offline import detect_media_language, load_whisper

VIDEO_SUFFIXES = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".ts", ".webm", ".wmv"}
LANGUAGE_SIDECAR = re.compile(r"^(.+)\.[a-z]{2,3}(?:-[a-z0-9]{2,8})?(?:\.[0-9]+)?$", re.IGNORECASE)


@dataclass(frozen=True)
class FolderVideo:
    path: Path
    subtitle_status: str


def scan_videos(root: Path, cancel: Event):
    for current, directories, filenames in os.walk(root):
        if cancel.is_set():
            return
        directories.sort(key=str.casefold)
        folder = Path(current)
        stems = {Path(name).stem.casefold() for name in filenames if Path(name).suffix.lower() in VIDEO_SUFFIXES}
        sidecars = {name[:-4].casefold() for name in filenames if name.lower().endswith(".srt")}
        for basename in list(sidecars - stems):
            match = LANGUAGE_SIDECAR.fullmatch(basename)
            if match:
                sidecars.add(match[1])
        for name in sorted(filenames, key=str.casefold):
            if cancel.is_set():
                return
            media = folder / name
            if media.suffix.lower() not in VIDEO_SUFFIXES:
                continue
            if media.stem.casefold() in sidecars:
                yield FolderVideo(media, "外挂 SRT")
                continue
            try:
                with av.open(str(media)) as container:
                    status = "内嵌字幕" if container.streams.subtitles else "无字幕"
            except (OSError, ValueError, av.error.FFmpegError):
                status = "无法检查"
            yield FolderVideo(media, status)


class FolderScanner(QThread):
    found = Signal(object)
    failed = Signal(str)
    detected = Signal(object, object)

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = root
        self.cancel = Event()

    def run(self):
        try:
            entries = list(scan_videos(self.root, self.cancel))
        except OSError as exc:
            self.failed.emit(str(exc))
            return
        if not entries or self.cancel.is_set():
            self.found.emit(entries)
            return
        self.found.emit(entries)
        try:
            model = load_whisper()
        except (RuntimeError, OSError):
            return
        for entry in entries:
            if self.cancel.is_set():
                return
            try:
                code = detect_media_language(model, entry.path, lambda: not self.cancel.is_set())
            except (OSError, ValueError, RuntimeError, av.error.FFmpegError):
                code = None
            if not self.cancel.is_set():
                self.detected.emit(entry.path, code)


class FolderImportDialog(QDialog):
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入文件夹")
        self.resize(710, 460)
        self.root = root
        self.entries = []
        self.exit_code = None
        self.languages = {}
        self.detected = {}
        self.error = ""
        layout = QVBoxLayout(self)
        self.status = QLabel("正在扫描视频与字幕…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["视频", "字幕", "来源语言"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().hide()
        layout.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        self.import_button = buttons.addButton("加入所选任务", QDialogButtonBox.ButtonRole.AcceptRole)
        self.import_button.clicked.connect(self.accept)
        self.import_button.setEnabled(False)
        self.select_missing = QPushButton("选择无字幕视频")
        self.select_missing.clicked.connect(self.select_without_subtitles)
        self.select_missing.setEnabled(False)
        buttons.addButton(self.select_missing, QDialogButtonBox.ButtonRole.ActionRole)
        self.select_all = QPushButton("全选")
        self.select_all.clicked.connect(self.select_every_video)
        self.select_all.setEnabled(False)
        buttons.addButton(self.select_all, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.table.itemChanged.connect(self.update_selection)
        self.scanner = FolderScanner(root, self)
        self.scanner.found.connect(self.show_results)
        self.scanner.detected.connect(self.show_language)
        self.scanner.failed.connect(self.scan_failed)
        self.scanner.finished.connect(self.scan_finished)
        self.scanner.start()

    def show_results(self, entries):
        if self.exit_code is not None:
            return
        self.entries = entries
        self.table.blockSignals(True)
        self.table.setRowCount(len(entries))
        for index, entry in enumerate(entries):
            item = QTableWidgetItem(str(entry.path.relative_to(self.root)))
            item.setToolTip(str(entry.path))
            item.setFlags((item.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(index, 0, item)
            status = QTableWidgetItem(entry.subtitle_status)
            status.setFlags(status.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(index, 1, status)
            picker = language_picker(f"{entry.path.name} 来源语言")
            picker.setItemText(0, "自动 · 检测中")
            self.table.setCellWidget(index, 2, picker)
            self.languages[entry.path] = picker
        self.table.blockSignals(False)
        self.select_missing.setEnabled(bool(entries))
        self.select_all.setEnabled(bool(entries))
        self.select_without_subtitles()

    def show_language(self, path, code):
        self.detected[path] = code
        self.languages[path].setItemText(0, f"自动 · {language_name(code)}")

    def scan_failed(self, error):
        self.error = error

    def scan_finished(self):
        if self.exit_code is not None:
            self.done(self.exit_code)
            return
        for path in self.languages.keys() - self.detected.keys():
            self.show_language(path, None)
        self.update_selection()

    def select_without_subtitles(self):
        self.set_selection(lambda entry: entry.subtitle_status == "无字幕")

    def select_every_video(self):
        self.set_selection(lambda _entry: True)

    def set_selection(self, predicate):
        self.table.blockSignals(True)
        try:
            for index, entry in enumerate(self.entries):
                checked = Qt.CheckState.Checked if predicate(entry) else Qt.CheckState.Unchecked
                self.table.item(index, 0).setCheckState(checked)
        finally:
            self.table.blockSignals(False)
        self.update_selection()

    def selected_paths(self):
        return [
            entry.path for index, entry in enumerate(self.entries)
            if self.table.item(index, 0) and self.table.item(index, 0).checkState() == Qt.CheckState.Checked
        ]

    def selected_languages(self):
        return {path: self.languages[path].currentData() for path in self.selected_paths()}

    def update_selection(self, _item=None):
        if self.exit_code is not None or (self.scanner.isRunning() and not self.entries):
            return
        chosen = len(self.selected_paths())
        message = f"扫描失败。{self.error}" if self.error else f"发现 {len(self.entries)} 个视频，已选择 {chosen} 个。"
        if self.scanner.isRunning():
            message += " 正在识别音轨语言。"
        self.status.setText(message)
        self.import_button.setEnabled(bool(chosen))

    def reject(self):
        self.close_after_scan(QDialog.DialogCode.Rejected)

    def accept(self):
        self.close_after_scan(QDialog.DialogCode.Accepted)

    def close_after_scan(self, result):
        if self.scanner.isRunning():
            self.exit_code = result
            self.import_button.setEnabled(False)
            self.status.setText("正在结束语言检测…")
            self.scanner.cancel.set()
        else:
            self.done(result)
