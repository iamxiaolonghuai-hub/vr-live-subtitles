import time
from pathlib import Path
from threading import Event

import av
import ctranslate2
import numpy as np
import sentencepiece
from faster_whisper import WhisperModel

from prepare_models import TRANSLATION, WHISPER, WHISPER_FILES, model_ready
from subtitles import Cue


SAMPLE_RATE = 16000
WINDOW_SECONDS = 30


class OfflineEngine:
    def __init__(self):
        if not model_ready(WHISPER, WHISPER_FILES) or not model_ready(
            TRANSLATION, {"model/model.bin", "sentencepiece.model"}
        ):
            raise RuntimeError("离线模型未准备好。请运行 setup.ps1。")
        self.whisper = WhisperModel(
            str(WHISPER), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
        )
        self.tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(TRANSLATION / "sentencepiece.model"))
        self.translation = ctranslate2.Translator(
            str(TRANSLATION / "model"), device="cpu", compute_type="int8", intra_threads=2
        )

    def translate(self, original: str) -> str:
        pieces = self.tokenizer.encode(original, out_type=str)
        result = self.translation.translate_batch(
            [pieces], beam_size=4, length_penalty=0.2, replace_unknowns=True
        )[0]
        return self.tokenizer.decode(result.hypotheses[0]).replace("▁", " ").strip()

    def transcribe(self, path: Path, cancel: Event, progress) -> list[Cue]:
        started = time.monotonic()
        cues = []
        with av.open(str(path)) as media:
            if not media.streams.audio:
                raise ValueError("文件没有可用音轨。")
            track = media.streams.audio[0]
            if track.start_time is None or media.start_time is None:
                offset_ms = 0
            else:
                offset_ms = max(0, round(float(track.start_time * track.time_base) * 1000 - media.start_time / 1000))
            duration_ms = media.duration / 1000 if media.duration else 0
            for audio in audio_windows(media, cancel):
                segments, _ = self.whisper.transcribe(
                    audio,
                    language="en",
                    beam_size=3,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 400},
                    condition_on_previous_text=False,
                    word_timestamps=True,
                )
                for segment in segments:
                    if cancel.is_set():
                        return []
                    for begin, end, original in cue_parts(segment):
                        translated = self.translate(original)
                        start_ms = offset_ms + round(begin * 1000)
                        end_ms = max(start_ms + 1, offset_ms + round(end * 1000))
                        if translated:
                            cues.append(Cue(start_ms, end_ms, original, translated))
                offset_ms += audio.size * 1000 // SAMPLE_RATE
                percent = min(99, round(offset_ms * 100 / duration_ms)) if duration_ms else 0
                progress(percent, time.monotonic() - started)
        if not cancel.is_set():
            progress(100, time.monotonic() - started)
        return cues


def audio_windows(media, cancel: Event):
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    window = np.empty(WINDOW_SECONDS * SAMPLE_RATE, dtype=np.float32)
    used = 0
    for frame in resampled_frames(media, resampler, cancel):
        samples = frame.to_ndarray().ravel()
        position = 0
        while position < samples.size:
            count = min(window.size - used, samples.size - position)
            window[used:used + count] = samples[position:position + count]
            used += count
            position += count
            if used == window.size:
                yield window
                used = 0
    if used and not cancel.is_set():
        yield window[:used]


def resampled_frames(media, resampler, cancel: Event):
    for frame in media.decode(audio=0):
        if cancel.is_set():
            return
        yield from resampler.resample(frame)
    yield from resampler.resample(None)


def cue_parts(segment):
    words = segment.words or []
    first = 0
    for index, word in enumerate(words):
        duration = word.end - words[first].start
        if duration >= 6 or (duration >= 0.9 and word.word.rstrip().endswith((".", "?", "!", ";"))):
            text = "".join(part.word for part in words[first:index + 1]).strip()
            if text:
                yield words[first].start, word.end, text
            first = index + 1
    if first < len(words):
        text = "".join(part.word for part in words[first:]).strip()
        if text:
            yield words[first].start, words[-1].end, text
    elif not words and segment.text.strip():
        yield segment.start, segment.end, segment.text.strip()
