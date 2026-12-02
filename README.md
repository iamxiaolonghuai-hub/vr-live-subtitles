# VR 实时字幕

Windows PCVR 字幕工具。可以把游戏、视频和语音聊天的声音实时翻译成简体中文字幕，也可以提前转录本地视频，导出 SRT 后跟随 DeoVR 的播放进度显示。字幕可在桌面预览，也可叠加在 SteamVR 头显中。

## 启动

应用支持 Windows x64。单文件 `VRLiveSubtitles.exe` 内含应用依赖和离线模型，双击即可启动。「提前转录」和桌面预览可以直接使用。要在头显里看字幕，先打开 SteamVR，再点击应用顶部的「连接 SteamVR」和「显示测试字幕」。

### 从源码运行

安装 Python 3.12，在项目目录运行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
.\start.cmd
```

首次安装需要下载依赖和离线模型。只用实时 API 时，可以给 `setup.ps1` 加上 `-SkipOfflineModels`。

### 打包 Windows 单文件 EXE

在项目目录运行以下命令，生成 `dist/VRLiveSubtitles.exe`。可用 `-OutputDirectory` 指定输出目录。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\package.ps1
```

## 调整头显字幕

- 「左右」「高低」「远近」可独立调节，单位是厘米。点击「显示测试字幕」可在桌面预览调整效果。
- 桌面头显预览会将字幕完整保留在预览框内。连接 SteamVR 后，可在头显里确认实际位置。
- 「背景透明度」为 0% 时背景不透明，为 100% 时只显示字幕文字。
- 「跟随头部」让字幕随视线移动。「固定在 VR 空间」会以头显当前视野为基准，把字幕留在一个空间位置。转头后可点击「重新定位」，将字幕移到新的视野位置。

位置模式、三个位置数值和背景透明度会保存在本机。重新连接 SteamVR 时，固定模式会基于当时的头显位置重新定位。

## 提前转录

### 单个文件与文件夹导入

1. 在「提前转录」选择音频或视频，应用会在后台检测语言。保留「自动识别」或在「音轨语言」手动指定，再点击「加入转录任务」。需要双语字幕时，在加入任务前勾选「同时显示原文」。
2. 点击「导入文件夹」可扫描子文件夹。应用会标出外挂 SRT、内嵌字幕或无字幕，以及检测到的音轨语言。默认勾选无字幕的视频。可逐个修改语言，再点击「加入所选任务」。来不及完成检测的文件会在转录时继续识别。
3. 「转录任务」显示进度和来源语言，最多同时运行两个任务。支持暂停、继续和取消，等待开始的任务可修改语言。双击完成记录可打开媒体。
4. 完成记录会保留到下次启动。选中一条记录可更改「来源语言」后点击「重新生成」，新一轮转录会新增一条记录。「删除记录」只删除任务条目，视频和 SRT 仍保存在原目录。

「标准转录」使用多语言 Whisper small，无需 API 密钥。日语先识别为日语原文，再由离线文本模型经英语译成中文。英文由离线文本模型译成中文，中文直接转录，其余语言由 Whisper 先译成英文。

「转录模型」默认按音轨语言选择。安装对应模型后，日语用 Whisper large-v2 直接生成中文字幕，英语用 Whisper 转录，再交给 Hy-MT2 翻译。其他语言和未安装对应模型的自动任务使用「标准转录」。也可以手动选模型，或在任务记录里换模型重新生成。高级模型任务逐个运行，Hy-MT2 使用 CPU，避免占用 VR 显存。

