import secrets
import socket
import subprocess
import time

import httpx

from prepare_models import HYMT_MODEL, LLAMA_SERVER, USER_MODELS, hymt_ready


class HyMTTranslator:
    def __init__(self, active):
        if not hymt_ready():
            raise RuntimeError(f"Hy-MT2 模型或 llama.cpp 尚未准备好。安装位置：{USER_MODELS}")
        self.active = active
        self.process = None
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        key = secrets.token_urlsafe(24)
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {key}"},
            trust_env=False, timeout=httpx.Timeout(25, connect=1),
        )
        try:
            self.process = subprocess.Popen([
                str(LLAMA_SERVER), "-m", str(HYMT_MODEL), "--host", "127.0.0.1", "--port", str(port),
                "--api-key", key, "-c", "2048", "-ngl", "0", "-t", "4", "-np", "1", "--no-webui",
            ], cwd=LLAMA_SERVER.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + 60
            # Completion requires the per-process key, including if a port collision occurs.
            while active() and time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("llama.cpp 启动失败，请检查模型和运行时文件。")
                try:
                    if self.client.get("/health", timeout=1).status_code == 200:
                        return
                except httpx.RequestError:
                    pass
                time.sleep(0.2)
            raise RuntimeError("Hy-MT2 加载已停止或超时。")
        except BaseException:
            self.close()
            raise

    def translate(self, original: str) -> str:
        if not self.active():
            return ""
        instruction = (
            "Translate the following text from English into Chinese. Note that you should only output the "
            f"translated result without any additional explanation:\n\n{original}"
        )
        prompt = f"<｜hy_begin▁of▁sentence｜><｜hy_User｜>{instruction}<｜hy_Assistant｜>"
        try:
            reply = self.client.post("/completion", json={
                "prompt": prompt, "temperature": 0, "n_predict": 128, "cache_prompt": True,
            })
            reply.raise_for_status()
            result = reply.json()
            if result.get("truncated") or result.get("stop_type") == "limit":
                raise RuntimeError("Hy-MT2 译文超出长度限制。")
            return result["content"].strip()
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RuntimeError("Hy-MT2 本地翻译请求失败。") from exc

    def close(self):
        self.client.close()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=5)
