import json
import math
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket


DEOVR_PORT = 23554
PACKET_HEADER = struct.Struct("<I")
MAX_PACKET = 256 * 1024
POSITION_TIMEOUT = 3.5


@dataclass(frozen=True)
class Playback:
    path: str
    seconds: float
    duration: float
    speed: float
    playing: bool
    received_at: float

    @classmethod
    def from_packet(cls, packet: bytes, received_at: float):
        data = json.loads(packet)
        if not isinstance(data, dict):
            raise ValueError("Expected a DeoVR playback object")
        path = data.get("path")
        if not isinstance(path, str) or not path.strip():
            return None
        seconds = number(data.get("currentTime"), 0.0)
        duration = number(data.get("duration"), 0.0)
        speed = number(data.get("playbackSpeed"), 1.0)
        return cls(path, seconds, duration, speed, data.get("playerState") == 0, received_at)

    def position_ms(self, now: float) -> int:
        elapsed = max(0.0, now - self.received_at) if self.playing else 0.0
        seconds = self.seconds + elapsed * self.speed
        if self.duration:
            seconds = min(seconds, self.duration)
        return round(seconds * 1000)


def number(value, default):
    if isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value < 1e12:
        return float(value)
    return default


def local_media_path(raw_path: str) -> Path | None:
    if raw_path.lower().startswith("file:"):
        raw_path = QUrl(raw_path).toLocalFile()
    path = Path(raw_path)
    if len(path.drive) == 2 and path.drive.endswith(":") and path.is_absolute():
        return path
    return None


class DeoVRClient(QObject):
    playback_changed = Signal(object)
    status_changed = Signal(str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.socket = QTcpSocket(self)
        self.socket.connected.connect(self._connected)
        self.socket.disconnected.connect(self._disconnected)
        self.socket.readyRead.connect(self._receive)
        self.socket.errorOccurred.connect(self._error)
        self.heartbeat = QTimer(self, interval=1000)
        self.heartbeat.timeout.connect(self._ping)
        self.pending = bytearray()
        self.requested = False

    def start(self):
        self.requested = True
        self.status_changed.emit("正在连接 DeoVR…", False)
        self.socket.connectToHost("127.0.0.1", DEOVR_PORT)

    def stop(self, message="DeoVR 已断开。", failed=False):
        self.requested = False
        self.heartbeat.stop()
        self.socket.abort()
        self.pending.clear()
        self.playback_changed.emit(None)
        self.status_changed.emit(message, failed)

    def _connected(self):
        self.status_changed.emit("DeoVR 已连接。", False)
        self._ping()
        self.heartbeat.start()

    def _disconnected(self):
        if self.requested:
            self.stop("DeoVR 连接已断开。", True)

    def _error(self, _error):
        if self.requested:
            self.stop(f"无法连接 DeoVR。请确认已启用远程控制。{self.socket.errorString()}", True)

    def _ping(self):
        if self.socket.state() == QAbstractSocket.SocketState.ConnectedState:
            self.socket.write(PACKET_HEADER.pack(0))

    def _receive(self):
        self.pending.extend(bytes(self.socket.readAll()))
        while len(self.pending) >= PACKET_HEADER.size:
            size = PACKET_HEADER.unpack_from(self.pending)[0]
            if size > MAX_PACKET:
                self.stop("DeoVR 返回了无效数据包。", True)
                return
            end = PACKET_HEADER.size + size
            if len(self.pending) < end:
                return
            packet = bytes(self.pending[PACKET_HEADER.size:end])
            del self.pending[:end]
            if not packet:
                self.playback_changed.emit(None)
                continue
            try:
                playback = Playback.from_packet(packet, time.monotonic())
            except (ValueError, OverflowError):
                continue
            self.playback_changed.emit(playback)