如需在另一台电脑上准备可选模型，可在项目的 Python 环境运行以下命令。日语模型约 3.09 GB，Hy-MT2 权重约 1.07 GB。[日语直译模型](https://huggingface.co/chickenrice0721/whisper-large-v2-translate-zh-v0.2-st-ct2) · [Hy-MT2 模型](https://huggingface.co/febilly/Hy-MT2-1.8B-StreamRevise-v4-GGUF)

```powershell
.\.venv\Scripts\python.exe .\prepare_models.py --japanese-direct
.\.venv\Scripts\python.exe .\prepare_models.py --english-hymt
```

识别前会自动提升低音量片段。SRT 按词的时间戳切分，明显停顿或长句会分成多条。较短的字幕可在下一句开始前稍作延长。已有的 SRT 可通过重新加入转录任务生成新版字幕。

### 保存与加载 SRT

任务完成后，应用把字幕保存到媒体的同一文件夹，默认名称为 `视频名.srt`。若已有内容不同的同名字幕，会另存为 `视频名.zh.srt`、`视频名.zh.2.srt` 等。也可以点击「导出 SRT」另存一份。

重新打开媒体时，应用会从同名 SRT 和上述中文变体中加载最近修改的一份。也可以用「加载 SRT」指定文件。点击「播放预览」，字幕会跟随进度。其他播放器可以使用各自的外挂字幕功能读取 SRT。

## DeoVR 同步

1. 在同一台 Windows 电脑上打开 DeoVR。在文件浏览界面的设置中打开 **Enable remote control**。
2. 在 DeoVR 播放视频，在本应用的「DeoVR 同步」页点击「连接 DeoVR」。已保存的本地同名 SRT 会自动载入，也可给当前视频手动指定字幕。
3. 点击窗口顶部「连接 SteamVR」后，字幕会根据 DeoVR 的播放进度显示在头显。暂停会停在当前时间，拖动或换片会在收到新的播放器状态后更新。

同步通过 [DeoVR 的官方控制接口](https://deovr.com/documentation#remote-control) 读取约每秒一帧的播放信息。应用仅连接本机并发送保活。使用本应用的 SteamVR 字幕时，可以关闭 DeoVR 自带字幕以避免同时显示两份。

DeoVR 播放网络视频或应用无法访问的视频路径时，在「DeoVR 同步」页点击「手动加载 SRT」指定字幕。使用其他 VR 播放器观看 180° 或 360° 视频时，可通过该播放器加载导出的 SRT。

## 实时 API

1. 选择实际输出声音的 Windows 播放设备，例如头显音频设备。该设备播放的游戏、视频和聊天声音会一起进入回采。
2. 分别选择「语音识别」和「字幕翻译」的服务并填写密钥。例如可以使用硅基流动识别、DeepSeek 翻译。两步使用同一服务和地址时，填一处密钥即可。
3. 「来源语言」默认自动识别，手动选择或切回自动后，下一段音频会采用新设置。百炼和支持相应参数的兼容接口会收到语言设置。DeepSeek 和硅基流动的语音识别继续自动判断，所选语言用作字幕翻译的提示。
4. 点击「开始实时翻译」。如果要指定语音识别语言并继续使用 DeepSeek 翻译，可将「语音识别」选为「本地 Whisper」，「字幕翻译」保留 DeepSeek。语音在本机识别，只向翻译服务发送文字。

### 本地日语直译

在「实时 API」的「语音识别」中选择「本地日语直译」，可以在电脑上把日语音频直接译成中文字幕，无需 API 密钥。模型约 3.09 GB，安装在 `%LOCALAPPDATA%\VRLiveSubtitles\models\whisper-ja-zh`，源码版和 EXE 共用同一份。项目的 Python 环境准备就绪后可下载模型。

```powershell
.\.venv\Scripts\python.exe .\prepare_models.py --japanese-direct
```

程序优先尝试 NVIDIA CUDA，无法使用时自动切换到 CPU。窗口的监听状态会显示实际使用的设备。[日语直译模型](https://huggingface.co/chickenrice0721/whisper-large-v2-translate-zh-v0.2-st-ct2)

采集、识别、翻译并行处理。应用在短暂停顿后提交音频，连续讲话约每 3 秒提交一段。接口响应慢时，等待过久的片段会被跳过，以免后面的字幕一直积压。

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
- 本地模型来自 [Systran Whisper Small](https://huggingface.co/Systran/faster-whisper-small) 和 [Argos 模型索引](https://github.com/argosopentech/argospm-index)。
- 实时模式适配 [硅基流动语音转录](https://docs.siliconflow.cn/docs/api/audio-transcriptions-post)、[百炼语音识别](https://help.aliyun.com/zh/model-studio/recording-file-recognition-qwen)、[百炼翻译](https://help.aliyun.com/zh/model-studio/qwen-mt-api)、[DeepSeek 语音识别](https://api-docs.deepseek.com/zh-cn/guides/asr/) 和 [DeepSeek Chat Completions](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
