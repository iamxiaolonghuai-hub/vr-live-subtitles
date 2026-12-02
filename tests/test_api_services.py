import base64
import io
import json
import unittest
import wave
from email.parser import BytesParser
from email.policy import default
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import numpy as np

from api_services import ApiConfig, ApiEndpoint, ApiEngine, PROVIDERS


def preset(code, stage, key):
    provider = PROVIDERS[code]
    return ApiEndpoint(code, provider.base_url, getattr(provider, stage + "_model"), key)


class ApiServiceTests(unittest.TestCase):
    def engine(self, config, handler):
        http_client = httpx.Client

        def client(**kwargs):
            return http_client(transport=httpx.MockTransport(handler), **kwargs)

        with patch("api_services.httpx.Client", side_effect=client):
            engine = ApiEngine(config)
        self.addCleanup(engine.close)
        return engine

    def test_siliconflow_and_deepseek_keep_credentials_separate(self):
        seen = []

        def handler(request):
            seen.append((request.url.host, request.headers["Authorization"]))
            if request.url.path == "/v1/audio/transcriptions":
                self.assertIn(b"FunAudioLLM/SenseVoiceSmall", request.content)
                self.assertIn(b"RIFF", request.content)
                self.assertNotIn(b"response_format", request.content)
                return httpx.Response(200, json={"text": "Find the blue key."})
            self.assertEqual(request.url.path, "/chat/completions")
            self.assertEqual(json.loads(request.content)["thinking"], {"type": "disabled"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "找到蓝钥匙。"}}]})

        config = ApiConfig(preset("siliconflow", "speech", "speech-key"), preset("deepseek", "translation", "text-key"))
        engine = self.engine(config, handler)
        self.assertEqual(engine.translate(engine.transcribe(np.zeros(1600))), "找到蓝钥匙。")
        self.assertEqual(seen, [("api.siliconflow.cn", "Bearer speech-key"), ("api.deepseek.com", "Bearer text-key")])

    def test_dashscope_uses_audio_chat_and_machine_translation_payloads(self):
        calls = []

        def handler(request):
            self.assertEqual(request.url.path, "/compatible-mode/v1/chat/completions")
            payload = json.loads(request.content)
            calls.append(payload["model"])
            if payload["model"] == "qwen3-asr-flash":
                data = payload["messages"][0]["content"][0]["input_audio"]["data"]
                prefix, encoded = data.split(",", 1)
                self.assertEqual(prefix, "data:audio/wav;base64")
                self.assertTrue(base64.b64decode(encoded).startswith(b"RIFF"))
                self.assertFalse(payload["stream"])
                self.assertEqual(payload["asr_options"], {"language": "ja"})
                content = "Good morning."
            else:
                self.assertEqual(payload["messages"], [{"role": "user", "content": "Good morning."}])
                self.assertEqual(payload["translation_options"], {"source_lang": "Japanese", "target_lang": "Chinese"})
                content = "早上好。"
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        config = ApiConfig(preset("dashscope", "speech", "test-key"), preset("dashscope", "translation", "test-key"))
        engine = self.engine(config, handler)
        self.assertEqual(engine.translate(engine.transcribe(np.zeros(1600), "ja"), "ja"), "早上好。")
        self.assertEqual(calls, ["qwen3-asr-flash", "qwen-mt-flash"])

    def test_deepseek_transcribes_only_the_uploaded_file_and_translates_with_the_same_key(self):
        paths = []

        def handler(request):
            self.assertEqual(request.url.host, "api.deepseek.com")
            self.assertEqual(request.headers["Authorization"], "Bearer shared-key")
            paths.append(request.url.path)
            if request.url.path == "/v1/tools/asr":
                content_type = request.headers["content-type"].encode("ascii")
                body = BytesParser(policy=default).parsebytes(
                    b"Content-Type: " + content_type + b"\r\n\r\n" + request.content
                )
                parts = list(body.iter_parts())
                self.assertEqual([part.get_param("name", header="Content-Disposition") for part in parts], ["file"])
                with wave.open(io.BytesIO(parts[0].get_payload(decode=True))) as audio:
                    self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 16000))
                return httpx.Response(200, json={"text": "Ready.", "request_id": "test", "duration_ms": 100})
            self.assertEqual(request.url.path, "/chat/completions")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "deepseek-flash")
            self.assertIn("日语", payload["messages"][0]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": "准备好了。"}}]})

        config = ApiConfig(preset("deepseek", "speech", "shared-key"), preset("deepseek", "translation", "shared-key"))
        engine = self.engine(config, handler)
        self.assertEqual(engine.translate(engine.transcribe(np.zeros(1600), "ja"), "ja"), "准备好了。")
        self.assertEqual(paths, ["/v1/tools/asr", "/chat/completions"])

    def test_custom_compatibility_keeps_independently_configured_paths(self):
        def handler(request):
            if request.url.path == "/speech/v1/audio/transcriptions":
                self.assertIn(b'response_format', request.content)
                self.assertNotIn("Authorization", request.headers)
                return httpx.Response(200, json={"text": "Ready."})
            self.assertEqual(request.url.path, "/translate/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer translation-key")
            self.assertNotIn("thinking", json.loads(request.content))
            return httpx.Response(401)

        engine = self.engine(ApiConfig(
            ApiEndpoint("custom", "http://localhost/speech/v1", "speech-model", ""),
            ApiEndpoint("custom", "https://example.test/translate/v1", "translation-model", "translation-key"),
        ), handler)
        self.assertEqual(engine.transcribe(np.zeros(1600)), "Ready.")
        with self.assertRaisesRegex(RuntimeError, r"字幕翻译请求失败（HTTP 401）"):
            engine.translate("Ready.")

    def test_local_speech_uses_selected_language_and_creates_only_translation_client(self):
        model = Mock()
        model.transcribe.return_value = [SimpleNamespace(text=" 青い鍵。")], None
        config = ApiConfig(preset("local", "speech", ""), preset("deepseek", "translation", "text-key"))
        with patch("offline.load_whisper", return_value=model), patch.object(ApiEngine, "client_for") as client:
            with_client = ApiEngine(config)
            try:
                self.assertEqual(with_client.transcribe(np.zeros(1600), "ja"), "青い鍵。")
                self.assertEqual(model.transcribe.call_args.kwargs["language"], "ja")
                client.assert_called_once_with(config.translation)
            finally:
                with_client.close()

    def test_japanese_direct_produces_chinese_without_opening_http_clients(self):
        model = Mock()
        model.transcribe.return_value = [SimpleNamespace(text=" 我知道了。")], None
        config = ApiConfig(preset("japanese_direct", "speech", ""), preset("deepseek", "translation", ""))
        with patch("offline.load_direct_whisper", return_value=(model, "CPU")), patch.object(ApiEngine, "client_for") as client:
            engine = ApiEngine(config)
            try:
                self.assertEqual(engine.transcribe(np.zeros(1600), "en"), "我知道了。")
                self.assertEqual(model.transcribe.call_args.kwargs["language"], "ja")
                self.assertEqual(model.transcribe.call_args.kwargs["task"], "translate")
                client.assert_not_called()
            finally:
                engine.close()
