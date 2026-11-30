# VR 实时字幕

Windows PCVR 应用。在 SteamVR 里显示简体中文字幕。桌面端可预览并调整字幕的位置、背景和双语显示。

## 启动

在已准备好环境的电脑上双击 `start.cmd`。在新电脑上用 Windows x64 和 Python 3.12，先在项目目录运行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
.\start.cmd
```

首次安装需要下载依赖和离线模型。只使用实时 API 时，可以给 `setup.ps1` 加上 `-SkipOfflineModels`。要在头显里看字幕，先打开 SteamVR，再在应用中点击「连接 SteamVR」和「显示测试字幕」。

## 调整头显字幕

- 「左右」「高低」「远近」可独立调节，单位是厘米。点击「显示测试字幕」可在桌面预览调整效果。
- 「背景透明度」为 0% 时背景不透明，为 100% 时只显示字幕文字。
- 「跟随头部」让字幕随视线移动。「固定在 VR 空间」会以头显当前视野为基准，把字幕留在一个空间位置。转头后可点击「重新定位」，将字幕移到新的视野位置。

位置模式、三个位置数值和背景透明度会保存在本机。重新连接 SteamVR 时，固定模式会基于当时的头显位置重新定位。

## 提前转录

1. 选择包含英语语音的音频或视频，点击「开始提前转录」。
2. 本机用 Whisper 提取带时间戳的原文，再用 Argos 模型译成简体中文。媒体和字幕处理都在本机进行。
3. 点击「播放预览」即可让字幕跟随应用内播放器进度。也可以「导出 SRT」，在支持外挂字幕的 VR 播放器中加载。勾选「同时显示原文」可导出双语 SRT。

内置预览在桌面窗口播放媒体。用独立 VR 播放器观看 180° 或 360° 视频时，在该播放器里加载导出的 SRT。

## 实时 API

1. 选择实际输出声音的 Windows 播放设备，例如头显音频设备。该设备播放的游戏、视频和聊天声音会一起进入回采。
2. 分别选择「语音识别」和「字幕翻译」的服务并填写密钥。例如可以使用硅基流动识别、DeepSeek 翻译。两步使用同一服务和地址时，填一处密钥即可。
3. 点击「开始实时翻译」。应用把短语音片段发给识别服务，识别出的文字发给翻译服务。

输入的密钥保存在当前 Windows 用户的凭据管理器中。重新打开应用会恢复服务、地址、模型和对应密钥。不同地址、服务以及识别和翻译两栏分别保存密钥。清空有密钥的一栏并离开输入框即可删除该项。使用环境变量预填的密钥仍由环境变量管理。

| 服务 | 默认识别模型 | 默认翻译模型 |
| --- | --- | --- |
| 硅基流动 | `FunAudioLLM/SenseVoiceSmall` | `Qwen/Qwen2.5-7B-Instruct` |
| 阿里云百炼 | `qwen3-asr-flash` | `qwen-mt-flash` |
| DeepSeek | 官方语音识别接口，模型由服务选择 | `deepseek-flash` |
| OpenAI | `gpt-transcribe` | `gpt-4.1-mini` |
| 自定义兼容接口 | 可填写服务提供的模型名 | 可填写服务提供的模型名 |

可修改由服务要求填写的模型名。DeepSeek 语音识别使用其官方 `POST /v1/tools/asr`，每次上传一个 WAV 语音片段并获取整段文字。百炼预填北京地域地址，也可改为账户所在地域或业务空间的地址，并使用对应密钥。自定义服务在识别时走 `POST /audio/transcriptions`，翻译走 `POST /chat/completions`。根地址填写服务所需的路径前缀，例如包含 `/v1`。

脚本启动时可用 `SILICONFLOW_API_KEY`、`DASHSCOPE_API_KEY`、`DEEPSEEK_API_KEY` 和 `OPENAI_API_KEY` 预填对应密钥。原有 `OPENAI_BASE_URL` 仍可预填 OpenAI 或自定义兼容配置。

## 实现

- Windows 音频采用 [WASAPI loopback](https://learn.microsoft.com/en-us/windows/win32/coreaudio/loopback-recording)。
- 头显字幕采用 Valve 的 [OpenVR Overlay](https://github.com/ValveSoftware/openvr/wiki/IVROverlay_Overview)。
- 本地模型来自 [Systran Whisper Base](https://huggingface.co/Systran/faster-whisper-base) 和 [Argos 模型索引](https://github.com/argosopentech/argospm-index)。
- 实时模式适配 [硅基流动语音转录](https://docs.siliconflow.cn/docs/api/audio-transcriptions-post)、[百炼语音识别](https://help.aliyun.com/zh/model-studio/recording-file-recognition-qwen)、[百炼翻译](https://help.aliyun.com/zh/model-studio/qwen-mt-api)、[DeepSeek 语音识别](https://api-docs.deepseek.com/zh-cn/guides/asr/) 和 [DeepSeek Chat Completions](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
