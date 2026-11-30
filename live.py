import time
from collections import deque
from queue import Empty, Full, Queue
from threading import Event

import av
import numpy as np
import pyaudiowpatch as pyaudio
from faster_whisper.vad import get_speech_timestamps

from api_services import ApiConfig, ApiEngine, SAMPLE_RATE


def playback_devices() -> list[tuple[int | None, str]]:
    with pyaudio.PyAudio() as audio:
        return [(None, "Windows 默认播放设备")] + [
            (info["index"], info["name"].removesuffix(" [Loopback]"))
            for info in audio.get_loopback_device_info_generator()
        ]


class SpeechChunks:
    def __init__(self):
        self.previous = deque(maxlen=2)
        self.active = []
        self.samples = 0
        self.quiet = 0

    def push(self, samples: np.ndarray) -> np.ndarray | None:
        voiced = float(np.max(np.abs(samples), initial=0)) >= 0.006
        if not self.active:
            if not voiced:
                self.previous.append(samples)
                return None
            self.active.extend(self.previous)
            self.samples = sum(block.size for block in self.active)
            self.previous.clear()
        self.active.append(samples)
        self.samples += samples.size
        self.quiet = 0 if voiced else self.quiet + samples.size
        if self.quiet < SAMPLE_RATE * 0.5 and self.samples < SAMPLE_RATE * 4:
            return None
        chunk = np.concatenate(self.active)
        self.active.clear()
        self.samples = self.quiet = 0
        return chunk


def capture_and_translate(device: int | None, config: ApiConfig, cancel: Event, state, subtitle, level):
    audio_queue = Queue(maxsize=72)
    engine = ApiEngine(config)

    def received(data, _count, _timestamps, _status):
        if not cancel.is_set():
            packet = (time.monotonic(), data)
            try:
                audio_queue.put_nowait(packet)
            except Full:
                try:
                    audio_queue.get_nowait()
                except Empty:
                    pass
                audio_queue.put_nowait(packet)
        return None, pyaudio.paContinue

    try:
        with pyaudio.PyAudio() as audio:
            if device is None:
                info = audio.get_default_wasapi_loopback()
            else:
                info = audio.get_device_info_by_index(device)
                if not info["isLoopbackDevice"]:
                    raise RuntimeError("播放设备已变化，请刷新后重新选择。")
            name = info["name"].removesuffix(" [Loopback]")
            rate = int(info["defaultSampleRate"])
            channels = info["maxInputChannels"]
            with audio.open(
                format=pyaudio.paFloat32, channels=channels, rate=rate, input=True,
                input_device_index=info["index"], frames_per_buffer=rate // 12,
                stream_callback=received,
            ) as stream:
                state(f"正在监听 {name}")
                resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
                chunks = SpeechChunks()
                previous_time = None
                while not cancel.is_set():
                    try:
                        captured_at, pcm = audio_queue.get(timeout=0.2)
                    except Empty:
                        if not stream.is_active():
                            raise RuntimeError("播放设备已断开或停止提供音频，请刷新设备后重试。")
                        continue
                    if time.monotonic() - captured_at > 4:
                        previous_time = None
                        continue
                    if previous_time is None or captured_at - previous_time > 0.4:
                        chunks = SpeechChunks()
                        resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
                    previous_time = captured_at
                    mono = np.frombuffer(pcm, np.float32).reshape(-1, channels).mean(axis=1)
                    level(float(np.max(np.abs(mono), initial=0)))
                    frame = av.AudioFrame.from_ndarray(mono.reshape(1, -1), format="fltp", layout="mono")
                    frame.sample_rate = rate
                    for block in resampler.resample(frame):
                        chunk = chunks.push(block.to_ndarray().ravel())
                        if chunk is None or not get_speech_timestamps(chunk):
                            continue
                        if cancel.is_set():
                            return
                        state("正在请求识别与翻译")
                        original = engine.transcribe(chunk)
                        if original and not cancel.is_set():
                            translated = engine.translate(original)
                            if not cancel.is_set():
                                subtitle(original, translated, time.monotonic() - captured_at)
                        state(f"正在监听 {name}")
    finally:
        engine.close()
