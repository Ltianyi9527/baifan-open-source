# 肥鱼声音 · 白饭本地插件快照

这是从白饭部署整理的 AstrBot 语音插件快照。核心用法、上层声音服务与声库见公开项目：
<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice>。

本目录不包含声音服务源码、TTS/RVC/SVS 模型、训练音频、凭据和本地配置；也不重新授权这些内容。授权、声源署名与第三方组件说明见同目录 NOTICE.md 和 COPYRIGHT.md。

## 功能

- /肥鱼说话 文本、/肥鱼换声、/肥鱼唱歌、/肥鱼翻唱 歌名、/肥鱼任务 等命令。
- 工具：feiyu_speak、feiyu_convert、feiyu_sing_song、feiyu_cover 等（以实际 AstrBot 注册为准）。
- 快速 TTS、队列 TTS、RVC 换声、按谱唱歌；语音通话模式；翻唱与自动选调（翻唱脚本见同级 auto-cover）。
- 语音回复前会避让代理插件的游戏模式/睡眠模式；相关旗标目录可用环境变量覆盖。

## 依赖

- AstrBot >=4.29.3,<5，Python 依赖见 requirements.txt。
- 本地 Feiyu 声音服务（默认 9880）及其声库；部署与模型下载以上游仓库为准。
- 部分快路使用 9881 常驻快速 TTS（此服务不在本仓库）。没有它时，插件会回退到队列路径，个别仅依赖快速 TTS 的体验会变慢或不可用。
- 翻唱需要 WSL 中的预处理能力、RVC 服务和 FFmpeg；快速换声前还会转换 QQ 语音为 24 kHz 单声道。
- 配置中的 API Key 只放在本机，不要提交。

## 安装位置

复制到 AstrBot/data/plugins/astrbot_plugin_feiyu_voice/；目录名用插件名（main.py 使用相对导入）。服务与模型安装以上游为准。

## 环境变量（本快照新增的移植项）

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| ASTRBOT_DATA_DIR | ~/AstrBot/data | 读取游戏/睡眠/通话/翻唱旗标，定位缓存 |
| FEIYU_WORKSPACE_WSL | /mnt/c/Users/YOUR_NAME/workspace | WSL 侧工作区，放自动翻唱与看门狗脚本 |
| FEIYU_OWNER_QQ | 空 | 允许重做/通话等主人命令的 QQ 号；为空时这些命令不可用 |
| FEIYU_FFMPEG | ffmpeg | 语音格式转换用的 FFmpeg |
| FEIYU_PREPROCESS_PY | /root/.local/share/feiyu-voice/cuda/preprocess/bin/python | WSL 翻唱预处理 Python |
| FEIYU_AUTO_COVER_PY | $FEIYU_WORKSPACE_WSL/auto_cover.py | 自动翻唱脚本（可用本仓库的 auto-cover） |
| FEIYU_WSL_WATCHDOG_SH | $FEIYU_WORKSPACE_WSL/wsl_watchdog.sh | 服务看门狗（外部脚本，可不配） |
| FEIYU_WSL_ENSURE_TTS_SH | $FEIYU_WORKSPACE_WSL/wsl_ensure_tts.sh | 拉起快速 TTS 的脚本（外部脚本，可不配） |

插件配置（_conf_schema.json）：base_url、api_key、voice、style。不要提交填好的配置。

## 与原版的关系

- 上游项目提供完整声音服务、模型下载与发布说明；本目录是白饭侧插件的快照，含本机增加的通话、翻唱和路径移植。
- 本目录代码仍受上游 NOTICE/COPYRIGHT 约束；顶层 README 的 MIT 不自动覆盖本目录。
