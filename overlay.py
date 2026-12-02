from ctypes import create_string_buffer
from dataclasses import dataclass

import openvr
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QTextLayout, QTextOption


FONT = "Microsoft YaHei UI"
OVERLAY_WIDTH_METERS = 1.28


@dataclass(frozen=True)
class CaptionPosition:
    horizontal: float = 0.0
    vertical: float = -0.35
    distance: float = 1.55


class HeadsetTrackingUnavailable(RuntimeError):
    pass


def caption_image(chinese: str, original: str = "", background_transparency: int = 10) -> QImage:
    image = QImage(1024, 256, QImage.Format.Format_RGBA8888)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    if background_transparency < 100:
        alpha = round(255 * (100 - background_transparency) / 100)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(9, 16, 24, alpha))
        painter.drawRoundedRect(QRectF(8, 16, 1008, 224), 26, 26)
    y = 32 if original else 63
    draw_lines(painter, chinese, y, 48, 2, QColor("#f7fbfc"), QFont.Weight.DemiBold)
    if original:
        draw_lines(painter, original, 158, 28, 2, QColor("#c6d3df"), QFont.Weight.Normal)
    painter.end()
    return image


def draw_lines(painter: QPainter, text: str, y: int, size: int, maximum: int, ink, weight):
    text = "\u2028".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    font = QFont(FONT)
    font.setPixelSize(size)
    font.setWeight(weight)
    metrics = QFontMetricsF(font)
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    lines = []
    for _ in range(maximum):
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(936)
        lines.append(line)
    layout.endLayout()
    painter.setPen(ink)
    painter.setFont(font)
    for index, line in enumerate(lines):
        length = line.textLength()
        start = line.textStart()
        if index == maximum - 1 and start + length < len(text):
            remaining = text[start:].replace("\u2028", " ")
            ellipsis = metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, 936)
            x = 512 - metrics.horizontalAdvance(ellipsis) / 2
            painter.drawText(QPointF(x, y + metrics.ascent()), ellipsis)
        else:
            x = 512 - line.naturalTextWidth() / 2
            line.draw(painter, QPointF(x, y))
        y += round(metrics.height()) + 3


def caption_pose(position: CaptionPosition, reference=None):
    offset = (position.horizontal, position.vertical, -position.distance)
    pose = openvr.HmdMatrix34_t()
    for row in range(3):
        if reference is None:
            pose.m[row][row] = 1
            pose.m[row][3] = offset[row]
        else:
            for column in range(3):
                pose.m[row][column] = reference.m[row][column]
            pose.m[row][3] = reference.m[row][3] + sum(
                reference.m[row][axis] * offset[axis] for axis in range(3)
            )
    return pose


class SteamOverlay:
    def __init__(self):
        self.handle = None
        self.api = None
        self.system = None
        self.visible = False
        self.space_anchor = None

    def connect(self):
        if not openvr.isRuntimeInstalled():
            raise RuntimeError("未找到 SteamVR。")
        self.system = openvr.init(openvr.VRApplication_Overlay)
        try:
            self.api = openvr.VROverlay()
            self.handle = self.api.createOverlay("vr-live-subtitles.caption", "VR Live Subtitles")
            self.api.setOverlayInputMethod(self.handle, openvr.VROverlayInputMethod_None)
            self.api.setOverlayWidthInMeters(self.handle, OVERLAY_WIDTH_METERS)
        except Exception:
            self.disconnect()
            raise

    def position(self, position: CaptionPosition, *, fixed: bool, recenter: bool = False):
        if self.handle is None:
            return

        if fixed:
            anchor = self.space_anchor
            if anchor is None or recenter:
                anchor = self.headset_pose()
            self.api.setOverlayTransformAbsolute(
                self.handle, openvr.TrackingUniverseStanding, caption_pose(position, anchor)
            )
            self.space_anchor = anchor
        else:
            self.api.setOverlayTransformTrackedDeviceRelative(
                self.handle, openvr.k_unTrackedDeviceIndex_Hmd, caption_pose(position)
            )
            self.space_anchor = None

    def headset_pose(self):
        index = openvr.k_unTrackedDeviceIndex_Hmd
        poses = (openvr.TrackedDevicePose_t * (index + 1))()
        self.system.getDeviceToAbsoluteTrackingPose(openvr.TrackingUniverseStanding, 0, poses)
        pose = poses[index]
        if not pose.bDeviceIsConnected or not pose.bPoseIsValid:
            raise HeadsetTrackingUnavailable("等待头显开始定位。")
        return openvr.HmdMatrix34_t.from_buffer_copy(pose.mDeviceToAbsoluteTracking)

    def show(self, image: QImage):
        if self.handle is None:
            return
        rgba = create_string_buffer(bytes(image.constBits()))
        self.api.setOverlayRaw(self.handle, rgba, image.width(), image.height(), 4)
        if not self.visible:
            self.api.showOverlay(self.handle)
            self.visible = True

    def hide(self):
        if self.handle is not None and self.visible:
            self.api.hideOverlay(self.handle)
            self.visible = False

    def active(self) -> bool:
        event = openvr.VREvent_t()
        while self.system.pollNextEvent(event):
            if event.eventType in {openvr.VREvent_Quit, openvr.VREvent_ProcessQuit}:
                return False
        return True

    def disconnect(self):
        if self.system is None:
            return
        try:
            if self.handle is not None:
                self.api.destroyOverlay(self.handle)
        finally:
            self.handle = self.api = self.system = None
            self.visible = False
            self.space_anchor = None
            openvr.shutdown()
