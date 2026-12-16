# 自动翻唱与按音域选调（白饭本地方案）

从歌名到成品：搜歌/下载 → 切段 → 人声分离 →（主唱/和声再分离、伴奏清理）→ 自动选调 → RVC 换声 → 混音。  
这是白饭本地翻唱流水线的开源副本，需要本地 Feiyu 预处理环境、RVC 服务和 FFmpeg；不是 clone 后就能脱离服务运行的一键工具。

## 文件

- auto_cover.py：全自动翻唱主流程（WSL / Linux）。
- auto_key.py：按主唱音高与沙哑表选择人声/伴奏移调量（参考 dsh-singinglab，MIT）。
- _hdemucs_clean_acc.py：用 torchaudio HDEMUCS 清理伴奏里残留的人声/和声。
- LICENSE.dsh-singinglab.txt：auto_key 所用算法的第三方许可。

## 依赖

- FeiyuVoice 预处理与 RVC 环境，及本机 9880/9881 声音服务（见同级 astrbot-feiyu-voice）。
- WSL / Linux、FFmpeg、curl、Python（numpy、soundfile、librosa）。
- 自动伴奏清理需要 torch/torchaudio 的 HDEMUCS 权重。
- 酷狗搜索通过本机网关 3100 的 KuGouMusicApi；没有它时可回退网易云。
- 官方或第三方翻唱授权、模型授权请自行确认；本项目不附带模型、音频或 API Key。

## 环境变量

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| FEIYU_WORKSPACE | /mnt/c/Users/YOUR_NAME/workspace | WSL 工作区 |
| ASTRBOT_DATA_DIR | /mnt/c/Users/YOUR_NAME/AstrBot/data | 读取 KugouCookie 和语音缓存 |
| FEIYU_KUGOU_COOKIE | $ASTRBOT_DATA_DIR/kugou_cookie.json | 酷狗登录 Cookie 文件（敏感） |
| FEIYU_VOICE_SERVER_DIR | /root/work/astrbot_plugin_feiyu_voice/server | 声音服务目录 |
| FEIYU_VOICE_API_KEY_FILE | $FEIYU_VOICE_SERVER_DIR/.runtime/voice-service/api_key.txt | 声音服务 Key 文件 |
| FEIYU_VOICE_API_KEY | 空 | 也可直接给 Key；不写进仓库 |
| FEIYU_PREPROCESS_PY | /root/.local/share/feiyu-voice/cuda/preprocess/bin/python | WSL 预处理 Python |
| FEIYU_TTS_PY | /root/.local/share/feiyu-voice/cuda/tts/venv/bin/python | HDEMUCS 清理 Python |
| FEIYU_SVS_SRC | /root/.local/share/feiyu-voice/cuda/svs/source | 预处理源码/PYTHONPATH |
| FEIYU_FFMPEG | /usr/bin/ffmpeg | FFmpeg |
| FEIYU_COVER_WORK | /root/cover_auto | 中间文件 |
| FEIYU_COVER_STAGING | $FEIYU_WORKSPACE/cover_work | 额外中间文件 |
| FEIYU_COVER_OUT | $FEIYU_WORKSPACE/covers | 成品输出目录 |
| FEIYU_HDEMUCS_CLEAN | $FEIYU_WORKSPACE/_hdemucs_clean_acc.py | 伴奏清理脚本 |
| FEIYU_AUTO_KEY_PY | $FEIYU_WORKSPACE/auto_key.py | 选调脚本 |
| FEIYU_WSL_WATCHDOG_SH | $FEIYU_WORKSPACE/wsl_watchdog.sh | 可选的服务看门狗 |
| FEIYU_AUTO_KEY | 1 | 设为 0/false 可关闭自动选调 |

auto_cover 还会尝试调用工作区里的 wsl_watchdog.sh，并依赖外部人声分离模型/服务；这些不在本目录。

## 用法

    /root/.local/share/feiyu-voice/cuda/preprocess/bin/python auto_cover.py "歌名 歌手" [输出名] [--full]

- 默认生成 45 秒版本；--full 为整首。
- 默认会自动选择人声/伴奏移调；加 FEIYU_AUTO_KEY=0 保持原调。
- 自动选调的沙哑表来自参考声线，换 RVC 模型后需要重新标定；请先试听。
- 脚本里还保留 "整首分段发送" 等为 AstrBot 调用方准备的输出约定，独立运行只生成文件。

## 许可

本目录由白饭项目作者整理的本地脚本按 MIT 许可发布，见 LICENSE。auto_key.py 的算法与参考表来自 dsh-singinglab（MIT，luckui），许可见 LICENSE.dsh-singinglab.txt。Feiyu 声库、模型与训练音频的授权与署名见 ../astrbot-feiyu-voice/COPYRIGHT.md；第三方组件（如 torchaudio HDEMUCS、Applio 等）依其各自许可。
