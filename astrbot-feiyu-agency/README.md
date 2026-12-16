# astrbot_plugin_feiyu_agency（自主时间）

> 从个人 AstrBot 部署里整理出的“助手自主时间”插件快照。主文件约 1.48 万行，是一个很长、很个人化的 AstrBot 插件；代码用 MIT 许可（见 [LICENSE](LICENSE)）。
>
> 2026-12-17 同步：语音引导加入标点/叠词/语气词；记忆可带“为什么/来源”，钉住的精选块固定注入记忆前部（可解开），夜间回顾最多选一条并保护她明确说过的不喜欢/底线。

## 它做什么

- 每 N 分钟“醒一下”：用一段短提示让模型自己决定要不要发私信、在群里说话、看/分享视频、写想法、记立场、记一件关于主人的事、更新心情等。
- 记忆：memories / notes（琢磨）/ wants（想做）/ favorites（收藏）/ profile（关于主人）/ charter（自己定的条例）/ self_model 等，存在 `plugin_data/feiyu_agency/`。
- 记忆增强（2026-12-17）：钉住的记忆作为“精选块”固定注入（最多 8 条，可解开）；夜间回顾最多选一条精选块；记忆可带为什么/来源；不喜欢/底线立场不会被夜间自动改写。
- 语音引导（2026-12-17）：语音回复时可用顿号、省略号、叠词和句尾语气词带情绪，不堆声音标签。
- 自己的书、说书、日记联动、音乐/唱歌联动、画图、刷 B 站、空间说说、B 站私信/评论/投稿、Minecraft 桥、直播、语音服务等。
- 命令：`/肥鱼自主`、`/肥鱼想一下`、`/bug`、`/hotfix`、`/开播`、`/关服` 等。
- 安全阀：安静时段、每天次数、冷却、概率、开关；可在 [metadata.yaml](metadata.yaml) 和 [_conf_schema.json](_conf_schema.json) 里看到默认值。

## 安装

1. 把整个目录复制到 `AstrBot/data/plugins/astrbot_plugin_feiyu_agency/`。
2. 安装依赖：`pip install -r requirements.txt`（httpx、Pillow、qrcode；AstrBot 自带的一些东西也在用）。
3. 在 AstrBot 的插件配置中填 `owner_qq`、`group_umo`、`dm_umo` 等；**不要**把填好的配置提交到仓库。
4. 重启 AstrBot。插件没有热重载。

### 环境变量（路径）

原来写死的机器路径都改成了环境变量/默认位置。请在启动 AstrBot 的环境里设置：

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `ASTRBOT_HOME` | `~/AstrBot` | AstrBot 根目录 |
| `ASTRBOT_DATA_DIR` | `%ASTRBOT_HOME%/data` | AstrBot data 目录 |
| `FEIYU_WORKSPACE` | 当前工作目录 | 工作区（放 `make_mv.py`、`video_maker.py`、`live_*` 等脚本） |
| `FEIYU_WORKSPACE_WSL` | `/mnt/c/Users/YOUR_NAME/workspace` | 同上路径在 WSL 里的写法 |
| `FEIYU_ART_DIR` | `%FEIYU_WORKSPACE%/她形象图` | 立绘/表情图目录 |
| `FEIYU_PYTHON` | AstrBot venv 里的 `python.exe` | 启动子脚本的 Python |
| `BILI_COOKIE` | `%ASTRBOT_HOME%/bili_cookie.json` | B 站登录态（**敏感，不要提交**） |
| `FEIYU_LIVE_ROOM_ID` | 空 | B 站直播间号；空则开播/自动推流不可用 |
| `MC_NODE` | `node` | Minecraft 桥使用的 Node 可执行文件 |

另外，B 站主人在 B 站的 UID/昵称、群/私聊 UMO、火山方舟 Jimeng Key 等在插件配置里设置。`owner_qq` 默认是空；不填时与“主人”相关的功能会禁用或跳过。

## 外部依赖（不会自动安装）

这个插件原本和一组本地脚本、数据、服务一起工作；它们不全部在本仓库里：

- AstrBot 本体和它的数据库 `data_v4.db`；人格行 `personas.persona_id='大肥鱼'` —— 如果你的 AstrBot 人格 id 不同，需要全局替换这个 id，或者改用人格查询。
- 本地语音服务（默认 `127.0.0.1:9880` / `9881`）、`astrbot_plugin_feiyu_voice`、`meme_manager`、`astrbot_plugin_feiyu_daily`、`astrbot_plugin_memory_diary` 等。
- Minecraft 桥/服务端目录（`data/mc_bot`、`data/mc_server`）和 Node 依赖。
- 工作区脚本：`live_audio_server.py`、`live_speaker.py`、`live_danmaku.py`、`live_stream.py`、`make_mv.py`、`video_maker.py`、`make_cover_video.py`、`feiyu_restart.ps1` 等；没有这些脚本，对应功能会失败或静默跳过。
- WSL（语音服务、翻唱预处理等）和 Windows 上的 ffmpeg、bili-cli 等外部命令。

## 整理时做了什么 / 还没做什么

**已做**

- 去掉/替换了个人 Windows 路径、用户名、QQ 号、B 站房间号、主人的 B 站日志昵称，改为环境变量或空默认。
- 去掉了 `jimeng_api_key` 的默认值，所有 Cookie/Key 都从本地配置/环境变量读取；仓库里不含 key、cookie、数据库、聊天记录。
- 增加 `_conf_schema.json` 中更中性的示例说明。
- 保持原有逻辑与命令基本不变，便于对照原版。

**还没做（发布前请复核）**

- 这是一个很长的个人插件快照，不是通用重构版。仍然保留了大量个人化提示词、称呼（“爸”“白饭/大肥鱼”）和围绕某个具体人格写的交互；如果公开仓库不想带这些，请先在 `main.py` 里搜索并替换。
- 部分功能仍然依赖上面的本地脚本/数据/插件；不是 clone 后就能全部跑起来。
- 原来的一些位置由 `data/plugin_data/...` 相对路径写入，和你的 AstrBot 工作目录有关；请测试后再用于生产。
- 只做了静态编译检查，没有在全新的 AstrBot 安装里做完整回归。

## 安全与隐私

- 不要把填好的 `astrbot_plugin_feiyu_agency_config.json`、B站 Cookie、B站/QQ 登录态、`data_v4.db`、`plugin_data/` 里的记忆/日记/会话数据提交到公开仓库；`.gitignore` 只能防止一部分误提交。
- 插件会读写数据库、调用外部 API、运行本地子进程；上线前把你的权限范围、看门狗和安全阀按需收窄。
- 内含 AI 生成内容的处理逻辑；不代表 AstrBot 或 DeepSeek 官方。

## 许可

MIT，见 [LICENSE](LICENSE)。代码里若引用了第三方项目的 API/接口，按其各自许可使用；这个仓库不包含 AstrBot 本体或第三方字体/素材。
