import os
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QRectF, QSettings, QSignalBlocker, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QProgressBar, QPushButton, QSlider, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from api_services import ApiConfig, ApiEndpoint, PROVIDERS
from credentials import credential_target, read_key, store_key
from live import playback_devices
from overlay import CaptionPosition, HeadsetTrackingUnavailable, SteamOverlay, caption_image
from subtitles import Timeline
from workers import FileWorker, LiveWorker


ROOT = Path(__file__).resolve().parent
SAMPLE = ("我们在下一道门会合。", "Meet me at the next door.")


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
        self.load_key()

    def profile_group(self):
        return f"api/{self.role}/profiles/{self.active}"

    def change_key_address(self):
        target = self.current_key_target()
        if target != self.key_target:
            self.save_key()
            self.load_key()

    def current_key_target(self):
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
        self.setMinimumHeight(145)
        self.setAccessibleName("头显字幕预览")
        self.image = None
        self.placement = CaptionPosition()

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
            position = self.placement
            scale = panel.width() / position.distance
            width = 1.10 * scale
            height = width / 4
            x = panel.center().x() + 0.61 * scale * position.horizontal
            y = panel.center().y() - 0.61 * scale * position.vertical
            painter.setClipRect(panel.adjusted(4, 4, -4, -4))
            painter.drawImage(QRectF(x - width / 2, y - height / 2, width, height), self.image)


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
        self.path = None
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
        self.tabs = QTabWidget()
        self.tabs.addTab(self.file_page(), "提前转录")
        self.tabs.addTab(self.live_page(), "实时 API")
        self.tabs.currentChanged.connect(self.change_mode)
        content.addWidget(self.tabs, 3)
        content.addWidget(self.preview_card(), 2)
        layout.addLayout(content, 1)
        self.refresh_devices()

    def file_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(label("为媒体生成字幕", "heading"))
        layout.addWidget(label("在本机识别英语音轨并译成简体中文。", "muted", wrap=True))
        self.file_name = label("尚未选择文件", "label", wrap=True)
        self.choose_button = button("选择音频或视频", self.choose_file)
        layout.addWidget(self.file_name)
        layout.addWidget(self.choose_button)

        self.media_preview = QStackedWidget(objectName="video")
        self.media_preview.setMinimumHeight(135)
        self.media_placeholder = label("媒体预览", "video_placeholder")
        self.media_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video = QVideoWidget()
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

        self.file_status = label("选择文件后即可转录。", "status", wrap=True)
        self.file_progress = QProgressBar(textVisible=False)
        self.file_progress.setAccessibleName("转录进度")
        self.start_file = button("开始提前转录", self.transcribe_file, primary=True)
        self.start_file.setEnabled(False)
        self.export_button = button("导出 SRT", self.export_srt)
        self.export_button.setEnabled(False)
        layout.addWidget(self.file_status)
        layout.addWidget(self.file_progress)
        layout.addLayout(row(self.start_file, self.export_button))
        return page

    def live_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(7)
        layout.addWidget(label("语音片段发给识别服务，识别后的文字发给翻译服务。", "muted", wrap=True))
        self.devices = QComboBox()
        self.devices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.devices.setMinimumContentsLength(19)
        self.refresh_button = button("刷新设备", self.refresh_devices)
        device_label = label("播放设备", "label")
        device_label.setBuddy(self.devices)
        layout.addWidget(device_label)
        device_row = row(self.devices, self.refresh_button)
        device_row.setStretch(0, 1)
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
        layout.addWidget(label("两步选择同一服务和地址时，密钥可只填一次。", "muted", wrap=True))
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

    def preview_card(self):
        card = QFrame(objectName="card")
        card.setMinimumWidth(300)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 15, 16, 17)
        layout.setSpacing(8)
        layout.addWidget(label("头显字幕", "heading"))
        self.vr_status = label("SteamVR 未连接", "status", wrap=True)
        layout.addWidget(self.vr_status)
        self.preview = Preview()
        layout.addWidget(self.preview)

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
        sliders.setVerticalSpacing(1)
        sliders.setColumnStretch(1, 1)
        self.horizontal_slider = self.caption_slider(sliders, 0, "左右", "horizontal", -100, 100, 0, "cm")
        self.height_slider = self.caption_slider(sliders, 1, "高低", "vertical", -70, 70, -35, "cm")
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
        layout.addStretch()
        self.subtitle_text = label("", "status", wrap=True)
        self.subtitle_text.setMaximumHeight(48)
        self.subtitle_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.subtitle_text)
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
        self.caption_timer.stop()
        self.display(None)
        if index == 1:
            self.media.pause()
        else:
            self.update_position(self.media.position())

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择音频或视频", str(self.path.parent) if self.path else "",
            "音频与视频 (*.wav *.mp3 *.m4a *.flac *.ogg *.aac *.opus *.mp4 *.mkv *.mov *.webm *.avi *.wmv);;所有文件 (*)")
        if not path:
            return
        self.path = Path(path)
        self.timeline = Timeline()
        self.file_name.setText(self.path.name)
        self.file_name.setToolTip(str(self.path))
        self.media_placeholder.setText("音轨播放预览")
        self.file_progress.setValue(0)
        self.export_button.setEnabled(False)
        self.start_file.setEnabled(True)
        self.play_button.setEnabled(True)
        self.display(None)
        self.media.setSource(QUrl.fromLocalFile(path))
        self.set_status(self.file_status, "已选文件，可以开始转录。")

    def transcribe_file(self):
        if self.worker:
            self.stop_worker(self.start_file, self.file_status)
            return
        if self.path is None:
            return
        self.media.pause()
        self.timeline = Timeline()
        self.display(None)
        self.choose_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.file_progress.setValue(0)
        self.start_file.setText("取消转录")
        self.tabs.setTabEnabled(1, False)
        self.worker = FileWorker(self.path, self)
        self.worker.progress.connect(self.file_progress_changed)
        self.worker.result.connect(self.file_result)
        self.worker.failed.connect(lambda message: self.set_status(self.file_status, f"转录失败。{message}", True))
        self.worker.finished.connect(self.file_finished)
        self.worker.start()

    def file_progress_changed(self, message, percent):
        if self.worker and not self.worker.cancel.is_set():
            self.set_status(self.file_status, message)
            self.file_progress.setValue(percent)

    def file_result(self, cues):
        if not self.worker or self.worker.cancel.is_set():
            return
        self.timeline = Timeline(cues)
        self.set_status(self.file_status, f"生成 {len(cues)} 条字幕。可播放预览或导出 SRT。" if cues else "未检测到英语语音。")
        self.export_button.setEnabled(bool(cues))
        self.update_position(self.media.position())

    def file_finished(self):
        if self.worker.cancel.is_set():
            self.set_status(self.file_status, "转录已取消。")
        self.choose_button.setEnabled(True)
        self.start_file.setEnabled(True)
        self.start_file.setText("开始提前转录")
        self.tabs.setTabEnabled(1, True)
        self.release_worker()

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
        if self.tabs.currentIndex() == 0:
            self.caption_timer.stop()
            cue = self.timeline.at(position)
            self.display((cue.translated, cue.original) if cue else None)

    def seek_with_keyboard(self, _action):
        if not self.seek.isSliderDown():
            self.media.setPosition(self.seek.sliderPosition())

    def api_config(self):
        speech = self.speech_service.endpoint()
        translation = self.translation_service.endpoint()
        if speech.provider == translation.provider and speech.base_url.rstrip("/") == translation.base_url.rstrip("/"):
            speech = replace(speech, key=speech.key or translation.key)
            translation = replace(translation, key=translation.key or speech.key)
        return ApiConfig(speech, translation)

    def key_cache_error(self, message):
        self.set_status(self.live_status, message, True)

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
        self.start_live.setText("停止实时翻译")
        self.set_status(self.live_status, "正在打开播放设备")
        self.worker = LiveWorker(self.devices.currentData(), config, self)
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
            self.subtitle_text.setToolTip(f"音频分段完成至字幕返回 · {delay:.1f} 秒")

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
        self.start_live.setText("开始实时翻译")
        self.release_worker()

    def stop_worker(self, action, status):
        self.worker.cancel.set()
        action.setEnabled(False)
        self.set_status(status, "正在停止")

    def release_worker(self):
        self.worker.deleteLater()
        self.worker = None
        if self.closing:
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
            self.subtitle_text.setToolTip("")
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
        if self.worker:
            event.ignore()
            self.closing = True
            self.setEnabled(False)
            self.worker.cancel.set()
            return
        self.disconnect_vr("SteamVR 已断开")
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
