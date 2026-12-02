import os
import sys
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, QSignalBlocker, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from api_services import LOCAL_SPEECH, ApiConfig, ApiEndpoint, PROVIDERS
from credentials import credential_target, read_key, store_key
from deovr import DeoVRClient, POSITION_TIMEOUT, local_media_path
from folder_import import FolderImportDialog
from languages import language_name, language_picker, set_language_choice
from live import playback_devices
from offline import OFFLINE_PROFILES
from overlay import OVERLAY_WIDTH_METERS, CaptionPosition, HeadsetTrackingUnavailable, SteamOverlay, caption_image
from subtitles import Timeline
from task_queue import FINISHED, STATUS_LABELS, TranscriptionQueue
from workers import LanguageProbe, LiveWorker


ROOT = Path(__file__).resolve().parent
SAMPLE = ("我们在下一道门会合。", "Meet me at the next door.")
MAX_HORIZONTAL_CM = 100
MAX_VERTICAL_CM = 70


def label(text, role="", wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


def button(text, slot, primary=False):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(slot)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def offline_model_picker(accessible_name):
    picker = QComboBox()
    picker.setAccessibleName(accessible_name)
    for profile, name in OFFLINE_PROFILES.items():
        picker.addItem(name, profile)
    picker.setToolTip("日语直译和 Hy-MT2 任务会单独运行。")
    return picker


class ServiceEditor(QFrame):
    cache_error = Signal(str)
    key_help = "密钥保存在 Windows 凭据管理器。清空后离开输入框可删除已保存的密钥。"

    def __init__(self, title, model_kind, initial, legacy_url, settings):
        super().__init__(objectName="apiService")
        self.title = title
        self.model_kind = model_kind
        self.legacy_url = legacy_url
        self.settings = settings
        self.role = model_kind.removesuffix("_model")
        self.preference = f"api/{self.role}/provider"
        self.unsaved_keys = {}
        self.key_target = None
        self.loaded_key = ""
        self.active = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(4)
        self.provider = QComboBox()
        self.provider.setAccessibleName(f"{title}服务")
        self.provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for code, preset in PROVIDERS.items():
            if getattr(preset, model_kind) is not None:
                self.provider.addItem(preset.name, code)
        heading = label(title, "label")
        heading.setBuddy(self.provider)
        layout.addWidget(heading)
        layout.addWidget(self.provider)
        self.address = QLineEdit(placeholderText="https://服务域名/v1")
        self.address.textChanged.connect(self.address.setToolTip)
        self.model = QLineEdit(placeholderText="服务支持的模型名")
        self.model.textChanged.connect(self.model.setToolTip)
        self.key = QLineEdit(placeholderText="保存在 Windows")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        for name, widget in (("API 根地址", self.address), ("模型", self.model), ("API 密钥", self.key)):
            field_label = label(name, "muted")
            field_label.setBuddy(widget)
            widget.setAccessibleName(f"{title}{name}")
            layout.addWidget(field_label)
            layout.addWidget(widget)
        saved_choice = self.settings.value(self.preference, initial) if not legacy_url else initial
        index = self.provider.findData(saved_choice)
        self.provider.setCurrentIndex(index if index >= 0 else self.provider.findData(initial))
        self.provider.currentIndexChanged.connect(self.load_preset)
        self.address.textChanged.connect(self.change_key_address)
        for field in (self.address, self.model, self.key):
            field.editingFinished.connect(self.save_profile)
        self.load_preset()

    def endpoint(self):
        return ApiEndpoint(
            self.active, self.address.text().strip(), self.model.text().strip(), self.key.text().strip()
        )

    def load_preset(self, _index=None):
        if self.active is not None:
            self.save_profile()
        self.active = self.provider.currentData()
        self.settings.setValue(self.preference, self.active)
        preset = PROVIDERS[self.active]
        preset_model = getattr(preset, self.model_kind)
        group = self.profile_group()
        address = preset.base_url
        if self.active == "custom" and self.legacy_url and self.legacy_url != PROVIDERS["openai"].base_url:
            address = self.legacy_url
        elif preset.editable_address:
            address = self.settings.value(f"{group}/address", address, type=str)
        model = self.settings.value(f"{group}/model", preset_model, type=str) if preset_model else ""
        with QSignalBlocker(self.address):
            self.address.setText(address)
        self.address.setToolTip(address)
        self.address.setCursorPosition(0)
        self.address.setReadOnly(not preset.editable_address)
        self.model.setText(model)
        self.model.setCursorPosition(0)
        self.model.setReadOnly(not preset_model)
        self.model.setPlaceholderText("服务支持的模型名" if preset_model else "由服务自动选择")
        local = self.active in LOCAL_SPEECH
        self.address.setEnabled(not local)
        self.key.setEnabled(not local)
        self.model.setEnabled(not local)
        if local:
            self.model.setPlaceholderText("Whisper large-v2 日中" if self.active == "japanese_direct" else "Whisper small")
            self.key.setPlaceholderText("无需密钥")
        else:
            self.key.setPlaceholderText("保存在 Windows")
        self.load_key()

    def profile_group(self):
        return f"api/{self.role}/profiles/{self.active}"

    def change_key_address(self):
        target = self.current_key_target()
        if target != self.key_target:
            self.save_key()
            self.load_key()

    def current_key_target(self):
        if self.active in LOCAL_SPEECH:
            return None
        endpoint = self.endpoint()
        try:
            endpoint.validate_address(self.title)
        except ValueError:
            return None
        return credential_target(self.role, self.active, endpoint.base_url)

    def environment_key(self):
        address = self.address.text().strip().rstrip("/")
        preset = PROVIDERS[self.active]
        if self.active == "custom":
            return os.environ.get("OPENAI_API_KEY", "") if address == self.legacy_url else ""
        if address == preset.base_url:
            return os.environ.get(preset.key_env, "")
        return ""

    def load_key(self):
        self.key_target = self.current_key_target()
        self.key.setToolTip(self.key_help)
        key = ""
        if self.key_target in self.unsaved_keys:
            key = self.unsaved_keys[self.key_target]
        elif self.key_target is not None:
            try:
                key = read_key(self.key_target) or self.environment_key()
            except (OSError, UnicodeError):
                key = self.environment_key()
                self.report_key_error("读取")
        self.loaded_key = key.strip()
        self.key.setText(self.loaded_key)

    def save_key(self):
        target = self.key_target
        key = self.key.text().strip()
        if target is None or (key == self.loaded_key and target not in self.unsaved_keys):
            return
        try:
            store_key(target, key)
        except (OSError, ValueError):
            self.unsaved_keys[target] = key
            self.report_key_error("保存" if key else "删除")
        else:
            self.unsaved_keys.pop(target, None)
            self.loaded_key = key
            self.key.setToolTip(self.key_help)

    def report_key_error(self, action):
        message = f"{self.title}密钥{action}失败，请检查 Windows 凭据管理器。"
        self.key.setToolTip(message)
        self.cache_error.emit(message)

    def save_profile(self):
        self.save_key()
        group = self.profile_group()
        self.settings.setValue(self.preference, self.active)
        self.settings.setValue(f"{group}/model", self.model.text().strip())
        address = self.address.text().strip().rstrip("/")
        if self.key_target is not None or not address:
            self.settings.setValue(f"{group}/address", address)


class Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(154)
        self.setMaximumHeight(220)
        self.setAccessibleName("头显字幕预览")
        self.image = None
        self.placement = CaptionPosition()

    def caption_rect(self, panel):
        area = panel.adjusted(10, 10, -10, -10)
        aspect_ratio = self.image.width() / self.image.height()
        position = self.placement
        frame_width = min(area.width(), area.height() * 16 / 9)
        projected_width = frame_width * OVERLAY_WIDTH_METERS / position.distance
        width = min(projected_width, area.width() * 0.9, area.height() * aspect_ratio * 0.9)
        height = width / aspect_ratio
        x = (area.width() - width) / 2 * position.horizontal / (MAX_HORIZONTAL_CM / 100)
        y = (area.height() - height) / 2 * position.vertical / (MAX_VERTICAL_CM / 100)
        target = QRectF(0, 0, width, height)
        target.moveCenter(area.center() + QPointF(x, -y))
        return target

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        panel = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QColor("#273c52"))
        painter.setBrush(QColor("#152334"))
        painter.drawRoundedRect(panel, 9, 9)
        if self.image is None:
            painter.setPen(QColor("#c6d5e4"))
            painter.drawText(panel, Qt.AlignmentFlag.AlignCenter, "等待字幕")
        else:
            painter.drawImage(self.caption_rect(panel), self.image)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VR 实时字幕")
        self.resize(1010, 700)
        self.setMinimumSize(875, 665)
        self.setStyleSheet((ROOT / "style.qss").read_text(encoding="utf-8"))
        self.settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "VR Live Subtitles", "Desktop")
        self.overlay = SteamOverlay()
        self.worker = None
        self.closing = False
        self.caption_page = 0
        self.tasks = TranscriptionQueue(self, settings=self.settings)
        self.path = None
        self.media_probe = None
        self.probe_request = None
        self.file_detected = None
        self.subtitle_path = None
        self.timeline = Timeline()
        self.caption = None
        self.live_failed = False

        self.caption_timer = QTimer(self)
        self.caption_timer.setSingleShot(True)
        self.caption_timer.timeout.connect(lambda: self.display(None))
        self.overlay_timer = QTimer(self)
        self.overlay_timer.setInterval(500)
        self.overlay_timer.timeout.connect(self.check_vr)

        shell = QWidget(objectName="shell")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)
        self.setCentralWidget(shell)

        header = QFrame(objectName="header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(18, 13, 14, 13)
        title = QVBoxLayout()
        title.setSpacing(3)
        title.addWidget(label("VR 实时字幕", "brand"))
        title.addWidget(label("Windows · SteamVR", "muted"))
        header_layout.addLayout(title, 1)
        self.vr_button = button("连接 SteamVR", self.toggle_vr)
        header_layout.addWidget(self.vr_button)
        layout.addWidget(header)

        content = QHBoxLayout()
        content.setSpacing(14)
        self.tabs = QTabWidget(shell)
        self.tabs.addTab(self.scrollable_page(self.file_page()), "提前转录")
        self.tabs.addTab(self.scrollable_page(self.live_page()), "实时 API")
        self.tabs.addTab(self.scrollable_page(self.deo_page()), "DeoVR 同步")
        self.tabs.addTab(self.scrollable_page(self.tasks_page()), "转录任务")
        self.tabs.currentChanged.connect(self.change_mode)
        self.tabs.tabBar().ensurePolished()
        sidebar = QVBoxLayout()
        sidebar.setSpacing(0)
        sidebar.addSpacing(self.tabs.tabBar().sizeHint().height())
        sidebar.addWidget(self.preview_card(), 1)
        content.addWidget(self.tabs, 2)
        content.addLayout(sidebar, 1)
        layout.addLayout(content, 1)
        self.refresh_devices()

    @staticmethod
    def scrollable_page(page):
        scroll = QScrollArea(objectName="workspacePage")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def file_page(self):
        page = QWidget(objectName="filePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(13, 9, 13, 9)
        layout.setSpacing(8)
        layout.addWidget(label("媒体字幕", "heading"))
        self.file_name = label("尚未选择文件", "label", wrap=True)
        self.file_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.file_language_hint = label("", "muted")
        self.choose_button = button("选择音频或视频", self.choose_file)
        self.load_srt_button = button("加载 SRT", self.load_srt)
        self.import_folder_button = button("导入文件夹", self.import_folder)
        file_info = row(self.file_name, self.file_language_hint)
        file_info.setStretch(0, 1)
        layout.addLayout(file_info)
        file_actions = row(self.choose_button, self.load_srt_button, self.import_folder_button)
        file_actions.setStretch(0, 2)
        file_actions.setStretch(1, 1)
        file_actions.setStretch(2, 1)
        layout.addLayout(file_actions)

        self.media_preview = QStackedWidget(objectName="video")
        self.media_preview.setMinimumHeight(120)
        self.media_placeholder = label("媒体预览", "video_placeholder")
        self.media_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video = QVideoWidget()
        self.video.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.media_preview.addWidget(self.media_placeholder)
        self.media_preview.addWidget(self.video)
        self.media = QMediaPlayer(self)
        self.media_audio = QAudioOutput(self)
        self.media.setAudioOutput(self.media_audio)
        self.media.setVideoOutput(self.video)
        self.media.durationChanged.connect(self.update_duration)
        self.media.positionChanged.connect(self.update_position)
        self.media.playbackStateChanged.connect(self.playback_changed)
        self.media.hasVideoChanged.connect(lambda available: self.media_preview.setCurrentIndex(int(available)))
        self.media.errorOccurred.connect(lambda _error, detail: self.set_status(
            self.file_status, f"预览播放失败。仍可转录与导出字幕。{detail}", True
        ))
        layout.addWidget(self.media_preview, 1)
        self.play_button = button("播放预览", self.toggle_playback)
        self.play_button.setEnabled(False)
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName("播放进度")
        self.seek.setRange(0, 0)
        self.seek.sliderMoved.connect(self.media.setPosition)
        self.seek.actionTriggered.connect(self.seek_with_keyboard)
        self.time_label = label("00:00 / 00:00", "clock")
        transport = row(self.play_button, self.seek, self.time_label)
        transport.setStretch(1, 1)
        layout.addLayout(transport)

        self.file_status = label("选择媒体或加载已有字幕。", "status", wrap=True)
        self.file_progress = QProgressBar(textVisible=False)
        self.file_progress.setAccessibleName("转录进度")
        source_language = label("音轨语言", "label")
        self.offline_language = language_picker("本地转录音轨语言")
        set_language_choice(self.offline_language, self.settings.value("offline/language", "") or None)
        self.offline_language.currentIndexChanged.connect(
            lambda _index: self.settings.setValue("offline/language", self.offline_language.currentData() or "")
        )
        source_language.setBuddy(self.offline_language)
        audio_options = row(source_language, self.offline_language)
        audio_options.setStretch(1, 1)
        self.offline_model = offline_model_picker("提前转录模型")
        saved_model = self.settings.value("offline/model", "auto", type=str)
        self.offline_model.setCurrentIndex(max(0, self.offline_model.findData(saved_model)))
        self.offline_model.currentIndexChanged.connect(
            lambda: self.settings.setValue("offline/model", self.offline_model.currentData())
        )
        model_label = label("转录模型", "label")
        model_label.setBuddy(self.offline_model)
        model_options = row(model_label, self.offline_model)
        model_options.setStretch(1, 1)
        self.start_file = button("加入转录任务", self.transcribe_file, primary=True)
        self.start_file.setEnabled(False)
        self.export_button = button("导出 SRT", self.export_srt)
        self.export_button.setEnabled(False)
        layout.addWidget(self.file_status)
        layout.addWidget(self.file_progress)
        layout.addLayout(audio_options)
        layout.addLayout(model_options)
        layout.addLayout(row(self.start_file, self.export_button))
        return page

    def live_page(self):
        page = QWidget(objectName="livePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(13, 9, 13, 9)
        layout.setSpacing(6)
        layout.addWidget(label("语音片段发给识别服务，识别后的文字发给翻译服务。", "muted", wrap=True))
        self.devices = QComboBox()
        self.devices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.devices.setMinimumContentsLength(19)
        self.refresh_button = button("刷新设备", self.refresh_devices)
        device_label = label("播放设备", "label")
        device_label.setBuddy(self.devices)
        device_row = row(device_label, self.devices, self.refresh_button)
        device_row.setStretch(1, 1)
        layout.addLayout(device_row)
        legacy_url = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
        initial = "siliconflow"
        if legacy_url:
            initial = "openai" if legacy_url == PROVIDERS["openai"].base_url else "custom"
        elif not os.environ.get("SILICONFLOW_API_KEY"):
            if os.environ.get("DASHSCOPE_API_KEY"):
                initial = "dashscope"
            elif os.environ.get("DEEPSEEK_API_KEY"):
                initial = "deepseek"
            elif os.environ.get("OPENAI_API_KEY"):
                initial = "openai"
        self.speech_service = ServiceEditor("语音识别", "speech_model", initial, legacy_url, self.settings)
        self.translation_service = ServiceEditor("字幕翻译", "translation_model", initial, legacy_url, self.settings)
        services = row(self.speech_service, self.translation_service)
        services.setStretch(0, 1)
        services.setStretch(1, 1)
        layout.addLayout(services)
        self.live_language = language_picker("实时字幕来源语言")
        self.live_direct = False
        set_language_choice(self.live_language, self.settings.value("api/source_language", "") or None)
        source_label = label("来源语言", "label")
        source_label.setBuddy(self.live_language)
        language_row = row(source_label, self.live_language)
        language_row.setStretch(1, 1)
        layout.addLayout(language_row)
        self.live_language_hint = label("", "muted", wrap=True)
        layout.addWidget(self.live_language_hint)
        self.live_language.currentIndexChanged.connect(self.update_live_language)
        self.speech_service.provider.currentIndexChanged.connect(self.update_live_language)
        self.update_live_language()
        layout.addStretch()
        self.audio_level = QProgressBar(textVisible=False)
        self.audio_level.setAccessibleName("回采音量")
        self.live_status = label("配置 API 后开始监听。", "status", wrap=True)
        for service in (self.speech_service, self.translation_service):
            service.cache_error.connect(self.key_cache_error)
        layout.addWidget(self.live_status)
        layout.addWidget(self.audio_level)
        self.start_live = button("开始实时翻译", self.translate_live, primary=True)
        layout.addWidget(self.start_live)
        return page

    def deo_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(13, 9, 13, 9)
        layout.setSpacing(12)
        layout.addWidget(label("跟随 DeoVR 播放", "heading"))
        layout.addWidget(label("在同一台电脑的 DeoVR 设置中启用 Enable remote control，再在 DeoVR 打开视频。", "muted", wrap=True))
        self.deo_client = DeoVRClient(self)
        self.deo_playback = None
        self.deo_media = None
        self.deo_source = None
        self.deo_timeline = Timeline()
        self.deo_next_lookup = 0.0
        self.deo_timer = QTimer(self, interval=80)
        self.deo_timer.timeout.connect(self.update_deo_caption)
        self.deo_client.playback_changed.connect(self.set_deo_playback)
        self.deo_client.status_changed.connect(self.set_deo_connection)
        self.deo_connect = button("连接 DeoVR", self.toggle_deo)
        self.deo_load_button = button("手动加载 SRT", self.load_deo_srt)
        self.deo_load_button.setEnabled(False)
        layout.addLayout(row(self.deo_connect, self.deo_load_button))
        self.deo_connection = label("DeoVR 未连接", "status", wrap=True)
        self.deo_title = label("等待视频", "label", wrap=True)
        self.deo_clock = label("—", "clock")
        self.deo_subtitle_status = label("本地视频会自动查找同名 SRT。", "muted", wrap=True)
        for widget in (self.deo_connection, self.deo_title, self.deo_clock, self.deo_subtitle_status):
            layout.addWidget(widget)
        layout.addStretch()
        return page

    def tasks_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(13, 9, 13, 9)
        layout.setSpacing(9)
        layout.addWidget(label("本地转录任务", "heading"))
        self.task_count = label("最多同时转录 2 个视频。", "muted", wrap=True)
        layout.addWidget(self.task_count)
        self.task_rows = {}
        self.task_table = QTableWidget(0, 4)
        self.task_table.setHorizontalHeaderLabels(["媒体文件", "状态", "进度", "来源语言"])
        header = self.task_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.task_table.setColumnWidth(2, 104)
        self.task_table.verticalHeader().hide()
        self.task_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.task_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.task_table.setAlternatingRowColors(True)
        self.task_table.itemSelectionChanged.connect(self.update_task_actions)
        self.task_table.cellDoubleClicked.connect(lambda *_: self.open_task_media())
        layout.addWidget(self.task_table, 1)
        self.task_detail = label("选择任务查看详情。", "muted", wrap=True)
        layout.addWidget(self.task_detail)
        self.task_pause = button("暂停任务", self.toggle_task_pause)
        self.task_cancel = button("取消任务", self.cancel_task)
        self.task_open = button("打开媒体", self.open_task_media)
        self.task_delete = button("删除记录", self.delete_task)
        self.task_delete.setToolTip("删除所选任务记录，视频和 SRT 文件仍保存在原处。")
        self.task_regenerate = button("重新生成", self.regenerate_task)
        self.task_language = language_picker("选中任务的来源语言")
        self.task_model = offline_model_picker("重新生成时使用的模型")
        self.task_language_record = None
        self.task_language.currentIndexChanged.connect(self.change_task_language)
        for action in (self.task_pause, self.task_cancel, self.task_open, self.task_delete, self.task_regenerate, self.task_language):
            action.setEnabled(False)
        layout.addLayout(row(self.task_pause, self.task_cancel, self.task_open))
        language_label = label("来源语言", "label")
        language_label.setBuddy(self.task_language)
        layout.addLayout(row(language_label, self.task_language, self.task_regenerate, self.task_delete))
        model_label = label("重生成模型", "label")
        model_label.setBuddy(self.task_model)
        layout.addLayout(row(model_label, self.task_model))
        self.tasks.added.connect(self.task_added)
        self.tasks.removed.connect(self.task_removed)
        self.tasks.changed.connect(self.task_changed)
        self.tasks.completed.connect(self.offline_completed)
        self.tasks.idle.connect(self.finish_close)
        for task in self.tasks.tasks:
            self.task_added(task)
        return page

    def preview_card(self):
        card = QFrame(objectName="card")
        card.setMinimumWidth(315)
        card.setMaximumWidth(430)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(9)
        layout.addWidget(label("头显字幕预览", "heading"))
        self.vr_status = label("SteamVR 未连接", "status", wrap=True)
        layout.addWidget(self.vr_status)
        self.preview = Preview()
        layout.addWidget(self.preview, 1)

        self.position_mode = QComboBox()
        self.position_mode.setAccessibleName("字幕位置模式")
        self.position_mode.addItem("跟随头部", "head")
        self.position_mode.addItem("固定在 VR 空间", "space")
        saved_mode = self.settings.value("overlay/mode", "head")
        self.position_mode.setCurrentIndex(max(0, self.position_mode.findData(saved_mode)))
        self.position_mode.currentIndexChanged.connect(self.change_caption_mode)
        self.recenter_button = button("重新定位", self.recenter_caption)
        self.recenter_button.setToolTip("将固定字幕移到当前头显视野")
        self.recenter_button.setEnabled(False)
        mode_row = row(self.position_mode, self.recenter_button)
        mode_row.setStretch(0, 1)
        layout.addLayout(mode_row)

        sliders = QGridLayout()
        sliders.setContentsMargins(0, 0, 0, 0)
        sliders.setHorizontalSpacing(9)
        sliders.setVerticalSpacing(6)
        sliders.setColumnStretch(1, 1)
        self.horizontal_slider = self.caption_slider(
            sliders, 0, "左右", "horizontal", -MAX_HORIZONTAL_CM, MAX_HORIZONTAL_CM, 0, "cm"
        )
        self.height_slider = self.caption_slider(
            sliders, 1, "高低", "vertical", -MAX_VERTICAL_CM, MAX_VERTICAL_CM, -35, "cm"
        )
        self.distance_slider = self.caption_slider(sliders, 2, "远近", "distance", 100, 300, 155, "cm")
        self.transparency_slider = self.caption_slider(sliders, 3, "背景透明度", "transparency", 0, 100, 10, "%")
        for slider in (self.horizontal_slider, self.height_slider, self.distance_slider):
            slider.valueChanged.connect(self.update_caption_position)
        self.transparency_slider.valueChanged.connect(self.render_caption)
        layout.addLayout(sliders)
        self.preview.placement = self.caption_position()

        self.bilingual = QCheckBox("同时显示原文")
        self.bilingual.toggled.connect(self.render_caption)
        actions = row(self.bilingual, button("显示测试字幕", self.test_caption))
        actions.setStretch(0, 1)
        layout.addLayout(actions)
        self.subtitle_text = label("", "status", wrap=True)
        self.subtitle_text.ensurePolished()
        self.subtitle_text.setFixedHeight(self.subtitle_text.fontMetrics().lineSpacing() * 2 + 2)
        self.subtitle_text.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.subtitle_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.subtitle_text)
        layout.addStretch()
        return card

    def caption_slider(self, grid, index, name, setting, minimum, maximum, default, unit):
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setAccessibleName(name)
        slider.setRange(minimum, maximum)
        key = f"overlay/{setting}"
        slider.setValue(self.settings.value(key, default, type=int))
        title = label(name, "label")
        title.setBuddy(slider)
        readout = label(f"{slider.value()} {unit}", "muted")
        readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        readout.setMinimumWidth(51)
        grid.addWidget(title, index, 0)
        grid.addWidget(slider, index, 1)
        grid.addWidget(readout, index, 2)
        slider.valueChanged.connect(lambda value: readout.setText(f"{value} {unit}"))
        slider.valueChanged.connect(lambda value: self.settings.setValue(key, value))
        return slider

    def refresh_devices(self):
        selected = self.devices.currentText()
        self.devices.clear()
        try:
            for index, name in playback_devices():
                self.devices.addItem(name, index)
            self.devices.setCurrentIndex(max(0, self.devices.findText(selected)))
        except Exception as exc:
            self.set_status(self.live_status, f"读取播放设备失败。{exc}", True)

    def change_mode(self, index):
        if index == 3:
            return
        self.caption_page = index
        self.caption_timer.stop()
        self.display(None)
        if index != 0:
            self.media.pause()
        if index == 0:
            self.update_position(self.media.position())
        elif index == 2:
            self.update_deo_caption()

    def choose_file(self):
        current = self.path or self.subtitle_path
        path, _ = QFileDialog.getOpenFileName(self, "选择音频或视频", str(current.parent) if current else "",
            "音频与视频 (*.wav *.mp3 *.m4a *.flac *.ogg *.aac *.opus *.mp4 *.mkv *.mov *.webm *.avi *.wmv);;所有文件 (*)")
        if not path:
            return
        self.open_media(Path(path))

    def open_media(self, selected, task=None):
        new_media = self.path != selected
        if self.path is not None and self.path != selected:
            self.subtitle_path = None
            self.timeline = Timeline()
        self.path = selected
        if new_media or (task and task.detected_language):
            self.file_detected = task.detected_language if task else None
            self.probe_request = None if self.file_detected else selected
            if self.media_probe:
                self.media_probe.cancel.set()
            self.file_language_hint.setText(
                f"识别为{language_name(self.file_detected)}" if self.file_detected else "正在识别语言…"
            )
            self.start_media_probe()
        if task and task.unsaved_timeline:
            self.subtitle_path = None
            self.timeline = task.unsaved_timeline
        elif task and task.saved_path:
            try:
                self.timeline = Timeline.read_srt(task.saved_path)
                self.subtitle_path = task.saved_path
            except (OSError, ValueError):
                self.subtitle_path = None
                self.timeline = Timeline()
        sidecar_error = self.load_sidecar() if not self.timeline.cues else ""
        self.file_name.setText(self.path.name)
        self.file_name.setToolTip(str(self.path))
        self.media_placeholder.setText("音轨播放预览")
        self.file_progress.setValue(100 if self.timeline.cues else 0)
        self.export_button.setEnabled(bool(self.timeline.cues))
        self.start_file.setEnabled(True)
        self.play_button.setEnabled(True)
        self.display(None)
        self.media.setSource(QUrl.fromLocalFile(str(selected)))
        if sidecar_error:
            self.set_status(self.file_status, sidecar_error, True)
        elif self.subtitle_path:
            self.report_loaded_subtitles()
        else:
            message = "可播放预览或导出 SRT。" if self.timeline.cues else "可加载 SRT 或加入转录任务。"
            self.set_status(self.file_status, message)
        self.update_position(self.media.position())

    def start_media_probe(self):
        if self.media_probe or self.probe_request is None or self.closing:
            return
        probe = self.media_probe = LanguageProbe(self.probe_request, self)
        self.probe_request = None
        probe.detected.connect(self.media_language_detected)
        probe.finished.connect(self.finish_media_probe)
        probe.start()

    def media_language_detected(self, path, code):
        if path == self.path and code:
            self.file_detected = code
            self.file_language_hint.setText(f"识别为{language_name(code)}")
        elif path == self.path and self.file_detected is None:
            self.file_language_hint.setText("未识别语言")

    def finish_media_probe(self):
        self.media_probe.deleteLater()
        self.media_probe = None
        self.start_media_probe()
        self.finish_close()

    def load_sidecar(self):
        try:
            result = Timeline.find_beside(self.path)
        except ValueError as exc:
            return str(exc)
        if result:
            self.subtitle_path, self.timeline = result
        return ""

    def load_srt(self):
        current = self.subtitle_path or self.path
        path, _ = QFileDialog.getOpenFileName(
            self, "加载已有字幕", str(current.parent) if current else "", "SubRip 字幕 (*.srt)"
        )
        if not path:
            return
        selected = Path(path)
        try:
            timeline = Timeline.read_srt(selected)
        except (OSError, ValueError) as exc:
            self.set_status(self.file_status, f"加载字幕失败。{exc}", True)
            return
        self.subtitle_path = selected
        self.timeline = timeline
        self.file_progress.setValue(100)
        self.export_button.setEnabled(self.path is not None)
        self.report_loaded_subtitles()
        self.update_position(self.media.position())

    def report_loaded_subtitles(self):
        next_step = "点击「播放预览」同步显示。" if self.path else "请选择对应的音频或视频。"
        self.set_status(self.file_status, f"已加载 {self.subtitle_path.name} · {len(self.timeline.cues)} 条。{next_step}")

    def transcribe_file(self):
        if self.path:
            self.queue_media([self.path], detected={self.path: self.file_detected})

    def import_folder(self):
        selected = QFileDialog.getExistingDirectory(
            self, "选择视频文件夹", str(self.path.parent) if self.path else ""
        )
        if not selected:
            return
        dialog = FolderImportDialog(Path(selected), self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.queue_media(dialog.selected_paths(), choices=dialog.selected_languages(), detected=dialog.detected)
        finally:
            dialog.deleteLater()

    def queue_media(self, files, *, choices=None, detected=None):
        created = self.tasks.enqueue(
            files, self.bilingual.isChecked(), self.offline_language.currentData(), choices=choices, detected=detected,
            profile=self.offline_model.currentData(),
        )
        self.tabs.setCurrentIndex(3)
        if created:
            self.task_table.selectRow(self.task_rows[created[0]])
        else:
            self.task_detail.setText("这些文件已有进行中的任务。")

    def task_added(self, task):
        index = self.task_table.rowCount()
        self.task_rows[task] = index
        self.task_table.insertRow(index)
        name = QTableWidgetItem(task.path.name)
        name.setToolTip(str(task.path))
        self.task_table.setItem(index, 0, name)
        self.task_table.setItem(index, 1, QTableWidgetItem())
        progress = QProgressBar(objectName="taskProgress")
        progress.setValue(0)
        progress.setAccessibleName(f"{task.path.name} 转录进度")
        self.task_table.setCellWidget(index, 2, progress)
        self.task_table.setItem(index, 3, QTableWidgetItem())
        self.task_changed(task)

    def task_removed(self, task):
        index = self.task_rows.pop(task)
        with QSignalBlocker(self.task_table):
            self.task_table.removeRow(index)
            for other, row_index in self.task_rows.items():
                if row_index > index:
                    self.task_rows[other] = row_index - 1
        if self.tasks.tasks:
            self.task_table.selectRow(min(index, len(self.tasks.tasks) - 1))
        self.update_task_count()
        self.update_task_actions()

    def task_changed(self, task):
        index = self.task_rows[task]
        state = self.task_table.item(index, 1)
        state.setText(STATUS_LABELS[task.status])
        state.setToolTip(task.detail)
        progress = self.task_table.cellWidget(index, 2)
        progress.setValue(task.progress)
        source = self.task_table.item(index, 3)
        if task.language:
            source.setText(f"手动 · {language_name(task.language)}")
        elif task.detected_language:
            source.setText(f"自动 · {language_name(task.detected_language)}")
        else:
            source.setText("自动 · 未识别" if task.status in FINISHED else "自动 · 待识别")
        self.update_task_count()
        if task.path == self.path and task.detected_language and not self.file_detected:
            self.media_language_detected(task.path, task.detected_language)
        if task.path == self.path and task.status != "completed":
            self.file_progress.setValue(task.progress)
            info = task.detail if task.status in {"running", "failed"} and task.detail else STATUS_LABELS[task.status]
            self.set_status(self.file_status, info, task.status == "failed")
        self.update_task_actions()

    def update_task_count(self):
        active = sum(item.worker is not None for item in self.tasks.tasks)
        waiting = sum(item.status == "waiting" for item in self.tasks.tasks)
        self.task_count.setText(f"共 {len(self.tasks.tasks)} 项 · 处理中 {active} · 排队 {waiting}")

    def current_task(self):
        index = self.task_table.currentRow()
        return self.tasks.tasks[index] if 0 <= index < len(self.tasks.tasks) else None

    def update_task_actions(self):
        task = self.current_task()
        status = task.status if task else ""
        self.task_pause.setEnabled(status in {"waiting", "running", "paused", "pausing"})
        self.task_pause.setText("继续任务" if status in {"paused", "pausing"} else "暂停任务")
        self.task_cancel.setEnabled(bool(task and status not in FINISHED and status != "cancelling"))
        self.task_open.setEnabled(bool(task and self.tabs.isTabEnabled(0)))
        history = bool(task and status in FINISHED and task.worker is None)
        self.task_delete.setEnabled(history)
        self.task_regenerate.setEnabled(history)
        self.task_model.setEnabled(history)
        self.task_language.setEnabled(bool(task and (history or (task.worker is None and status in {"waiting", "paused"}))))
        with QSignalBlocker(self.task_language):
            detected = task.detected_language if task else None
            self.task_language.setItemText(0, f"自动 · {language_name(detected)}" if detected else "自动识别")
            if task is not self.task_language_record:
                set_language_choice(self.task_language, task.language if task else None)
                profile = task.profile if task else "auto"
                self.task_model.setCurrentIndex(max(0, self.task_model.findData(profile)))
                self.task_language_record = task
        if task:
            model = OFFLINE_PROFILES.get(task.used_profile or task.profile, OFFLINE_PROFILES["standard"])
            self.task_detail.setText(f"{model} · {task.detail or STATUS_LABELS[status]}")
        else:
            self.task_detail.setText("选择任务查看详情。")

    def change_task_language(self):
        if task := self.current_task():
            self.tasks.set_language(task, self.task_language.currentData())

    def delete_task(self):
        if task := self.current_task():
            self.tasks.remove(task)

    def regenerate_task(self):
        if task := self.current_task():
            if not task.path.is_file():
                self.task_detail.setText("找不到原媒体，无法重新生成。")
                return
            created = self.tasks.regenerate(task, self.task_language.currentData(), self.task_model.currentData())
            if created:
                self.task_table.selectRow(self.task_rows[created[0]])
            else:
                self.task_detail.setText("这个文件已有进行中的任务。")

    def toggle_task_pause(self):
        task = self.current_task()
        if task:
            if task.status in {"paused", "pausing"}:
                self.tasks.resume(task)
            else:
                self.tasks.pause(task)

    def cancel_task(self):
        task = self.current_task()
        if task:
            self.tasks.cancel(task)

    def open_task_media(self):
        task = self.current_task()
        if task and self.tabs.isTabEnabled(0):
            self.open_media(task.path, task)
            self.tabs.setCurrentIndex(0)

    def offline_completed(self, task, timeline):
        if self.path == task.path:
            self.timeline = timeline
            self.subtitle_path = task.saved_path
            self.set_status(self.file_status, task.detail, bool(task.unsaved_timeline))
            self.export_button.setEnabled(bool(timeline.cues))
            self.update_position(self.media.position())
        if task.saved_path and self.deo_playback and local_media_path(self.deo_playback.path) == task.path:
            self.set_deo_subtitles(task.saved_path, timeline)
            self.update_deo_caption()

    def export_srt(self):
        suggested = str(self.path.with_suffix(".zh.srt"))
        target, _ = QFileDialog.getSaveFileName(self, "导出字幕", suggested, "SubRip 字幕 (*.srt)")
        if target:
            path = Path(target)
            if not path.suffix:
                path = path.with_suffix(".srt")
            try:
                self.timeline.write_srt(path, self.bilingual.isChecked())
                self.set_status(self.file_status, f"已导出 {path.name}")
            except OSError as exc:
                self.set_status(self.file_status, f"导出失败。{exc}", True)

    def toggle_playback(self):
        if self.media.isPlaying():
            self.media.pause()
        else:
            if self.path and not self.timeline.cues:
                sidecar_error = self.load_sidecar()
                if self.subtitle_path:
                    self.file_progress.setValue(100)
                    self.export_button.setEnabled(True)
                    self.report_loaded_subtitles()
                    self.update_position(self.media.position())
                elif sidecar_error:
                    self.set_status(self.file_status, sidecar_error, True)
            self.media.play()

    def playback_changed(self, state):
        self.play_button.setText("暂停预览" if state == QMediaPlayer.PlaybackState.PlayingState else "播放预览")
        self.update_position(self.media.position())

    def update_duration(self, duration):
        self.seek.setRange(0, duration)
        self.update_position(self.media.position())

    def update_position(self, position):
        if not self.seek.isSliderDown():
            self.seek.setValue(position)
        self.time_label.setText(f"{clock(position)} / {clock(self.media.duration())}")
        if self.caption_page == 0:
            self.caption_timer.stop()
            cue = self.timeline.at(position)
            self.display((cue.translated, cue.original) if cue else None)

    def seek_with_keyboard(self, _action):
        if not self.seek.isSliderDown():
            self.media.setPosition(self.seek.sliderPosition())

    def toggle_deo(self):
        if self.deo_client.requested:
            self.deo_client.stop()
        else:
            self.deo_client.start()

    def set_deo_connection(self, message, failed):
        active = self.deo_client.requested
        self.deo_connect.setText("断开 DeoVR" if active else "连接 DeoVR")
        self.set_status(self.deo_connection, message, failed)
        if active:
            self.deo_timer.start()
        else:
            self.deo_timer.stop()
            self.deo_media = None
            self.deo_source = None
            self.deo_timeline = Timeline()

    def set_deo_playback(self, playback):
        self.deo_playback = playback
        if playback and playback.path != self.deo_media:
            self.deo_media = playback.path
            self.deo_source = None
            self.deo_timeline = Timeline()
            self.deo_next_lookup = 0.0
        self.update_deo_caption()

    def set_deo_subtitles(self, path, timeline):
        self.deo_source = path
        self.deo_timeline = timeline
        self.deo_subtitle_status.setText(f"已加载 {path.name} · {len(timeline.cues)} 条")

    def load_deo_srt(self):
        playing = self.deo_playback
        if not playing:
            return
        media = local_media_path(playing.path)
        initial = self.deo_source or media
        path, _ = QFileDialog.getOpenFileName(
            self, "加载 DeoVR 字幕", str(initial.parent) if initial else "", "SubRip 字幕 (*.srt)"
        )
        if not path or not self.deo_playback or self.deo_playback.path != playing.path:
            return
        selected = Path(path)
        try:
            timeline = Timeline.read_srt(selected)
        except (OSError, ValueError) as exc:
            self.set_status(self.deo_connection, f"加载字幕失败。{exc}", True)
            return
        self.set_status(self.deo_connection, "DeoVR 已连接。")
        self.set_deo_subtitles(selected, timeline)
        self.update_deo_caption()

    def update_deo_caption(self):
        if self.caption_page != 2:
            return
        playing = self.deo_playback
        now = time.monotonic()
        if not playing or now - playing.received_at > POSITION_TIMEOUT:
            self.deo_load_button.setEnabled(False)
            self.deo_title.setText("等待视频")
            self.deo_clock.setText("—")
            self.deo_subtitle_status.setText("在 DeoVR 打开视频后开始同步。")
            if not self.caption_timer.isActive():
                self.display(None)
            return
        self.deo_load_button.setEnabled(True)
        media = local_media_path(playing.path)
        title = media.name if media else QUrl(playing.path).fileName() or "当前视频"
        self.deo_title.setText(title)
        position = playing.position_ms(now)
        state = "播放中" if playing.playing else "已暂停"
        self.deo_clock.setText(f"{state} · {clock(position)} / {clock(round(playing.duration * 1000))}")
        if self.deo_source:
            self.deo_subtitle_status.setText(f"已加载 {self.deo_source.name} · {len(self.deo_timeline.cues)} 条")
        elif now >= self.deo_next_lookup:
            self.deo_next_lookup = now + 1.5
            self.find_deo_subtitles(media)
        cue = self.deo_timeline.at(position)
        self.display((cue.translated, cue.original) if cue else None)

    def find_deo_subtitles(self, media):
        try:
            result = Timeline.find_beside(media) if media else None
        except ValueError as exc:
            self.deo_subtitle_status.setText(str(exc))
            return
        if result:
            self.set_deo_subtitles(*result)
        else:
            tip = "等待同名 SRT，也可以手动加载。" if media else "可以为当前视频手动加载 SRT。"
            self.deo_subtitle_status.setText(tip)

    def api_config(self):
        speech = self.speech_service.endpoint()
        translation = self.translation_service.endpoint()
        if speech.provider == translation.provider and speech.base_url.rstrip("/") == translation.base_url.rstrip("/"):
            speech = replace(speech, key=speech.key or translation.key)
            translation = replace(translation, key=translation.key or speech.key)
        return ApiConfig(speech, translation)

    def key_cache_error(self, message):
        self.set_status(self.live_status, message, True)

    def update_live_language(self):
        provider = self.speech_service.active
        direct = provider == "japanese_direct"
        if direct != self.live_direct:
            with QSignalBlocker(self.live_language):
                saved = self.settings.value("api/source_language", "") or None
                set_language_choice(self.live_language, "ja" if direct else saved)
            self.live_direct = direct
        self.live_language.setEnabled(not direct)
        self.translation_service.setEnabled(not direct and self.worker is None)
        language = self.live_language.currentData()
        if not direct:
            self.settings.setValue("api/source_language", language or "")
        if self.worker:
            self.worker.language = language
        if direct:
            self.live_language_hint.setText("本机日语直译中文字幕，无需 API 密钥。")
        elif language and provider in {"deepseek", "siliconflow"}:
            self.live_language_hint.setText(f"{PROVIDERS[provider].name} 语音识别仍为自动，所选语言用于字幕翻译。")
        elif provider == "local":
            self.live_language_hint.setText("语音在本机识别，只有识别出的文字会发给翻译服务。")
        else:
            self.live_language_hint.setText("两步选择同一服务和地址时，密钥可只填一次。")

    def translate_live(self):
        if self.worker:
            self.stop_worker(self.start_live, self.live_status)
            return
        if not self.devices.count():
            self.set_status(self.live_status, "请先刷新并选择播放设备。", True)
            return
        try:
            config = self.api_config()
        except ValueError as exc:
            self.set_status(self.live_status, str(exc), True)
            return
        self.speech_service.save_profile()
        self.translation_service.save_profile()
        self.caption_timer.stop()
        self.display(None)
        self.live_failed = False
        for widget in (self.speech_service, self.translation_service, self.devices, self.refresh_button):
            widget.setEnabled(False)
        self.tabs.setTabEnabled(0, False)
        self.tabs.setTabEnabled(2, False)
        self.update_task_actions()
        self.start_live.setText("停止实时翻译")
        self.set_status(self.live_status, "正在打开播放设备")
        self.worker = LiveWorker(self.devices.currentData(), config, self, language=self.live_language.currentData())
        self.worker.status.connect(self.live_state)
        self.worker.subtitle.connect(self.live_subtitle)
        self.worker.level.connect(self.show_level)
        self.worker.failed.connect(self.live_error)
        self.worker.finished.connect(self.live_finished)
        self.worker.start()

    def live_state(self, message):
        if self.worker and not self.worker.cancel.is_set():
            self.set_status(self.live_status, message)

    def live_subtitle(self, original, translated, delay):
        if self.worker and not self.worker.cancel.is_set():
            self.display((translated, original))
            self.caption_timer.start(6500)
            self.subtitle_text.setToolTip(f"最近一段语音到字幕显示 · 约 {delay:.1f} 秒")

    def show_level(self, level):
        self.audio_level.setValue(round(100 * min(1, level ** 0.5)))

    def live_error(self, message):
        self.live_failed = True
        self.set_status(self.live_status, message, True)

    def live_finished(self):
        self.caption_timer.stop()
        self.display(None)
        self.audio_level.setValue(0)
        if not self.live_failed:
            self.set_status(self.live_status, "实时翻译已停止。")
        for widget in (self.speech_service, self.translation_service, self.devices, self.refresh_button, self.start_live):
            widget.setEnabled(True)
        self.tabs.setTabEnabled(0, True)
        self.tabs.setTabEnabled(2, True)
        self.update_task_actions()
        self.start_live.setText("开始实时翻译")
        self.release_worker()
        self.update_live_language()

    def stop_worker(self, action, status):
        self.worker.cancel.set()
        action.setEnabled(False)
        self.set_status(status, "正在停止")

    def release_worker(self):
        self.worker.deleteLater()
        self.worker = None
        self.finish_close()

    def finish_close(self):
        if self.closing and not self.worker and not self.media_probe and not self.tasks.has_active_workers():
            QTimer.singleShot(0, self.close)

    def toggle_vr(self):
        if self.overlay.handle is not None:
            self.disconnect_vr("SteamVR 已断开")
            return
        try:
            self.overlay.connect()
        except Exception as exc:
            self.set_status(self.vr_status, f"连接失败。请确认头显与 SteamVR 已就绪。{exc}", True)
        else:
            self.vr_button.setText("断开 SteamVR")
            self.overlay_timer.start()
            self.update_caption_position()

    def disconnect_vr(self, message, error=False):
        try:
            self.overlay.disconnect()
        except Exception:
            pass
        self.overlay_timer.stop()
        self.vr_button.setText("连接 SteamVR")
        self.recenter_button.setEnabled(False)
        self.set_status(self.vr_status, message, error)

    def check_vr(self):
        try:
            active = self.overlay.active()
        except Exception:
            active = False
        if not active:
            self.disconnect_vr("SteamVR 已退出")
        elif self.fixed_caption() and self.overlay.space_anchor is None:
            self.apply_caption_position()

    def fixed_caption(self):
        return self.position_mode.currentData() == "space"

    def caption_position(self):
        return CaptionPosition(
            self.horizontal_slider.value() / 100,
            self.height_slider.value() / 100,
            self.distance_slider.value() / 100,
        )

    def change_caption_mode(self):
        self.settings.setValue("overlay/mode", self.position_mode.currentData())
        self.update_caption_position()

    def recenter_caption(self):
        self.apply_caption_position(recenter=True)

    def update_caption_position(self):
        self.preview.placement = self.caption_position()
        self.preview.update()
        self.recenter_button.setEnabled(self.fixed_caption() and self.overlay.handle is not None)
        self.apply_caption_position()

    def apply_caption_position(self, recenter=False):
        if self.overlay.handle is None:
            return
        fixed = self.fixed_caption()
        try:
            self.overlay.position(self.preview.placement, fixed=fixed, recenter=recenter)
        except HeadsetTrackingUnavailable:
            if self.overlay.space_anchor is None:
                self.set_status(self.vr_status, "等待头显定位后固定字幕。")
                self.push_caption_texture()
            else:
                self.set_status(self.vr_status, "头显定位暂不可用，当前固定点已保留。", True)
        except Exception as exc:
            self.disconnect_vr(f"无法调整头显字幕。{exc}", True)
        else:
            self.set_status(self.vr_status, f"SteamVR 已连接 · {self.position_mode.currentText()}")
            if not self.overlay.visible:
                self.push_caption_texture()

    def test_caption(self):
        self.display(SAMPLE)
        self.caption_timer.start(12000)

    def display(self, caption):
        if caption != self.caption:
            self.caption = caption
            self.render_caption()

    def render_caption(self):
        if self.caption:
            translated, original = self.caption
            original = original if self.bilingual.isChecked() else ""
            self.preview.image = caption_image(translated, original, self.transparency_slider.value())
            self.subtitle_text.setText(f"{translated}\n{original}".rstrip())
        else:
            self.preview.image = None
            self.subtitle_text.clear()
        self.subtitle_text.setToolTip(self.subtitle_text.text())
        self.preview.update()
        self.push_caption_texture()

    def push_caption_texture(self):
        try:
            if self.preview.image is None or (self.fixed_caption() and self.overlay.space_anchor is None):
                self.overlay.hide()
            else:
                self.overlay.show(self.preview.image)
        except Exception as exc:
            self.disconnect_vr(f"无法显示头显字幕。{exc}", True)

    @staticmethod
    def set_status(widget, message, error=False):
        widget.setText(message)
        role = "error" if error else "status"
        if widget.objectName() != role:
            widget.setObjectName(role)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def closeEvent(self, event):
        self.media.stop()
        self.tasks.shutdown()
        if self.media_probe:
            self.media_probe.cancel.set()
        if self.worker or self.media_probe or self.tasks.has_active_workers():
            event.ignore()
            self.closing = True
            self.setEnabled(False)
            if self.worker:
                self.worker.cancel.set()
            return
        self.disconnect_vr("SteamVR 已断开")
        self.deo_client.stop()
        self.speech_service.save_profile()
        self.translation_service.save_profile()
        self.settings.sync()
        event.accept()


def clock(milliseconds):
    minutes, seconds = divmod(milliseconds // 1000, 60)
    return f"{minutes:02}:{seconds:02}"


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("VR 实时字幕")
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
