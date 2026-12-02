import os
import time
from dataclasses import replace
from itertools import islice
from pathlib import Path
from threading import Event

import av
import ctranslate2
import numpy as np
import sentencepiece
from faster_whisper import WhisperModel
from faster_whisper.vad import get_speech_timestamps

from hymt import HyMTTranslator
from prepare_models import (
    ARGOS_FILES, DIRECT_MODEL, JAPANESE_TO_ENGLISH, TRANSLATION, USER_MODELS, WHISPER, WHISPER_FILES,
    direct_model_ready, hymt_ready, model_ready,
)
from subtitles import Cue


SAMPLE_RATE = 16000
WINDOW_SECONDS = 60
SPEECH_GAP = 0.45
JAPANESE_CUE_SECONDS = 8
SENTENCE_ENDINGS = (".", "?", "!", ";", "。", "？", "！", "；")
LANGUAGE_CONFIDENCE = 0.6
OFFLINE_PROFILES = {
    "auto": "按语言选择",
    "standard": "标准转录",
    "japanese_direct": "日语直译（Whisper）",
    "english_hymt": "英语翻译（Hy-MT2）",
}
PROFILE_LANGUAGES = {"japanese_direct": "ja", "english_hymt": "en"}


def offline_profile(profile, language):
    if profile != "auto":
        return profile
    if language == "ja" and direct_model_ready():
        return "japanese_direct"
    if language == "en" and hymt_ready():
        return "english_hymt"
    return "standard"


def load_whisper():
    if not model_ready(WHISPER, WHISPER_FILES):
        raise RuntimeError("离线识别模型未准备好。请运行 setup.ps1 或使用完整 EXE。")
    return WhisperModel(str(WHISPER), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)


def load_direct_whisper():
    if not direct_model_ready():
        raise RuntimeError(f"本地日语直译模型尚未下载完整。请先运行 prepare_models.py --japanese-direct。模型目录：{DIRECT_MODEL}")
    options = {"cpu_threads": min(8, os.cpu_count() or 4), "local_files_only": True}
    runtime = USER_MODELS / "cuda-runtime" / "nvidia"
    cuda_paths = [str(path) for path in runtime.glob("*/bin") if path.is_dir()]
    if cuda_paths:
        path_entries = os.environ.get("PATH", "").split(os.pathsep)
        os.environ["PATH"] = os.pathsep.join([*cuda_paths, *(path for path in path_entries if path not in cuda_paths)])
    if ctranslate2.get_cuda_device_count():
        try:
            model = WhisperModel(str(DIRECT_MODEL), device="cuda", compute_type="int8_float16", **options)
            # CTranslate2 loads CUDA libraries on the first encoder call.
            model.encode(np.zeros((80, model.feature_extractor.nb_max_frames), dtype=np.float32))
            return model, "GPU"
        except RuntimeError:
            pass
    model = WhisperModel(str(DIRECT_MODEL), device="cpu", compute_type="int8", **options)
    return model, "CPU"


