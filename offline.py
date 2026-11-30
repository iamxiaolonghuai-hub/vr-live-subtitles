import time
from pathlib import Path
from threading import Event

import av
import ctranslate2
import numpy as np
import sentencepiece
from faster_whisper import WhisperModel

from prepare_models import ARGOS_FILES, JAPANESE_TO_ENGLISH, TRANSLATION, WHISPER, WHISPER_FILES, model_ready
from subtitles import Cue


SAMPLE_RATE = 16000
WINDOW_SECONDS = 60


class ArgosTranslator:
    def __init__(self, model: Path):
        if not model_ready(model, ARGOS_FILES):
            raise RuntimeError(f"离线翻译模型 {model.name} 未准备好。")
        self.tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(model / "sentencepiece.model"))
        self.translation = ctranslate2.Translator(
            str(model / "model"), device="cpu", compute_type="int8", intra_threads=2
        )

    def translate(self, original: str) -> str:
        pieces = self.tokenizer.encode(original, out_type=str)
        result = self.translation.translate_batch(
            [pieces], beam_size=4, length_penalty=0.2, replace_unknowns=True
        )[0]
        return self.tokenizer.decode(result.hypotheses[0]).replace("▁", " ").strip()


class OfflineEngine:
    def __init__(self):
        if not model_ready(WHISPER, WHISPER_FILES):
            raise RuntimeError("离线识别模型未准备好。请运行 setup.ps1 或使用完整 EXE。")
        self.whisper = WhisperModel(
            str(WHISPER), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
        )
        self.english_to_chinese = ArgosTranslator(TRANSLATION)
        self.japanese_to_english = None

    def translate(self, original: str) -> str:
        return self.english_to_chinese.translate(original)

    def translate_japanese(self, original: str) -> str:
        if self.japanese_to_english is None:
            self.japanese_to_english = ArgosTranslator(JAPANESE_TO_ENGLISH)
        english = self.japanese_to_english.translate(original)
        return self.translate(english) if english else ""

    def transcribe(
        self, path: Path, cancel: Event, progress, checkpoint=None, *, language=None, bilingual=False
    ) -> list[Cue]:
        started = time.monotonic()
        cues = []
        active = checkpoint or (lambda: not cancel.is_set())
        with av.open(str(path)) as media:
            if not media.streams.audio:
                raise ValueError("文件没有可用音轨。")
            track = media.streams.audio[0]
            if track.start_time is None or media.start_time is None:
                offset_ms = 0
            else:
                offset_ms = max(0, round(float(track.start_time * track.time_base) * 1000 - media.start_time / 1000))
            duration_ms = media.duration / 1000 if media.duration else 0
            for audio in audio_windows(media, active):
                if not active():
                    return []
                for begin, end, original, text in self.recognize_window(audio, language, bilingual, active):
                    if not active():
                        return []
                    start_ms = offset_ms + round(begin * 1000)
                    end_ms = max(start_ms + 1, offset_ms + round(end * 1000))
                    cues.append(Cue(start_ms, end_ms, original, text))
                offset_ms += audio.size * 1000 // SAMPLE_RATE
                percent = min(99, round(offset_ms * 100 / duration_ms)) if duration_ms else 0
                progress(percent, time.monotonic() - started)
        if not cancel.is_set():
            progress(100, time.monotonic() - started)
        return cues

    def recognize_window(self, audio, language, bilingual, active):
        options = {
            "beam_size": 5,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 400},
            "word_timestamps": True,
            "language_detection_segments": 2,
        }
        source = []
        if language is None or language in {"en", "ja", "zh"} or bilingual:
            segments, info = self.whisper.transcribe(audio, language=language, task="transcribe", **options)
            language = info.language
            if language in {"en", "ja", "zh"}:
                translate = {"en": self.translate, "ja": self.translate_japanese}.get(language)
                max_seconds = 9 if language == "ja" else 6
                for begin, end, text in checked_parts(segments, active, max_seconds=max_seconds):
                    translated = translate(text) if translate else text
                    if translated:
                        yield begin, end, text if translate else "", translated
                return
            if bilingual:
                source = list(checked_parts(segments, active))

        if not active():
            return
        english, _ = self.whisper.transcribe(audio, language=language, task="translate", **options)
        for begin, end, text in checked_parts(english, active):
            translated = self.translate(text)
            if translated:
                original = " ".join(
                    content for start, stop, content in source if begin <= (start + stop) / 2 < end
                )
                yield begin, end, original, translated


def checked_parts(segments, active, max_seconds=6):
    for segment in segments:
        if not active():
            return
        yield from cue_parts(segment, max_seconds)


def audio_windows(media, active):
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    window = np.empty(WINDOW_SECONDS * SAMPLE_RATE, dtype=np.float32)
    used = 0
    for frame in resampled_frames(media, resampler, active):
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
    if used and active():
        yield window[:used]


def resampled_frames(media, resampler, active):
    for frame in media.decode(audio=0):
        if not active():
            return
        yield from resampler.resample(frame)
    yield from resampler.resample(None)


def cue_parts(segment, max_seconds=6):
    words = segment.words or []
    first = 0
    for index, word in enumerate(words):
        duration = word.end - words[first].start
        if duration >= max_seconds or (duration >= 0.9 and word.word.rstrip().endswith((".", "?", "!", ";", "。", "？", "！", "；"))):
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
