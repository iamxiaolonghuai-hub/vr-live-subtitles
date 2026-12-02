import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from unittest.mock import Mock, patch

import numpy as np

from live import SAMPLE_RATE, SpeechChunks, put_latest, recognize_speech, translate_speech


class LiveTests(unittest.TestCase):
    def test_pause_sends_chunk_and_keeps_last_voiced_timestamp(self):
        chunks = SpeechChunks()
        voice = np.full(SAMPLE_RATE // 10, 0.1, dtype=np.float32)
        silence = np.zeros_like(voice)
        self.assertIsNone(chunks.push(voice, 1.0))
        self.assertIsNone(chunks.push(silence, 1.1))
        self.assertIsNone(chunks.push(silence, 1.2))
        speech_end, audio = chunks.push(silence, 1.3)
        self.assertEqual(speech_end, 1.0)
        self.assertEqual(audio.size, 4 * voice.size)

    def test_full_queue_keeps_the_most_recent_items(self):
        queue = Queue(maxsize=2)
        for item in (1, 2, 3):
            put_latest(queue, item)
        self.assertEqual([queue.get_nowait(), queue.get_nowait()], [2, 3])

    def test_next_recognition_can_finish_while_previous_translation_waits(self):
        mute = np.zeros(1600)
        chunks = Queue()
        transcripts = Queue()
        stop, allow_translation = Event(), Event()
        first_translating, second_recognized = Event(), Event()
        received = []
        finished = Event()

        def report(original, translated, _delay):
            received.append((original, translated))
            if len(received) == 2:
                finished.set()

        def transcribe(audio, language):
            if audio is mute:
                self.assertEqual(language, "ja")
                return "first"
            self.assertEqual(language, "en")
            second_recognized.set()
            return "second"

        def translate(original, language):
            self.assertEqual(language, "ja" if original == "first" else "en")
            if original == "first":
                first_translating.set()
                if not allow_translation.wait(2):
                    raise RuntimeError("test translation gate timed out")
            return original.upper()

        engine = Mock(transcribe=transcribe, translate=translate)
        with patch("live.get_speech_timestamps", return_value=[{}]), ThreadPoolExecutor(max_workers=2) as pipeline:
            speech = pipeline.submit(recognize_speech, engine, chunks, transcripts, lambda: not stop.is_set())
            text = pipeline.submit(translate_speech, engine, transcripts, report, lambda: not stop.is_set())
            try:
                now = time.monotonic()
                chunks.put((now, (now, mute, "ja")))
                self.assertTrue(first_translating.wait(1))
                chunks.put((now, (now, mute.copy(), "en")))
                self.assertTrue(second_recognized.wait(1))
                self.assertEqual(received, [])
                allow_translation.set()
                self.assertTrue(finished.wait(1))
                self.assertEqual(received, [("first", "FIRST"), ("second", "SECOND")])
            finally:
                stop.set()
                allow_translation.set()
            speech.result()
            text.result()