def detect_media_language(model, path, active):
    with av.open(str(path)) as media:
        if not media.streams.audio:
            return None
        for audio in islice(audio_windows(media, active, seconds=24), 2):
            if not active():
                return None
            audio = lift_quiet_audio(audio)
            speech = get_speech_timestamps(audio, min_speech_duration_ms=320, speech_pad_ms=150)
            if speech:
                voiced = np.concatenate([audio[item["start"]:item["end"]] for item in speech])
                language, probability, _ = model.detect_language(audio=voiced)
                if probability >= LANGUAGE_CONFIDENCE:
                    return language
    return None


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
    def __init__(self, *, profile="standard", whisper=None, active=lambda: True, bilingual=False):
        self.profile = profile
        self.direct_model = None
        self.hy_mt = None
        self.whisper = whisper
        self.japanese_to_english = None
        if profile == "japanese_direct":
            self.direct_model, self.device = load_direct_whisper()
            if bilingual and self.whisper is None:
                self.whisper = load_whisper()
        else:
            self.whisper = self.whisper if self.whisper is not None else load_whisper()
            if profile == "english_hymt":
                self.hy_mt = HyMTTranslator(active)
            self.english_to_chinese = self.hy_mt or ArgosTranslator(TRANSLATION)

    def close(self):
        if self.hy_mt is not None:
            self.hy_mt.close()

    def translate(self, original: str) -> str:
        return self.english_to_chinese.translate(original)

    def translate_japanese(self, original: str) -> str:
        if self.japanese_to_english is None:
            self.japanese_to_english = ArgosTranslator(JAPANESE_TO_ENGLISH)
        english = self.japanese_to_english.translate(original)
        return self.translate(english) if english else ""

    def transcribe(
        self, path: Path, cancel: Event, progress, checkpoint=None, *, language=None, bilingual=False,
        report_language=None,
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
                normalized = lift_quiet_audio(audio)
                if self.direct_model is None:
                    parts = self.recognize_window(normalized, language, bilingual, active, report_language=report_language)
                else:
                    parts = self.direct_parts(normalized, bilingual, active)
                for begin, end, original, text in parts:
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
        return fit_cue_times(cues, offset_ms)

    def direct_parts(self, audio, bilingual, active):
        options = {"language": "ja", "vad_filter": True, "vad_parameters": {"min_silence_duration_ms": 500}}
        source = []
        if bilingual and active():
            japanese, _ = self.whisper.transcribe(audio, task="transcribe", word_timestamps=True, **options)
            source = list(japanese_parts(japanese, active))
        if not active():
            return
        translated, _ = self.direct_model.transcribe(audio, task="translate", beam_size=3, **options)
        for begin, end, text in checked_parts(translated, active):
            original = " ".join(
                phrase for start, stop, phrase in source if begin <= (start + stop) / 2 < end
            )
            yield begin, end, original, text

    def recognize_window(self, audio, language, bilingual, active, report_language=None):
        options = {
            "beam_size": 5,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 400},
            "word_timestamps": True,
            "language_detection_segments": 2,
        }
        source = []
        detected = None
        if language is None or language in {"en", "ja", "zh"} or bilingual:
            segments, info = self.whisper.transcribe(audio, language=language, task="transcribe", **options)
            if language is None and report_language and info.language_probability >= LANGUAGE_CONFIDENCE:
                detected = info.language
            language = info.language
            if language in {"en", "ja", "zh"}:
                translate = {"en": self.translate, "ja": self.translate_japanese}.get(language)
                parts = japanese_parts(segments, active) if language == "ja" else checked_parts(segments, active)
                for begin, end, text in parts:
                    translated = translate(text) if translate else text
                    if translated:
                        if detected:
                            report_language(detected)
                            detected = None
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
                if detected:
                    report_language(detected)
                    detected = None
                original = " ".join(
                    content for start, stop, content in source if begin <= (start + stop) / 2 < end
                )
                yield begin, end, original, translated


def checked_parts(segments, active, max_seconds=6):
    for segment in segments:
        if not active():
            return
        yield from cue_parts(segment, max_seconds)


def japanese_parts(segments, active):
    pending = None
    for begin, end, text in checked_parts(segments, active, max_seconds=JAPANESE_CUE_SECONDS):
        if pending is not None:
            start, previous_end, previous = pending
            if (begin - previous_end < SPEECH_GAP and end - start <= JAPANESE_CUE_SECONDS
                    and len(previous) + len(text) <= 64 and not previous.endswith(SENTENCE_ENDINGS)):
                pending = start, end, previous + text
                continue
            yield pending
        pending = begin, end, text
    if pending is not None and active():
        yield pending


def fit_cue_times(cues, audio_end_ms):
    timed = []
    for index, cue in enumerate(cues):
        boundary = cues[index + 1].start_ms if index + 1 < len(cues) else audio_end_ms
        # Brief captions may linger for readability until the next line begins.
        readable_end = max(cue.end_ms, min(cue.start_ms + 900, cue.end_ms + 350))
        end = min(readable_end, boundary, audio_end_ms)
        if end > cue.start_ms:
            timed.append(replace(cue, end_ms=end))
    return timed


def lift_quiet_audio(audio):
    # Raise quiet blocks before speech detection and keep the original time axis.
    block_size = SAMPLE_RATE // 4
    edges = np.r_[np.arange(0, audio.size, block_size), audio.size]
    rms = np.sqrt(np.add.reduceat(audio * audio, edges[:-1]) / np.diff(edges))
    gain = np.clip(0.028 / np.maximum(rms, 1e-6), 1.0, 16.0)
    centers = (edges[:-1] + edges[1:] - 1) / 2
    envelope = np.interp(np.arange(audio.size), centers, gain).astype(np.float32)
    return np.clip(audio * envelope, -0.99, 0.99)


def audio_windows(media, active, seconds=WINDOW_SECONDS):
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    window = np.empty(seconds * SAMPLE_RATE, dtype=np.float32)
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
    words = segment.words
    if not words:
        if segment.text.strip():
            yield segment.start, segment.end, segment.text.strip()
        return

    first = 0
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else None
        sentence_ends = word.end - words[first].start >= 0.9 and word.word.rstrip().endswith(SENTENCE_ENDINGS)
        if (following is None or sentence_ends or following.start - word.end >= SPEECH_GAP
                or following.end - words[first].start > max_seconds):
            text = "".join(part.word for part in words[first:index + 1]).strip()
            if text:
                yield words[first].start, word.end, text
            first = index + 1
