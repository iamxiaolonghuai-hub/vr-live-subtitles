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
- 「背景透明度」为 0% 时背景不透明，为 100% 时只显示字幕文字。
- 「跟随头部」让字幕随视线移动。「固定在 VR 空间」会以头显当前视野为基准，把字幕留在一个空间位置。转头后可点击「重新定位」，将字幕移到新的视野位置。

位置模式、三个位置数值和背景透明度会保存在本机。重新连接 SteamVR 时，固定模式会基于当时的头显位置重新定位。

## 提前转录

### 单个文件与文件夹导入

1. 在「提前转录」选择「音轨语言」。默认为「自动识别」，也可以指定日语、英语、中文、韩语、法语或西班牙语。语言会记在任务中，自动模式会对每个文件独立识别。需要双语字幕时，在加入任务前勾选「同时显示原文」。
2. 点击「选择音频或视频」后，再点击「加入转录任务」。批量处理时，点击「导入文件夹」。应用会扫描子文件夹，将视频标为「外挂 SRT」「内嵌字幕」「无字幕」或「无法检查」，并默认勾选无字幕的视频。确认勾选项后，点击「加入所选任务」。
3. 在「转录任务」查看各文件的进度。最多同时运行两个任务，每项均可单独暂停、继续或取消。双击已完成的任务可打开媒体。

本地转录使用多语言 Whisper small，无需 API 密钥。日语先识别为日语原文，再由离线文本模型经英语译成中文。英文由离线文本模型译成中文，中文直接转录，其余语言由 Whisper 先译成英文。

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
- 本地模型来自 [Systran Whisper Small](https://huggingface.co/Systran/faster-whisper-small) 和 [Argos 模型索引](https://github.com/argosopentech/argospm-index)。
- 实时模式适配 [硅基流动语音转录](https://docs.siliconflow.cn/docs/api/audio-transcriptions-post)、[百炼语音识别](https://help.aliyun.com/zh/model-studio/recording-file-recognition-qwen)、[百炼翻译](https://help.aliyun.com/zh/model-studio/qwen-mt-api)、[DeepSeek 语音识别](https://api-docs.deepseek.com/zh-cn/guides/asr/) 和 [DeepSeek Chat Completions](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
