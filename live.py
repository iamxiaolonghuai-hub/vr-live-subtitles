import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Full, Queue
from threading import Event

import av
import numpy as np
import pyaudiowpatch as pyaudio
from faster_whisper.vad import get_speech_timestamps

from api_services import ApiConfig, ApiEngine, SAMPLE_RATE


MAX_QUEUE_DELAY = 3.0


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
        self.speech_end = 0.0

    def push(self, samples: np.ndarray, captured_at: float) -> tuple[float, np.ndarray] | None:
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
        if voiced:
            self.speech_end = captured_at
        if self.quiet < SAMPLE_RATE * 0.25 and self.samples < SAMPLE_RATE * 3:
            return None
        item = self.speech_end, np.concatenate(self.active)
        self.active.clear()
        self.samples = self.quiet = 0
        return item


def put_latest(queue, item):
    try:
        queue.put_nowait(item)
    except Full:
        try:
            queue.get_nowait()
        except Empty:
            pass
        queue.put_nowait(item)


def pending_items(queue, active):
    while active():
        try:
            queued_at, item = queue.get(timeout=0.1)
        except Empty:
            continue
        if active() and time.monotonic() - queued_at <= MAX_QUEUE_DELAY:
            yield item


def recognize_speech(engine, chunks, transcripts, active, direct_subtitle=None):
    for ended_at, chunk, language in pending_items(chunks, active):
        if get_speech_timestamps(chunk):
            original = engine.transcribe(chunk, language) if active() else ""
            if original and active():
                if direct_subtitle is not None:
                    direct_subtitle("", original, time.monotonic() - ended_at)
                else:
                    put_latest(transcripts, (time.monotonic(), (ended_at, original, language)))


def translate_speech(engine, transcripts, subtitle, active):
    for ended_at, original, language in pending_items(transcripts, active):
        translated = engine.translate(original, language)
        if active():
            subtitle(original, translated, time.monotonic() - ended_at)


def capture_and_translate(device: int | None, config: ApiConfig, cancel: Event, state, subtitle, level, source_language=None):
    audio_queue = Queue(maxsize=18)
    speech_queue = Queue(maxsize=2)
    transcript_queue = Queue(maxsize=2)
    stopping = Event()
    if config.direct_translation:
        state("正在加载本地日语直译模型…")
    engine = ApiEngine(config)

    def active():
        return not (cancel.is_set() or stopping.is_set())

    def received(data, _count, _timestamps, _status):
        if active():
            put_latest(audio_queue, (time.monotonic(), data))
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
            ) as stream, ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-api") as pipeline:
                try:
                    mode = f" · 本地日语直译 / {engine.compute_device}" if config.direct_translation else ""
                    state(f"正在监听 {name}{mode}")
                    direct_subtitle = subtitle if config.direct_translation else None
                    stages = [pipeline.submit(recognize_speech, engine, speech_queue, transcript_queue, active, direct_subtitle)]
                    if not config.direct_translation:
                        stages.append(pipeline.submit(translate_speech, engine, transcript_queue, subtitle, active))
                    previous_time = None
                    while active():
                        for stage in stages:
                            if stage.done():
                                stage.result()
                        try:
                            captured_at, pcm = audio_queue.get(timeout=0.15)
                        except Empty:
                            if not stream.is_active():
                                raise RuntimeError("播放设备已断开或停止提供音频，请刷新设备后重试。")
                            continue
                        if time.monotonic() - captured_at > 1.5:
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
                            item = chunks.push(block.to_ndarray().ravel(), captured_at)
                            if item is not None:
                                language = source_language() if source_language else None
                                put_latest(speech_queue, (captured_at, (*item, language)))
                finally:
                    stopping.set()
    finally:
        engine.close()
